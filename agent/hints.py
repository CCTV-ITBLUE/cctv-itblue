"""What a camera test result means and what to do about it; shared by the probe and the panel."""

STAGES = (
    ("ping_ok", "Ping"),
    ("tcp_rtsp_ok", "Port"),
    ("auth_ok", "Hasło"),
    ("frame_ok", "Obraz"),
)


def camera_hint(result, port=None):
    """Advice for a failed test, from the first stage that failed. None when nothing is wrong."""
    outcome = (result or {}).get("outcome")
    if outcome in (None, "online", "skipped_maintenance"):
        return None
    if outcome == "auth_error":
        return "Kamera odrzuca login lub hasło. Popraw je w panelu: Kamery, Edytuj."
    if outcome == "skipped_auth_frozen":
        return "Testy wstrzymane po błędnym haśle. Popraw hasło w panelu i odblokuj kamerę."
    if outcome == "offline":
        if result.get("ping_ok"):
            return (
                f"Kamera jest w sieci, ale port {port or 'RTSP'} nie odpowiada. "
                "Sprawdź port i czy RTSP jest włączony w kamerze."
            )
        return "Kamera nie odpowiada w sieci. Sprawdź jej zasilanie, kabel i adres IP."
    if outcome == "stream_error":
        return "Połączenie działa, ale nie ma obrazu. Sprawdź ścieżkę strumienia i kodek kamery."
    return "Kamera odpowiada nietypowo. Użyj w panelu: Kamery, Edytuj, Wykryj połączenie."
