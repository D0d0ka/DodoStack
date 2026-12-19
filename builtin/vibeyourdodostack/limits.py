"""Administrator-configured attachment limits; zero means unlimited."""
import os


def limit(name, default, unit=1):
    raw = os.environ.get(name, str(default)).strip()
    if not raw.isascii() or not raw.isdecimal():
        raise ValueError(f'{name} must be a non-negative integer (0 means unlimited).')
    return int(raw) * unit


def upload_bytes():
    return limit('VIBE_MAX_UPLOAD_MB', 4, 1024 * 1024)


def attachment_bytes():
    return limit('VIBE_MAX_ATTACHMENT_KB', 512, 1024)


def attachment_count():
    return limit('VIBE_MAX_ATTACHMENTS', 100)


def request_bytes():
    maximum = upload_bytes()
    # Allow multipart headers/form fields in addition to the file itself.
    return maximum + 1024 * 1024 if maximum else None
