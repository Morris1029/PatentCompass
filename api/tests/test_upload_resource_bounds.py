import hashlib
from io import BytesIO

from app.upload_service import UPLOAD_LIMIT, upload_metadata


class BoundedRead(BytesIO):
    def read(self, size=-1):
        assert 0 < size <= 256 * 1024
        return super().read(size)


def test_upload_hash_is_bounded_and_preserves_stream_for_storage():
    payload = b"abc" * 200_000
    stream = BoundedRead(payload)
    assert upload_metadata(stream) == (len(payload), hashlib.sha256(payload).hexdigest())
    assert stream.tell() == 0


def test_upload_limit_is_detected_without_consuming_the_remaining_stream():
    stream = BoundedRead(b"x" * (UPLOAD_LIMIT + 1024 * 1024))
    size, _ = upload_metadata(stream)
    assert UPLOAD_LIMIT < size <= UPLOAD_LIMIT + 256 * 1024
    assert stream.tell() == 0
