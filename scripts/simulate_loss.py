import os
import sys

import boto3

key = sys.argv[1]
if not key.startswith("originals/"):
    sys.exit("Only objects under originals/ may be deleted in this exercise")

s3 = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000")
s3.delete_object(Bucket=os.environ["S3_BUCKET"], Key=key)
print(f"Deleted original object for the recovery exercise: {key}")
