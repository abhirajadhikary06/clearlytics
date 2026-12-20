import boto3
import os
from botocore.exceptions import ClientError
from dotenv import load_dotenv

load_dotenv(override=True)

endpoint   = os.getenv("STORAGE_ENDPOINT")
access_key = os.getenv("STORAGE_ACCESS_KEY")
secret_key = os.getenv("STORAGE_SECRET_KEY")
bucket     = os.getenv("STORAGE_BUCKET", "data")
region     = os.getenv("STORAGE_REGION", "ap-southeast-1")

# Neon Object Storage requires path-style addressing
s3 = boto3.client(
    "s3",
    endpoint_url=endpoint,
    aws_access_key_id=access_key,
    aws_secret_access_key=secret_key,
    region_name=region,
    config=boto3.session.Config(s3={"addressing_style": "path"}),
)

# Verify connectivity — list buckets
print("Listing buckets ...")
try:
    resp = s3.list_buckets()
    buckets = [b["Name"] for b in resp.get("Buckets", [])]
    print("  Buckets:", buckets)
except ClientError as e:
    print("  list_buckets error:", e)
    buckets = []

# Create bucket if it doesn't already exist
if bucket not in buckets:
    print(f"Creating bucket '{bucket}' ...")
    try:
        s3.create_bucket(
            Bucket=bucket,
            CreateBucketConfiguration={"LocationConstraint": region},
        )
        print(f"  Bucket '{bucket}' created.")
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in ("BucketAlreadyExists", "BucketAlreadyOwnedByYou"):
            print(f"  Bucket '{bucket}' already exists — OK.")
        else:
            raise
else:
    print(f"Bucket '{bucket}' already exists — OK.")

# Create an uploads/ prefix marker
print("Creating uploads/ prefix ...")
s3.put_object(Bucket=bucket, Key="uploads/", Body=b"")
print("  Done.")

# Final listing
print("\nObjects in bucket:")
resp = s3.list_objects_v2(Bucket=bucket)
for obj in resp.get("Contents", []):
    print(f"  {obj['Key']}")

print("\nStorage setup complete.")
