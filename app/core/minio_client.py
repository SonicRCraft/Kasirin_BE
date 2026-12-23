import io
from datetime import timedelta

from minio import Minio
from minio.error import S3Error

from app.core.config import settings


class MinioStorageService:
    """Wrapper around MinIO S3 SDK for KiosHub object storage."""

    def __init__(self) -> None:
        self.client = Minio(
            endpoint=settings.MINIO_URL,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            secure=settings.MINIO_SECURE,
        )
        self.bucket = settings.MINIO_BUCKET_NAME

    def ensure_bucket(self) -> bool:
        """Ensure the configured bucket exists."""
        if not self.client.bucket_exists(self.bucket):
            self.client.make_bucket(self.bucket)
        return True

    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Upload raw bytes to MinIO under the configured bucket."""
        self.ensure_bucket()
        stream = io.BytesIO(data)
        self.client.put_object(
            bucket_name=self.bucket,
            object_name=object_key,
            data=stream,
            length=len(data),
            content_type=content_type,
        )
        return object_key

    def get_presigned_url(self, object_key: str, expires_hours: int = 24) -> str:
        """Return a presigned GET URL for an object in MinIO."""
        return self.client.presigned_get_object(
            bucket_name=self.bucket,
            object_name=object_key,
            expires=timedelta(hours=expires_hours),
        )

    def get_object_bytes(self, object_key: str) -> tuple[bytes, str]:
        """Download object bytes and its content-type from MinIO."""
        response = self.client.get_object(self.bucket, object_key)
        try:
            data = response.read()
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            return data, content_type
        finally:
            response.close()
            response.release_conn()

    def object_exists(self, object_key: str) -> bool:
        """Check if an object exists in MinIO."""
        try:
            self.client.stat_object(self.bucket, object_key)
            return True
        except S3Error:
            return False

    def delete_object(self, object_key: str) -> None:
        """Delete an object from MinIO if present."""
        try:
            self.client.remove_object(self.bucket, object_key)
        except S3Error:
            pass


minio_storage = MinioStorageService()
