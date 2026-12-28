import hashlib
from io import BytesIO
import mimetypes
from pathlib import Path

from app.config import get_settings
from app.errors import AppError
from app.models import StoredFile, new_id


def resolve_file(key: str) -> Path:
    root = get_settings().storage_root.resolve()
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise AppError(400, "INVALID_FILE_KEY", "文件路径超出存储目录")
    return path


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def store_stream(session, stream, filename: str, kind: str, project_id=None, run_id=None) -> StoredFile:
    """Persist a binary stream from its current position with a bounded copy buffer."""
    if run_id:
        from sqlalchemy import select
        previous = session.scalar(select(StoredFile).where(StoredFile.run_id == run_id))
        if previous:
            return previous
    file_id = new_id()
    suffix = Path(filename).suffix.lower()
    key = f"{kind}/{file_id}{suffix}"
    path = resolve_file(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    digest, size = hashlib.sha256(), 0
    try:
        with temporary.open("wb") as destination:
            while chunk := stream.read(1024 * 1024):
                destination.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    row = StoredFile(id=file_id, owner_id=get_settings().dev_owner_id, project_id=project_id,
                     run_id=run_id, kind=kind, key=key, original_name=Path(filename).name,
                     media_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
                     sha256=digest.hexdigest(), size=size)
    session.add(row)
    session.flush()
    return row


def store_path(session, source_path: Path, filename: str, kind: str, project_id=None, run_id=None) -> StoredFile:
    with source_path.open("rb") as stream:
        return store_stream(session, stream, filename, kind, project_id=project_id, run_id=run_id)


def store_bytes(session, content: bytes, filename: str, kind: str, project_id=None, run_id=None) -> StoredFile:
    return store_stream(session, BytesIO(content), filename, kind, project_id=project_id, run_id=run_id)
