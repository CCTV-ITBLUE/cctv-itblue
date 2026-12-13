"""Kernel API 1: write facts in the same transaction as the source operation."""

import re

from app.kernel.models import KernelEvent


def publish(db, topic, subject_id, payload):
    if not re.fullmatch(r"[a-z][a-z0-9_.]+\.v[1-9][0-9]*", topic):
        raise ValueError("Events require an explicit contract version")

    def validate(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key.lower() in {"password", "token", "authorization", "fernet_key", "rtsp_url"}:
                    raise ValueError("Secrets do not belong in the event log")
                validate(child)
        elif isinstance(value, list):
            for child in value:
                validate(child)

    validate(payload)
    event = KernelEvent(topic=topic, subject_id=str(subject_id), payload=payload)
    db.add(event)
    return event
