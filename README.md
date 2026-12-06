# Campus Wallet: File Backup and Recovery (Endterm)

Endterm part of the Campus Wallet project. The service accepts file uploads, stores originals in MinIO,
keeps a file catalogue in YugabyteDB, backs files up with a background worker that verifies SHA-256
checksums, and restores a lost original from the verified backup.

## Architecture

```
client ──HTTP──> api (FastAPI) ──> yb1 (YugabyteDB): files, backup_jobs
                      │
                      └──> minio (S3): originals/...

backup-worker-1 ──claims PENDING job──> copies originals/... to backups/... ──> verifies SHA-256 ──> VERIFIED

restore ──> copies backups/... to restored/... ──> verifies SHA-256 ──> RESTORED
```

S3 keys inside the bucket:

| Prefix | Written by | Content |
| --- | --- | --- |
| `originals/{RUN_ID}/{file_id}/{name}` | API on upload | original file |
| `backups/{RUN_ID}/{file_id}/{name}` | backup worker | verified copy |
| `restored/{RUN_ID}/{file_id}/{name}` | API on restore | copy restored from backup |

Statuses:

- file: `UPLOADED` → `BACKED_UP` → `RESTORED`
- backup job: `PENDING` → `RUNNING` → `VERIFIED` (or back to `PENDING` on error, `FAILED` after 3 attempts)

## Prerequisites

Docker with Docker Compose, AWS CLI (used only as an S3 client for local MinIO), Git.

## Start

```bash
cp .env.example .env          # set RUN_ID, ADMIN_TOKEN, S3_BUCKET, MinIO credentials
set -a; source .env; set +a

docker compose up -d minio
aws s3api create-bucket --bucket "$S3_BUCKET" --endpoint-url http://localhost:9000

docker compose up -d yb1
until docker compose exec yb1 postgres/bin/pg_isready -U yugabyte -h yb1; do sleep 2; done

docker compose up --build -d api backup-worker-1
docker compose ps
curl http://localhost:8000/health
```

MinIO console: http://localhost:9001. Objects are private, every request must be signed with the credentials from `.env`.

## API

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/health` | Check YugabyteDB, MinIO and `RUN_ID` |
| POST | `/files?owner_name=...` | Upload a file (needs `X-Admin-Token`) |
| GET | `/files` | List catalogue records |
| GET | `/files/{file_id}` | File record and backup job status |
| GET | `/files/{file_id}/download/{original\|backup\|restored}` | Download a copy |
| POST | `/files/{file_id}/restore` | Restore from verified backup (needs `X-Admin-Token`) |

## Tests

```bash
docker compose exec api pytest -v tests/test_integration.py
```

The recovery test deletes only the original object, never the backup.

## Stop

```bash
docker compose down        # keeps data
docker compose down -v     # removes volumes too
```

## Security

- `.env` is in `.gitignore`, real credentials are never committed.
- MinIO buckets are private by default, no anonymous access is configured.
- The stack runs only on the local machine, ports 5433, 9000, 9001 and 15433 must not be exposed to other networks.

## Limitations

- One database node and one worker: no replication, a crash of `yb1` stops the service.
- If the worker crashes while a job is `RUNNING`, the job stays `RUNNING` (lease recovery is part of the final project).
- Backups live in the same MinIO bucket and on the same machine as the originals, so they protect against
  loss of a single object, not against loss of the whole disk or host.
- Upload writes to MinIO first and to the database second. They do not commit atomically, the API deletes the object if the database insert fails.
