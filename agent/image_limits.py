"""Limits for JPEG camera snapshots sent by a probe."""

MAX_JPEG_BYTES = 192 * 1024
MAX_JPEG_BASE64 = ((MAX_JPEG_BYTES + 2) // 3) * 4
