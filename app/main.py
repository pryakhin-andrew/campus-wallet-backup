import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import Response

from .config import settings
from .db import connect, init_db
from .storage import copy_object, delete_object, get_bytes, put_bytes, s3, sha256

MAX_FILE_BYTES = 5 * 1024 * 1024
COPY_KINDS = {"original", "backup", "restored"}


@asynccontextmanager
async def lifespan(_app):
    init_db()
    yield


app = FastAPI(title="Campus Wallet File Backup and Recovery", lifespan=lifespan)


def require_admin(x_admin_token):
    if x_admin_token != settings.admin_token:
        raise HTTPException(401, "Valid X-Admin-Token is required")


def public_file(row):
    return {
        "file_id": str(row["file_id"]),
        "run_id": row["run_id"],
        "owner_name": row["owner_name"],
        "original_name": row["original_name"],
        "original_key": row["original_key"],
        "backup_key": row["backup_key"],
        "restored_key": row["restored_key"],
        "sha256": row["sha256"],
        "size_bytes": row["size_bytes"],
        "status": row["status"],
    }


def find_file(cur, file_id):
    cur.execute("SELECT * FROM files WHERE file_id=%s AND run_id=%s", (file_id, settings.run_id))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "File not found")
    return row


@app.get("/health")
def health():
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
        s3.head_bucket(Bucket=settings.s3_bucket)
    except Exception as exc:
        raise HTTPException(503, f"Dependency unavailable: {type(exc).__name__}")
    return {"status": "ok", "run_id": settings.run_id}


@app.post("/files", status_code=201)
async def upload_file(owner_name: str = "student", file: UploadFile = File(...),
                      x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    data = await file.read(MAX_FILE_BYTES + 1)
    if not data:
        raise HTTPException(422, "Empty files are not allowed")
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, "Maximum file size is 5 MiB")

    file_id = uuid.uuid4()
    key = f"originals/{settings.run_id}/{file_id}/{file.filename}"
    digest = put_bytes(key, data)
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO files(file_id,run_id,owner_name,original_name,original_key,sha256,size_bytes,status) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,'UPLOADED')",
                (file_id, settings.run_id, owner_name, file.filename, key, digest, len(data)),
            )
            cur.execute("INSERT INTO backup_jobs(job_id,file_id,status) VALUES (%s,%s,'PENDING')",
                        (uuid.uuid4(), file_id))
            conn.commit()
    except Exception:
        delete_object(key)
        raise
    return {"file_id": str(file_id), "run_id": settings.run_id, "sha256": digest,
            "size_bytes": len(data), "status": "UPLOADED"}


@app.get("/files")
def list_files():
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE run_id=%s ORDER BY created_at DESC", (settings.run_id,))
        return [public_file(r) for r in cur.fetchall()]


@app.get("/files/{file_id}")
def file_details(file_id: uuid.UUID):
    with connect() as conn, conn.cursor() as cur:
        row = find_file(cur, file_id)
        cur.execute("SELECT status,worker_id,attempts,last_error FROM backup_jobs WHERE file_id=%s", (file_id,))
        return {"file": public_file(row), "backup_job": cur.fetchone()}


@app.get("/files/{file_id}/download/{copy_kind}")
def download_file(file_id: uuid.UUID, copy_kind: str):
    if copy_kind not in COPY_KINDS:
        raise HTTPException(422, "copy_kind must be original, backup or restored")
    with connect() as conn, conn.cursor() as cur:
        row = find_file(cur, file_id)
    key = row[f"{copy_kind}_key"]
    if not key:
        raise HTTPException(404, f"No {copy_kind} copy is available")
    try:
        data = get_bytes(key)
    except s3.exceptions.NoSuchKey:
        raise HTTPException(404, f"The {copy_kind} object is missing in storage")
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{row["original_name"]}"'})


@app.post("/files/{file_id}/restore")
def restore_file(file_id: uuid.UUID, x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    with connect() as conn, conn.cursor() as cur:
        row = find_file(cur, file_id)
        cur.execute("SELECT status FROM backup_jobs WHERE file_id=%s", (file_id,))
        job = cur.fetchone()
        if not job or job["status"] != "VERIFIED" or not row["backup_key"]:
            raise HTTPException(409, "A verified backup is required")

        restored_key = f"restored/{settings.run_id}/{file_id}/{row['original_name']}"
        copy_object(row["backup_key"], restored_key)
        if sha256(get_bytes(restored_key)) != row["sha256"]:
            raise HTTPException(500, "Restored checksum does not match catalogue")

        cur.execute("UPDATE files SET restored_key=%s,status='RESTORED',updated_at=now() WHERE file_id=%s",
                    (restored_key, file_id))
        conn.commit()
    return {"file_id": str(file_id), "status": "RESTORED", "restored_key": restored_key, "sha256": row["sha256"]}
