"""Limits for JPEG camera snapshots sent by a probe."""

MAX_JPEG_BYTES = 192 * 1024
MAX_JPEG_BASE64 = ((MAX_JPEG_BYTES + 2) // 3) * 4
# Thumbnails for the panel's camera tiles (probe 1.8.0): small and cheap to send.
THUMB_SIZE = (480, 270)
THUMB_QUALITIES = (60, 45, 35)
THUMB_MAX_BYTES = 64 * 1024
