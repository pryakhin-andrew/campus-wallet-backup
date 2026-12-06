import logging
import time

from .config import settings
from .db import connect, init_db
from .storage import copy_object, get_bytes, sha256

MAX_ATTEMPTS = 3

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backup-worker")


def claim_job():
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE backup_jobs SET status='RUNNING',worker_id=%s,attempts=attempts+1,updated_at=now() "
            "WHERE job_id=(SELECT job_id FROM backup_jobs WHERE status='PENDING' ORDER BY created_at LIMIT 1) "
            "AND status='PENDING' "
            "RETURNING job_id,file_id,attempts",
            (settings.worker_id,),
        )
        job = cur.fetchone()
        conn.commit()
    if job:
        log.info("job claimed job=%s file=%s attempt=%s", job["job_id"], job["file_id"], job["attempts"])
    return job


def fail_job(job_id, message):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE backup_jobs SET status=CASE WHEN attempts<%s THEN 'PENDING' ELSE 'FAILED' END,"
            "last_error=%s,worker_id=NULL,updated_at=now() WHERE job_id=%s",
            (MAX_ATTEMPTS, message[:1000], job_id),
        )
        conn.commit()
    log.error("job failed job=%s error=%s", job_id, message)


def process_job(job):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE file_id=%s", (job["file_id"],))
        row = cur.fetchone()

    original_hash = sha256(get_bytes(row["original_key"]))
    if original_hash != row["sha256"]:
        raise ValueError("Original checksum differs from catalogue")

    backup_key = f"backups/{row['run_id']}/{row['file_id']}/{row['original_name']}"
    copy_object(row["original_key"], backup_key)

    backup_hash = sha256(get_bytes(backup_key))
    if backup_hash != row["sha256"]:
        raise ValueError("Backup checksum differs from catalogue")

    with connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE backup_jobs SET status='VERIFIED',last_error=NULL,updated_at=now() WHERE job_id=%s",
                    (job["job_id"],))
        cur.execute("UPDATE files SET backup_key=%s,status='BACKED_UP',updated_at=now() WHERE file_id=%s",
                    (backup_key, row["file_id"]))
        conn.commit()
    log.info("backup verified file=%s original_sha256=%s backup_sha256=%s", row["file_id"], original_hash, backup_hash)


def run():
    init_db()
    log.info("starting worker=%s run=%s", settings.worker_id, settings.run_id)
    while True:
        try:
            job = claim_job()
            if not job:
                time.sleep(2)
                continue
            try:
                process_job(job)
            except Exception as exc:
                fail_job(job["job_id"], f"{type(exc).__name__}: {exc}")
        except Exception as exc:
            log.exception("worker loop error: %s", exc)
            time.sleep(3)


if __name__ == "__main__":
    run()
