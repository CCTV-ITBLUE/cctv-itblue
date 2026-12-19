"""The probe's network watchdog in words: the same phases as on the probe's own screen."""

from datetime import datetime

STALE_S = 120  # the watchdog writes every 30 seconds
PHASES = {  # phase -> (level, text)
    "ok": ("ok", "czuwa"),
    "router_ok": ("ok", "czuwa; router odpowiada, więc łącze sondy działa"),
    "unknown": ("none", "czeka, aż sonda połączy się z centralą"),
    "no_program": ("none", "czeka na program sondy"),
    "update_running": ("ok", "czeka na koniec aktualizacji"),
    "router_unknown": ("warn", "router tej sieci nigdy nie odpowiedział; strażnik nie zadziała"),
    "lost": ("warn", "sonda nie widzi routera; strażnik czeka"),
    "reconnect": ("warn", "ponownie łączy sieć"),
    "restart_network": ("warn", "restartuje obsługę sieci"),
    "reboot": ("warn", "restartuje sondę"),
    "reboot_held": ("warn", "restart sondy wstrzymany (najwyżej raz na 6 godzin)"),
}
STEPS = {
    "reconnect": "ponowne połączenie",
    "restart_network": "restart sieci",
    "reboot": "restart sondy",
}


def moment(value):
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else None  # a time without a zone cannot be compared


def ago(when, now):
    seconds = max(0, int((now - when).total_seconds()))
    if seconds < 120:
        return f"{seconds} s temu"
    if seconds < 7200:
        return f"{seconds // 60} min temu"
    if seconds < 172800:
        return f"{seconds // 3600} godz. temu"
    return f"{seconds // 86400} dni temu"


def watchdog_state(health, now):
    """(level, text) or None when the probe reports no watchdog (old version or none)."""
    report = (health or {}).get("netwatch")
    if not isinstance(report, dict):
        return None
    written, received = moment(report.get("written_at")), moment(report.get("received_at"))
    # The probe's clock may differ from the central's: take away the measured difference.
    skew = ((health or {}).get("link") or {}).get("skew_ms") or 0
    age = (received - written).total_seconds() - skew / 1000 if written and received else None
    if age is None or not -STALE_S <= age <= STALE_S:
        return "warn", "nie działa (sprawdź usługę cctv-probe-netwatch na sondzie)"
    level, text = PHASES.get(report.get("phase"), ("none", "stan nieznany"))
    last = report.get("last_action") or {}
    when = moment(last.get("at")) if last.get("step") in STEPS else None
    if when:
        text += f"; ostatnio {STEPS[last['step']]} {ago(when, now)}"
    return level, text
