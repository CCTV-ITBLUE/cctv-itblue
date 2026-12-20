"""Private decoder subprocess; parent imposes a hard deadline and silences FFmpeg."""

import json
import os
import struct
import sys
import time

from agent.diagnostics import rtsp_url
from agent.image_limits import MAX_JPEG_BYTES, THUMB_MAX_BYTES, THUMB_QUALITIES, THUMB_SIZE

LIVE_QUALITIES = (50, 40, 30)  # moving pictures need less than a still at 80


def encode_jpeg(cv2, image, qualities=(80, 60, 40), size=(960, 540), limit=MAX_JPEG_BYTES):
    height, width = image.shape[:2]
    scale = min(size[0] / width, size[1] / height, 1)
    if scale < 1:
        image = cv2.resize(
            image,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    for quality in qualities:
        options = [cv2.IMWRITE_JPEG_QUALITY, quality, cv2.IMWRITE_JPEG_OPTIMIZE, 1]
        encoded, jpeg = cv2.imencode(".jpg", image, options)
        if encoded and jpeg.size <= limit:
            return jpeg.tobytes()
    return None


def main():
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|timeout;5000000"
    os.environ["OPENCV_LOG_LEVEL"] = "SILENT"
    import cv2

    task = json.load(sys.stdin)
    if task.get("live") and hasattr(os, "nice"):
        os.nice(10)  # Scheduled camera tests always come first.
    cap = cv2.VideoCapture(
        rtsp_url(task, credentials=True),
        cv2.CAP_FFMPEG,
        [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000],
    )
    try:
        if not cap.isOpened():
            return 3  # The stream did not open: no RTSP session or no supported track.
        if task.get("live"):
            next_frame = 0.0
            while True:
                ok, image = cap.read()
                if not ok or image is None or not image.size:
                    return 1
                now = time.monotonic()
                if now < next_frame:
                    continue
                jpeg = encode_jpeg(cv2, image, LIVE_QUALITIES)
                if jpeg is None:
                    return 1
                sys.stdout.buffer.write(struct.pack("!I", len(jpeg)) + jpeg)
                sys.stdout.buffer.flush()
                next_frame = now + 0.2
        ok, image = cap.read()
        if ok and image is not None and image.size > 0:
            if task.get("snapshot"):
                jpeg = (
                    encode_jpeg(cv2, image, THUMB_QUALITIES, THUMB_SIZE, THUMB_MAX_BYTES)
                    if task.get("thumb")
                    else encode_jpeg(cv2, image)
                )
                if jpeg is None:
                    return 1
                sys.stdout.buffer.write(jpeg)
                return 0
            print("ok")
            return 0
        return 1
    finally:
        cap.release()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(2)
