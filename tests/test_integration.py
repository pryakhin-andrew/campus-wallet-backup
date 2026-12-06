import hashlib
import os
import time
import uuid

import boto3
import httpx
import pytest

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
HEADERS = {"X-Admin-Token": TOKEN}

client = httpx.Client(base_url=BASE, timeout=30)
s3 = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000")


def wait_backed_up(file_id, seconds=45):
    deadline = time.time() + seconds
    while time.time() < deadline:
        details = client.get(f"/files/{file_id}").json()
        if details["file"]["status"] == "BACKED_UP":
            return details
        time.sleep(1)
    pytest.fail(f"File {file_id} was not backed up in {seconds} seconds")


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["run_id"] == RUN_ID


def test_invalid_requests_fail_clearly():
    no_token = client.post("/files", files={"file": ("a.txt", b"data")})
    assert no_token.status_code == 401

    empty = client.post("/files", files={"file": ("empty.txt", b"")}, headers=HEADERS)
    assert empty.status_code == 422

    missing = client.get(f"/files/{uuid.uuid4()}")
    assert missing.status_code == 404


def test_upload_backup_loss_and_restore():
    content = f"original evidence for {RUN_ID} {uuid.uuid4()}".encode()
    uploaded = client.post("/files?owner_name=pytest", files={"file": ("evidence.txt", content)}, headers=HEADERS)
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()["file_id"]
    assert uploaded.json()["sha256"] == hashlib.sha256(content).hexdigest()

    details = wait_backed_up(file_id)
    assert details["backup_job"]["status"] == "VERIFIED"

    original_key = details["file"]["original_key"]
    s3.delete_object(Bucket=BUCKET, Key=original_key)
    assert client.get(f"/files/{file_id}/download/original").status_code == 404

    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text

    downloaded = client.get(f"/files/{file_id}/download/restored")
    assert downloaded.content == content
    assert hashlib.sha256(downloaded.content).hexdigest() == uploaded.json()["sha256"]
