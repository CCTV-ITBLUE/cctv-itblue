import cv2
import numpy as np

from agent.picture import COVERED_S, FROZEN_S, MOVED_S, Judge, look


def scene(seed=1, noise=True, shift=0):
    """A colour picture with shapes; a little sensor noise unless asked otherwise."""
    rng = np.random.default_rng(seed)
    image = np.full((360, 640, 3), 90, np.uint8)
    for _ in range(25):
        x, y = int(rng.integers(0, 600)), int(rng.integers(0, 320))
        colour = tuple(int(c) for c in rng.integers(0, 255, 3))
        cv2.rectangle(image, (x, y), (x + int(rng.integers(20, 120)), y + 40), colour, -1)
    if shift:
        image = np.roll(image, shift, axis=1)
    if noise:
        jitter = np.random.default_rng().integers(-4, 5, image.shape)
        image = np.clip(image.astype(np.int16) + jitter, 0, 255).astype(np.uint8)
    return image


def black():
    return np.random.default_rng().integers(0, 4, (360, 640, 3)).astype(np.uint8)


def run(judge, frames, start, every=1.0):
    states, at = [], start
    for frame in frames:
        changed = judge.see(look(cv2, frame, at))
        if changed:
            states.append((changed, at))
        at += every
    return states, at


def settled(every=1.0):
    judge = Judge(0.0)
    states, at = run(judge, [scene() for _ in range(int(90 / every))], 0.0, every)
    assert judge.state == "ok"
    return judge, at


def test_a_steady_scene_is_ok_after_learning_and_stays_ok():
    judge = Judge(0.0)
    states, at = run(judge, [scene() for _ in range(200)], 0.0)
    assert [s for s, _ in states] == ["ok"]
    assert judge.state == "ok"


def test_covering_is_found_within_seconds_and_ends_when_uncovered():
    judge, at = settled()
    states, at = run(judge, [black() for _ in range(COVERED_S + 2)], at)
    assert states and states[0][0] == "covered"
    assert states[0][1] - (at - COVERED_S - 2) <= COVERED_S + 1
    states, at = run(judge, [scene() for _ in range(3)], at)
    assert [s for s, _ in states] == ["ok"]


def test_a_passer_by_for_a_few_seconds_is_not_covering():
    judge, at = settled()
    frames = [black()] * 5 + [scene()] + [black()] * 5 + [scene()] * 5
    states, _ = run(judge, frames, at)
    assert states == [] and judge.state == "ok"


def test_a_dark_scene_never_claims_covering():
    judge = Judge(0.0)
    dark = [np.full((360, 640, 3), 6, np.uint8) + black() for _ in range(120)]
    run(judge, dark, 0.0)
    states, _ = run(judge, [black() for _ in range(30)], 120.0)
    assert "covered" not in [s for s, _ in states]


def test_a_turned_camera_is_found_and_ends_back_in_place():
    judge, at = settled()
    other = [scene(seed=7) for _ in range(MOVED_S + 5)]
    states, at = run(judge, other, at)
    assert [s for s, _ in states] == ["moved"]
    states, at = run(judge, [scene() for _ in range(5)], at)
    assert [s for s, _ in states] == ["ok"]


def test_a_frozen_picture_is_found_after_a_minute():
    judge, at = settled()
    still = scene(noise=False)
    states, at = run(judge, [still] * (FROZEN_S + 3), at)
    assert [s for s, _ in states] == ["frozen"]
    states, at = run(judge, [scene()] * 2, at)
    assert [s for s, _ in states] == ["ok"]


def test_patrol_visits_find_covering_with_a_quick_second_look():
    judge, at = settled(every=45.0)
    states, at = run(judge, [black()], at, every=COVERED_S)
    assert states == []
    states, at = run(judge, [black()], at)
    assert [s for s, _ in states] == ["covered"]


def test_numbers_of_a_look():
    numbers = look(cv2, scene(), 0.0).numbers()
    assert 0 <= numbers["brightness"] <= 255 and numbers["contrast"] > 10
    assert numbers["sharpness"] > 0 and numbers["night"] is False
    grey = cv2.cvtColor(scene(), cv2.COLOR_BGR2GRAY)
    assert look(cv2, cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR), 0.0).night is True


def test_trouble_does_not_age_out_into_ok():
    """Review: a moved or covered camera must not be learned as normal after a few minutes."""
    import numpy as np

    from agent.picture import RECENT_S, Judge, Look

    rng = np.random.default_rng(1)

    def make(at, image):
        small = image.astype(np.uint8)
        shape = (small - small.mean()) / (small.std() or 1)
        return Look(
            at,
            float(small.mean()),
            float(small.std()),
            300.0,
            False,
            small,
            shape.astype(np.float32),
        )

    scene = rng.integers(0, 255, (90, 160))
    other = np.flipud(np.fliplr(scene))
    judge = Judge(0)
    t = 0
    while t < 120:
        judge.see(make(t, scene + rng.integers(0, 3, scene.shape)))
        t += 15
    while t < 120 + 3 * RECENT_S:
        judge.see(make(t, other + rng.integers(0, 3, scene.shape)))
        t += 15
    assert judge.state == "moved" and judge.started == 0
