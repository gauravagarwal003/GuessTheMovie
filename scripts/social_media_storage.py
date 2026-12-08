#!/usr/bin/env python3
"""Upload temporary public media and retain private OAuth state in Cloudflare R2."""

import json
import mimetypes
import os
from urllib.parse import quote, urlparse


class R2MediaStore:
    def __init__(self, client, media_bucket, state_bucket, public_base_url):
        self.client = client
        self.media_bucket = media_bucket
        self.state_bucket = state_bucket
        self.public_base_url = public_base_url.rstrip("/")

    @classmethod
    def from_environment(cls):
        required = (
            "R2_ACCOUNT_ID",
            "R2_ACCESS_KEY_ID",
            "R2_SECRET_ACCESS_KEY",
            "R2_MEDIA_BUCKET",
            "R2_STATE_BUCKET",
            "R2_PUBLIC_BASE_URL",
        )
        missing = [key for key in required if not os.environ.get(key)]
        if missing:
            raise RuntimeError(
                f"R2 media storage is not configured; missing: {', '.join(missing)}"
            )
        if os.environ["R2_MEDIA_BUCKET"] == os.environ["R2_STATE_BUCKET"]:
            raise RuntimeError(
                "R2_MEDIA_BUCKET and R2_STATE_BUCKET must be separate; "
                "the OAuth state bucket must remain private."
            )
        public_url = urlparse(os.environ["R2_PUBLIC_BASE_URL"])
        if public_url.scheme != "https" or not public_url.netloc:
            raise RuntimeError("R2_PUBLIC_BASE_URL must use HTTPS.")

        try:
            import boto3
        except ImportError as error:
            raise RuntimeError("R2 uploads require boto3.") from error

        client = boto3.client(
            "s3",
            endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
            region_name="auto",
        )
        return cls(
            client,
            os.environ["R2_MEDIA_BUCKET"],
            os.environ["R2_STATE_BUCKET"],
            os.environ["R2_PUBLIC_BASE_URL"],
        )

    def upload_public_file(self, file_path, object_key):
        content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        self.client.upload_file(
            file_path,
            self.media_bucket,
            object_key,
            ExtraArgs={
                "ContentType": content_type,
                "CacheControl": "public, max-age=86400",
            },
        )
        return f"{self.public_base_url}/{quote(object_key, safe='/')}"

    def read_private_json(self, object_key):
        from botocore.exceptions import ClientError

        try:
            response = self.client.get_object(
                Bucket=self.state_bucket,
                Key=object_key,
            )
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code in {"NoSuchKey", "404", "NotFound"}:
                return None
            raise

        body = response["Body"]
        try:
            return json.loads(body.read())
        finally:
            body.close()

    def write_private_json(self, object_key, value):
        self.client.put_object(
            Bucket=self.state_bucket,
            Key=object_key,
            Body=json.dumps(value).encode("utf-8"),
            ContentType="application/json",
        )
