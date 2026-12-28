"""Validate seekable multipart uploads without reading an entire file into memory."""

import hashlib


UPLOAD_LIMIT = 20 * 1024 * 1024


def upload_metadata(stream):
    digest = hashlib.sha256()
    size = 0
    stream.seek(0)
    try:
        while chunk := stream.read(256 * 1024):
            size += len(chunk)
            if size > UPLOAD_LIMIT:
                break
            digest.update(chunk)
    finally:
        stream.seek(0)
    return size, digest.hexdigest()
