"""The probe's own screen, shown in the panel while an operator is looking at it.

The panel asks every few seconds. That marks the screen as watched and, when no picture is
coming, rings the probe through its held request. The probe then sends its screen until the
central answers that nobody is watching. Nothing is stored in the database: one last picture
per probe stays in this process, so a probe that went silent still shows what it last said.
"""

import threading
import time
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.kernel.models import utc_now
from app.kernel.schemas import ApiModel

WATCH_S = 15  # after the last look; the panel asks every 3 s
ASK_S = 8  # without a picture: ring again, the previous answer may have been lost

Text = Annotated[str, StringConstraints(max_length=200)]
Style = Literal[
    "plain",
    "dim",
    "ok",
    "warn",
    "bad",
    "title",
    "head",
    "frame",
    "bar",
    "infobar",
    "okbar",
    "warnbar",
    "badbar",
]
Line = Annotated[list[tuple[Text, Style]], Field(max_length=160)]


class ScreenPicture(ApiModel):
    lines: list[Line] = Field(min_length=1, max_length=60)


class ProbeScreens:
    def __init__(self, waits):
        self.waits = waits
        self.lock = threading.Lock()
        self.watched_until = {}
        self.asked_at = {}
        self.pictures = {}

    def look(self, probe_id):
        """Mark as watched and return the last picture, if there is one."""
        now = time.monotonic()
        with self.lock:
            self.watched_until[probe_id] = now + WATCH_S
            picture = self.pictures.get(probe_id)
            latest = max(self.asked_at.get(probe_id, -ASK_S), picture["at"] if picture else -ASK_S)
            ask = now - latest >= ASK_S
            if ask:
                self.asked_at[probe_id] = now
        if ask:
            self.waits.ask_screen(probe_id)
        return picture

    def put(self, probe_id, lines):
        """Keep a picture only while somebody looks; tell the probe whether to continue."""
        now = time.monotonic()
        with self.lock:
            if self.watched_until.get(probe_id, now) <= now:
                return False
            self.pictures[probe_id] = {"at": now, "received_at": utc_now(), "lines": lines}
        return True
