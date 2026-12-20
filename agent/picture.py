"""What a frame says about the camera: covered, turned away, frozen, or fine.

Only numbers leave this module. Small working copies of a frame stay in memory, in the watching
child process, and are never written anywhere. The same rules serve a lasting stream (guard,
a frame every second) and short visits (patrol, every 30-60 s): a state needs a span of time
with no contradicting look in between, so a passer-by or a light switched off does not count.
"""

import collections
from dataclasses import dataclass

import numpy as np

SMALL = (160, 90)  # width, height: enough for brightness, contrast and sharpness
SHAPE = (64, 36)  # the layout of the scene, compared to see a turned camera
COVERED_S = 10  # blind for this long: covered, painted or blinded
MOVED_S = 45  # a different scene for this long: turned or moved
FROZEN_S = 60  # the very same frame for this long: the camera sends a still picture
RECENT_S = 300  # what the camera looked like in the last minutes
SETTLED_S = 30  # a reference is at least this old, so the covering itself is not in it
DARK = 10  # contrast below this is a dark scene: covering cannot be told from the night
UNIFORM = 5  # contrast below this is one flat colour
SAME_PLACE = 0.35  # layout correlation below this is another scene
BACK_IN_PLACE = 0.6
STATES = ("learning", "ok", "covered", "moved", "frozen")


@dataclass
class Look:
    at: float  # monotonic seconds
    brightness: float
    contrast: float
    sharpness: float
    night: bool | None
    small: np.ndarray  # SMALL, uint8, for a frozen picture
    shape: np.ndarray  # SHAPE, float32, zero mean and unit spread

    def numbers(self):
        return {
            "brightness": round(self.brightness, 1),
            "contrast": round(self.contrast, 2),
            "sharpness": round(self.sharpness, 1),
            "night": self.night,
        }


def look(cv2, image, at):
    """Numbers of one decoded frame (BGR or grey)."""
    colour = image.ndim == 3 and image.shape[2] == 3
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if colour else image
    small = cv2.resize(grey, SMALL, interpolation=cv2.INTER_AREA)
    night = None
    if colour:
        tiny = cv2.resize(image, SMALL, interpolation=cv2.INTER_AREA)
        saturation = cv2.cvtColor(tiny, cv2.COLOR_BGR2HSV)[:, :, 1]
        night = float(saturation.mean()) < 12  # infrared light: a black and white picture
    edges = cv2.resize(small, SHAPE, interpolation=cv2.INTER_AREA).astype(np.float32)
    gx, gy = np.gradient(edges)
    shape = np.hypot(gx, gy)
    spread = float(shape.std())
    shape = (shape - shape.mean()) / spread if spread > 1e-6 else np.zeros_like(shape)
    return Look(
        at=at,
        brightness=float(small.mean()),
        contrast=float(small.std()),
        sharpness=float(cv2.Laplacian(small, cv2.CV_64F).var()),
        night=night,
        small=small,
        shape=shape.astype(np.float32),
    )


def change(a, b):
    """Mean difference of two frames, 0-255."""
    return float(np.abs(a.small.astype(np.int16) - b.small.astype(np.int16)).mean())


def identical(a, b):
    difference = np.abs(a.small.astype(np.int16) - b.small.astype(np.int16))
    return int(difference.max()) <= 2 and float(difference.mean()) < 0.1


def same_place(a, b):
    """How much the layout of two frames agrees, -1 to 1."""
    if not a.shape.any() or not b.shape.any():
        return 1.0  # a flat picture has no layout to compare
    return float((a.shape * b.shape).mean())


class Judge:
    """The picture state of one camera, from the looks it is given in time order."""

    def __init__(self, at):
        self.started = at  # what came before is not known (a start or "learn again")
        self.recent = collections.deque()  # looks while all was well
        self.state, self.since = "learning", at
        self.suspect = {}  # state -> first look that suggested it
        self.previous = None
        self.last_change = None

    def reference(self, at):
        """Typical contrast and sharpness of the settled past, or None."""
        old = [x for x in self.recent if at - x.at >= SETTLED_S]
        if not old:
            return None
        return (
            float(np.median([x.contrast for x in old])),
            float(np.median([x.sharpness for x in old])),
        )

    def anchor(self, now):
        """The oldest settled look in the same light: the camera's place before any trouble."""
        old = [x for x in self.recent if now.at - x.at >= SETTLED_S and x.night == now.night] or [
            x for x in self.recent if now.at - x.at >= SETTLED_S
        ]
        return old[0] if old else None

    def blind(self, now, reference):
        if reference is None:
            return now.contrast < UNIFORM
        contrast, sharpness = reference
        if contrast < DARK:
            return False  # a dark scene: covering cannot be told apart, so no claim
        # Only a nearly flat picture: fog, condensation and rain lower contrast and sharpness
        # too, but far less; the central reports them as a blurry picture.
        return now.contrast < UNIFORM or (now.contrast < 8.0 and now.sharpness < 0.25 * sharpness)

    def see(self, now):
        """Take one look. Returns the new state when it changed, otherwise None."""
        reference = self.reference(now.at)
        anchor = self.anchor(now)
        signs = set()
        if self.blind(now, reference):
            signs.add("covered")
        elif anchor is not None and same_place(now, anchor) < SAME_PLACE:
            signs.add("moved")
        if self.previous is not None:
            if identical(now, self.previous) and now.contrast >= DARK:
                signs.add("frozen")  # black or nearly black frames are alike by nature
            else:
                self.last_change = now.at
            self.change = change(now, self.previous)
        else:
            self.change = None
        self.previous = now
        for state in list(self.suspect):
            if state not in signs:
                del self.suspect[state]
        for state in signs:
            self.suspect.setdefault(state, now.at)
        found = self.decide(now, anchor)
        if found in {"ok", "learning"}:
            if not signs:
                self.recent.append(now)
            while self.recent and now.at - self.recent[0].at > RECENT_S:
                self.recent.popleft()
        # In trouble the looks from before it are kept, however old: they are the only measure
        # of the camera's right picture and place, so the trouble cannot age out into "ok".
        if found != self.state:
            self.state = found
            self.since = self.suspect.get(found, now.at)
            return found
        return None

    def decide(self, now, anchor):
        for state, span in (("covered", COVERED_S), ("frozen", FROZEN_S), ("moved", MOVED_S)):
            first = self.suspect.get(state)
            if first is not None and now.at - first >= span:
                return state
        if self.state == "moved" and "moved" in self.suspect:
            return "moved"
        if self.state == "moved" and anchor is not None and same_place(now, anchor) < BACK_IN_PLACE:
            return "moved"  # Not clearly back in its place yet.
        if self.state in {"covered", "frozen"} and self.suspect.get(self.state):
            return self.state
        if self.reference(now.at) is None and anchor is None:
            return "learning"
        return "ok"
