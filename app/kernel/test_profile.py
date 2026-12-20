"""What is checked at each camera and recorder (etap 10): three groups of tests, set on the probe
and inherited by its cameras, each of which may change any group or part of it.

A profile is a flat dict: "basic": bool switches a whole group, "basic.ping": bool one part of it,
"picture_every_s": how often the picture is looked at (0 = without a break). A missing key in a
camera's own profile means "as the probe"; a missing key in the probe's means the default.

The full-test pace stays where it was kept so far (the locations a probe serves, a camera's own
scan_interval_s): SLA and alarms count with it. The probe's settings write it there.
"""

from datetime import datetime

from sqlalchemy import select

from app.kernel.models import Probe, ProbeExtraLocation

GROUPS = {
    "basic": ("ping", "port", "quick"),
    "advanced": ("auth", "frame"),
    "picture": ("covered", "moved", "frozen", "blurry"),
    "recorder": ("disks", "recording", "playback", "retention"),
}
GROUP_LABELS = {
    "basic": "Testy podstawowe",
    "advanced": "Testy zaawansowane",
    "picture": "Testy perymetryczne obrazu",
    "recorder": "Testy rejestratora",
}
LABELS = {
    "basic.ping": "Ping",
    "basic.port": "Port strumienia",
    "basic.quick": "Szybkie wykrywanie awarii",
    "advanced.auth": "Logowanie (hasło)",
    "advanced.frame": "Pobranie klatki obrazu",
    "picture.covered": "Zakrycie",
    "picture.moved": "Obrót lub przesunięcie",
    "picture.frozen": "Zamrożenie obrazu",
    "picture.blurry": "Rozmazanie",
    "recorder.disks": "Dyski",
    "recorder.recording": "Nagrywanie kanałów",
    "recorder.playback": "Odtwarzanie nagrań",
    "recorder.retention": "Zakres nagrań",
}
CAMERA_GROUPS = ("basic", "advanced", "picture")
SWITCHES = tuple(GROUPS) + tuple(f"{g}.{p}" for g, parts in GROUPS.items() for p in parts)
CONTINUOUS = 0
EVERY_CHOICES = (CONTINUOUS, 15, 30, 45, 60, 120, 300, 600, 1800, 3600)
DEFAULT_EVERY_S = 45  # the former "patrol"
DEFAULTS = {key: True for key in SWITCHES} | {"picture_every_s": DEFAULT_EVERY_S}
# The probe's "picture" kinds as it reports them; "blurry" is judged by the central.
KINDS = {"covered": "covered", "moved": "moved", "frozen": "frozen", "blurry": "blurry"}
# Recorder problems (app/kernel/recorder_monitor.py) that each part answers for.
RECORDER_CAUSES = {
    "disks": {"disk_failed", "disk_smart"},
    "recording": {"not_recorded", "recorder_no_data"},
    "playback": {"playback_failed"},
    "retention": {"retention_short"},
}


def clean(profile, *, full=False):
    """Only known keys with the right types; a probe's profile gets every key."""
    profile = profile if isinstance(profile, dict) else {}
    out = {k: profile[k] for k in SWITCHES if isinstance(profile.get(k), bool)}
    every = profile.get("picture_every_s")
    if isinstance(every, int) and not isinstance(every, bool) and every in EVERY_CHOICES:
        out["picture_every_s"] = every
    return DEFAULTS | out if full else out


def effective(probe_profile, own=None):
    """(values, sources): what holds for one camera or recorder and where each value comes from."""
    base, mine = clean(probe_profile), clean(own)
    values, sources = {}, {}
    for key, default in DEFAULTS.items():
        if key in mine:
            values[key], sources[key] = mine[key], "own"
        elif key in base:
            values[key], sources[key] = base[key], "probe"
        else:
            values[key], sources[key] = default, "default"
    return values, sources


def on(values, group, part=None):
    return bool(values[group]) and (part is None or bool(values[f"{group}.{part}"]))


def camera_checks(values):
    """The parts the probe makes in a camera test (agent/diagnostics.py, agent/quick.py)."""
    return {
        "ping": on(values, "basic", "ping"),
        "port": on(values, "basic", "port"),
        "quick": on(values, "basic", "quick"),
        "auth": on(values, "advanced", "auth"),
        "frame": on(values, "advanced", "frame"),
    }


def picture_kinds(values):
    return [kind for kind in GROUPS["picture"] if on(values, "picture", kind)]


def image_mode(values):
    """The probe's way of looking at the picture: off, guard (without a break) or patrol."""
    if not picture_kinds(values):
        return "off"
    return "guard" if values["picture_every_s"] == CONTINUOUS else "patrol"


def tested(values):
    """A camera with nothing checked would never be known to fail."""
    checks = camera_checks(values)
    return any(checks[k] for k in ("ping", "port", "auth", "frame"))


def recorder_causes(values):
    """Recorder problems still judged; offline and a refused login are always judged."""
    off = set()
    for part, causes in RECORDER_CAUSES.items():
        if not on(values, "recorder", part):
            off |= causes
    return off


def probe_of(db, location_id):
    probe = db.scalar(
        select(Probe).where(
            Probe.location_id == location_id,
            Probe.is_primary.is_(True),
            Probe.archived_at.is_(None),
        )
    )
    if probe is None and location_id is not None:
        extra = db.get(ProbeExtraLocation, location_id)
        probe = db.get(Probe, extra.probe_id) if extra else None
    return probe


def for_item(db, item, probe=None):
    """Values and sources of one camera or recorder, from its probe and its own profile."""
    probe = probe or probe_of(db, item.location_id)
    return effective(probe.test_profile if probe else None, item.test_profile)


def trial_running(device, now):
    trial = device.picture_trial or {}
    until = trial.get("until")
    return bool(until) and datetime.fromisoformat(until) > now


def with_trial(values, device, now):
    """A sabotage trial looks at every kind without a break, whatever the settings say."""
    if not trial_running(device, now):
        return values
    return (
        values
        | {"picture": True, "picture_every_s": CONTINUOUS}
        | {f"picture.{k}": True for k in GROUPS["picture"]}
    )


def end_trials(db, now):
    """A finished trial is told to the probe, so it goes back to the camera's own settings."""
    from app.kernel.models import Device, Location

    for device in db.scalars(select(Device).where(Device.picture_trial.is_not(None))):
        trial = device.picture_trial or {}
        if trial.get("ended") or trial_running(device, now):
            continue
        device.picture_trial = {**trial, "ended": True}
        location = db.get(Location, device.location_id)
        if location is not None:
            location.config_version += 1


def legacy_profile(image_mode_value):
    """A camera's own settings from the mode it had before etap 10."""
    if image_mode_value == "off":
        return {"picture": False}
    if image_mode_value == "guard":
        return {"picture_every_s": CONTINUOUS}
    return {}
