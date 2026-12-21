"""Diagnose and bootstrap Neon Object Storage (S3-compatible) access.

Exit codes: 0 = storage fully operational, 1 = configuration/auth problem.

Checks, in order:
  1. Credential presence (access key nak_live_..., secret nsk_live_...)
  2. Endpoint reachability + signature validity (ListBuckets / HeadBucket)
  3. Bucket existence (create is attempted only for R2/S3-style endpoints;
     Neon buckets are provisioned via the Neon console/CLI, not CreateBucket)
  4. Object round-trip (put/get/delete) inside the target bucket
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv

load_dotenv(override=True)


def env_first(*names, default=""):
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return default


endpoint   = env_first("AWS_ENDPOINT_URL_S3", "STORAGE_ENDPOINT")
access_key = env_first("AWS_ACCESS_KEY_ID", "STORAGE_ACCESS_KEY")
secret_key = env_first("AWS_SECRET_ACCESS_KEY", "STORAGE_SECRET_KEY")
bucket     = env_first("AWS_BUCKET", "STORAGE_BUCKET", default="data")
region     = env_first("AWS_REGION", "STORAGE_REGION", default="ap-southeast-1")

failures = []


def problem(msg: str) -> None:
    print(f"  ✗ {msg}")
    failures.append(msg)


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


print("Neon Object Storage diagnostics")
print(f"  endpoint   : {endpoint or '(missing)'}")
print(f"  region     : {region}")
print(f"  bucket     : {bucket}")
print(f"  access key : {access_key[:12]}..." if access_key else "  access key : (missing)")
print(f"  secret     : {secret_key[:9]}..." if secret_key else "  secret     : (missing)")

if not endpoint:
    problem("Endpoint missing — set AWS_ENDPOINT_URL_S3 / STORAGE_ENDPOINT.")
if not access_key:
    problem("Access key missing — set AWS_ACCESS_KEY_ID (Neon token_id, nak_live_...).")
if not secret_key:
    problem("Secret missing — set AWS_SECRET_ACCESS_KEY (Neon nsk_live_... value).")
if secret_key and not secret_key.startswith("nsk_live_"):
    problem(
        f"Secret looks wrong: starts '{secret_key[:7]}...' but Neon storage secrets are "
        "nsk_live_... values. Reveal or rotate one: `neon credentials reveal <token_id>` "
        "(or create storage:read+storage:write via the Neon API), then update the env var."
    )
if failures:
    sys.exit(1)

s3 = boto3.client(
    "s3",
    endpoint_url=endpoint,
    aws_access_key_id=access_key,
    aws_secret_access_key=secret_key,
    region_name=region,
    config=boto3.session.Config(
        s3={"addressing_style": "path"},
        connect_timeout=5,
        read_timeout=10,
    ),
)


def describe(err: ClientError) -> str:
    code = err.response.get("Error", {}).get("Code", "")
    if code == "SignatureDoesNotMatch":
        return "wrong SECRET key (must be the nsk_live_... value for this token_id)"
    if code == "InvalidAccessKeyId":
        return "wrong/revoked ACCESS key (token_id)"
    if code == "AccessDenied":
        return "credential lacks storage:read/storage:write scope, or bucket is on a different branch lineage"
    return f"{code}: {err}"


# 1. Signature validity — cheapest authenticated read
try:
    buckets = [b["Name"] for b in s3.list_buckets().get("Buckets", [])]
    ok(f"credentials sign correctly; visible buckets: {buckets}")
except ClientError as err:
    problem(f"Auth failed: {describe(err)}")
    sys.exit(1)

# 2. Bucket presence
try:
    s3.head_bucket(Bucket=bucket)
    ok(f"bucket '{bucket}' exists and is reachable")
except ClientError as err:
    code = err.response.get("Error", {}).get("Code", "")
    if code in ("404", "NoSuchBucket"):
        problem(
            f"bucket '{bucket}' not found. Neon buckets are provisioned via the console/"
            "`neon buckets create` (CreateBucket is not part of the S3-compatible API)."
        )
    else:
        problem(f"bucket check failed: {describe(err)}")
    sys.exit(1)

# 3. Object round-trip (exercises storage:write and storage:read scopes)
probe_key = "uploads/.healthcheck"
try:
    s3.put_object(Bucket=bucket, Key=probe_key, Body=b"ok")
    got = s3.get_object(Bucket=bucket, Key=probe_key)["Body"].read()
    s3.delete_object(Bucket=bucket, Key=probe_key)
    ok("object round-trip (put/get/delete) succeeded")
    if got != b"ok":
        problem("round-trip returned unexpected bytes")
except ClientError as err:
    problem(f"object round-trip failed: {describe(err)}")
    sys.exit(1)

print("\nSTORAGE OK — uploads/downloads will work.")
sys.exit(0)
