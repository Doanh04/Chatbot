"""Cloudflare R2 and local-disk storage backends."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from botocore.exceptions import ClientError

from chatbot.core.config import get_r2_client, get_settings
from chatbot.service.storage.base import StorageBackend
from chatbot.service.storage.models import ObjectHead, StorageError, UploadedPart


# Check đủ thông tin R2 để sử dụng backend R2. Nếu không đủ thông tin, sẽ sử dụng backend Local.
def is_configured() -> bool:
    """Whether all settings needed to access R2 are present."""
    settings = get_settings()
    return bool(
        settings.r2_bucket
        and settings.r2_endpoint
        and settings.r2_access_key_id
        and settings.r2_secret_access_key
        and settings.r2_secret_access_key.get_secret_value()
    )


def _validate_key(key: str) -> None:
    if (
        not isinstance(key, str)
        or not key
        or "\\" in key
        or "\x00" in key
        or any(part in ("", ".", "..") for part in key.split("/"))
        or PurePosixPath(key).is_absolute()
    ):
        raise ValueError("Invalid storage key")

# Kiểm tra thời gian hết hạn của URL được ký trước (presigned URL). Thời gian này phải nằm trong khoảng từ 1 đến 604800 giây (tương đương 7 ngày).
def _validate_expires(expires: int) -> None:
    if not isinstance(expires, int) or isinstance(expires, bool) or not 1 <= expires <= 604800:
        raise ValueError("Presigned URL lifetime must be between 1 and 604800 seconds")

# Kiểm tra xem lỗi có phải là lỗi "không tìm thấy" (404) hay không. Nếu đúng, trả về True, ngược lại trả về False.
def _is_missing(exc: ClientError) -> bool:
    return str(exc.response.get("Error", {}).get("Code")) in {"404", "NoSuchKey", "NotFound"}


def _etag(value: str) -> str:
    return value.strip('"')


class R2Backend(StorageBackend):
    """Store objects in a Cloudflare R2 bucket using its S3-compatible API."""

    name = "r2"
    supports_direct_upload = True

    def __init__(self) -> None:
        if not is_configured():
            raise ValueError("R2 is not fully configured")
        self._bucket = get_settings().r2_bucket
# Đẩy file lên bucket
    def put(self, key: str, content: bytes, content_type: str | None = None) -> None:
        _validate_key(key)
        params = {"ContentType": content_type} if content_type else {}
        try:
            get_r2_client().put_object(Bucket=self._bucket, Key=key, Body=content, **params)
        except Exception as exc:
            raise StorageError(f"Failed to store object '{key}'") from exc
# Kéo file trên bucket về
    def get(self, key: str) -> bytes:
        _validate_key(key)
        try:
            response = get_r2_client().get_object(Bucket=self._bucket, Key=key)
            body = response["Body"]
            try:
                return body.read()
            finally:
                body.close()
        except Exception as exc:
            raise StorageError(f"Failed to read object '{key}'") from exc
# Xóa file trên bucket
    def delete(self, key: str) -> None:
        _validate_key(key)
        try:
            get_r2_client().delete_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            raise StorageError(f"Failed to delete object '{key}'") from exc
# Kiểm tra xem file có tồn tại trên bucket hay không
    def exists(self, key: str) -> bool:
        return self.head(key) is not None
# Lấy thông tin về file trên bucket, bao gồm kích thước và loại nội dung (content type). Nếu file không tồn tại, trả về None.
    def head(self, key: str) -> ObjectHead | None:
        _validate_key(key)
        try:
            response = get_r2_client().head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise StorageError(f"Failed to inspect object '{key}'") from exc
        except Exception as exc:
            raise StorageError(f"Failed to inspect object '{key}'") from exc
        return ObjectHead(size=response["ContentLength"], content_type=response.get("ContentType"))
# Tạo URL được ký trước (presigned URL) để truy cập file trên bucket. URL này có thời gian hết hạn (expires) được chỉ định. Nếu key không hợp lệ hoặc expires không hợp lệ, sẽ ném ra ValueError.
    def presigned_url(self, key: str, expires: int = 3600) -> str:
        _validate_key(key)
        _validate_expires(expires)
        return get_r2_client().generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=expires
        )
# Tạo URL được ký trước (presigned URL) để tải lên file lên bucket. URL này có thời gian hết hạn (expires) được chỉ định. Nếu key không hợp lệ hoặc expires không hợp lệ, sẽ ném ra ValueError.
    def presigned_put_url(self, key: str, content_type: str | None, expires: int) -> str:
        _validate_key(key)
        _validate_expires(expires)
        params = {"Bucket": self._bucket, "Key": key}
        if content_type:
            params["ContentType"] = content_type
        return get_r2_client().generate_presigned_url(
            "put_object", Params=params, ExpiresIn=expires
        )
# Tạo một upload đa phần (multipart upload) để tải lên file lớn.
    def create_multipart_upload(self, key: str, content_type: str | None) -> str:
        _validate_key(key)
        params = {"ContentType": content_type} if content_type else {}
        try:
            response = get_r2_client().create_multipart_upload(
                Bucket=self._bucket, Key=key, **params
            )
        except Exception as exc:
            raise StorageError(f"Failed to start multipart upload for '{key}'") from exc
        return response["UploadId"]

    def presign_upload_parts(
        self, key: str, upload_id: str, part_numbers: list[int], expires: int
    ) -> dict[int, str]:
        _validate_key(key)
        _validate_expires(expires)
        if any(not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 10000 for n in part_numbers):
            raise ValueError("Part numbers must be between 1 and 10000")
        client = get_r2_client()
        return {
            n: client.generate_presigned_url(
                "upload_part",
                Params={"Bucket": self._bucket, "Key": key, "UploadId": upload_id, "PartNumber": n},
                ExpiresIn=expires,
            )
            for n in part_numbers
        }

    def list_parts(self, key: str, upload_id: str) -> list[UploadedPart]:
        _validate_key(key)
        parts: list[UploadedPart] = []
        marker = 0
        while True:
            try:
                response = get_r2_client().list_parts(
                    Bucket=self._bucket, Key=key, UploadId=upload_id, PartNumberMarker=marker
                )
            except Exception as exc:
                raise StorageError(f"Failed to list multipart parts for '{key}'") from exc
            parts.extend(
                UploadedPart(
                    part_number=p["PartNumber"],
                    size=p["Size"],
                    etag=_etag(p["ETag"]),
                )
                for p in response.get("Parts", [])
            )
            if not response.get("IsTruncated"):
                return parts
            next_marker = response.get("NextPartNumberMarker")
            if next_marker is None or next_marker <= marker:
                raise StorageError("Invalid multipart pagination response")
            marker = next_marker

    def complete_multipart_upload(
        self, key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None:
        _validate_key(key)
        if not parts or len({number for number, _ in parts}) != len(parts):
            raise ValueError("Multipart upload requires unique parts")
        if any(not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 10000 or not etag for n, etag in parts):
            raise ValueError("Invalid multipart part")
        ordered = [{"PartNumber": n, "ETag": _etag(etag)} for n, etag in sorted(parts)]
        try:
            get_r2_client().complete_multipart_upload(
                Bucket=self._bucket,
                Key=key,
                UploadId=upload_id,
                MultipartUpload={"Parts": ordered},
            )
        except Exception as exc:
            raise StorageError(f"Failed to complete multipart upload for '{key}'") from exc

    def abort_multipart_upload(self, key: str, upload_id: str) -> None:
        _validate_key(key)
        try:
            get_r2_client().abort_multipart_upload(
                Bucket=self._bucket, Key=key, UploadId=upload_id
            )
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) not in {"404", "NoSuchUpload"}:
                raise StorageError(f"Failed to abort multipart upload for '{key}'") from exc
        except Exception as exc:
            raise StorageError(f"Failed to abort multipart upload for '{key}'") from exc


class LocalBackend(StorageBackend):
    """Store objects under the configured local directory."""

    name = "local"

    def __init__(self, root: str | Path | None = None) -> None:
        self._root = Path(root if root is not None else get_settings().storage_dir).resolve()

    def _path(self, key: str) -> Path:
        _validate_key(key)
        path = self._root.joinpath(*key.split("/")).resolve()
        if not path.is_relative_to(self._root):
            raise ValueError("Storage key leaves the local directory")
        return path

    def put(self, key: str, content: bytes, content_type: str | None = None) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise StorageError(f"Object '{key}' not found") from exc

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def head(self, key: str) -> ObjectHead | None:
        path = self._path(key)
        if not path.is_file():
            return None
        return ObjectHead(size=path.stat().st_size)


def default_backend() -> StorageBackend:
    """Use R2 when fully configured; otherwise store on local disk."""
    return R2Backend() if is_configured() else LocalBackend()


def backend_for_name(name: str) -> StorageBackend:
    """Select the backend recorded alongside an object's key."""
    if name == "r2":
        return R2Backend()
    if name == "local":
        return LocalBackend()
    raise ValueError(f"Unknown storage backend: {name}")
