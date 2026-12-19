"""When a probe that is online still has a problem: one rule for its alarm and for the panel."""

import logging

log = logging.getLogger(__name__)

DEFAULT_MIN_DISK_MB = 512
DEFAULT_MAX_QUEUE = 1000


def health_issues(health, min_disk_mb=DEFAULT_MIN_DISK_MB, max_queue=DEFAULT_MAX_QUEUE):
    """Short words for what is wrong with the probe itself, in a fixed order."""
    health = health or {}
    issues = []
    if health.get("clock_ok") is False:
        issues.append("clock_skew")
    if health.get("disk_free_mb") is not None and health["disk_free_mb"] < min_disk_mb:
        issues.append("disk_low")
    if health.get("queue_pending", 0) > max_queue:
        issues.append("queue_backlog")
    if health.get("queue_rejected", 0):
        issues.append("queue_quarantine")
    if health.get("queue_full"):
        issues.append("queue_full")
    if health.get("cycle_overdue"):
        issues.append("cycle_overdue")
    if health.get("cpu_temp_c") is not None and health["cpu_temp_c"] >= 80:
        issues.append("cpu_hot")
    return issues


def limits(request):
    """The alarm module's thresholds (they can be changed in its settings), else the defaults."""
    from app.kernel.contracts import Context

    app = request.app
    try:
        config = Context(
            app.state.settings, app.state.sessions, app.state.modules, "alarms"
        ).config()
    except KeyError:  # the alarm module is switched off
        config = None
    except Exception:  # a wrong ALARM_ setting must never take the panel down
        log.warning("Błędne ustawienia modułu alarmów; panel używa progów domyślnych")
        config = None
    if config is None:
        return DEFAULT_MIN_DISK_MB, DEFAULT_MAX_QUEUE
    return config.min_disk_mb, config.max_queue


def probe_issues(probe, thresholds):
    """Only an online probe raises the health alarm; otherwise it is simply offline."""
    return health_issues(probe.system_health, *thresholds) if probe.status == "online" else []
