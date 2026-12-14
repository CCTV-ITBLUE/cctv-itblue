#!/usr/bin/env bash
# Ekran sondy na konsoli (monitor HDMI). Uruchom jako root na sondzie z agentem v2.
#   sudo bash install-probe-screen.sh            instalacja i start
#   sudo bash install-probe-screen.sh --remove   przywrócenie zwykłej konsoli logowania
set -euo pipefail
umask 022
[[ $EUID -eq 0 ]] || { echo "Uruchom przez sudo." >&2; exit 2; }
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
unit=/etc/systemd/system/cctv-probe-screen.service
rules=/etc/udev/rules.d/90-cctv-probe-screen.rules
dropin=/etc/systemd/system/cctv-probe-v2.service.d/screen.conf

if [[ ${1:-} == --remove ]]; then
    systemctl disable --now cctv-probe-screen.service 2>/dev/null || true
    rm -f "$unit" "$dropin" "$rules"
    rmdir --ignore-fail-on-non-empty "$(dirname "$dropin")"
    systemctl daemon-reload
    systemctl restart cctv-probe-v2.service
    systemctl enable --now getty@tty1.service
    echo "Ekran sondy usunięty, konsola logowania przywrócona."
    exit 0
fi

[[ -f /etc/systemd/system/cctv-probe-v2.service ]] || { echo "Najpierw zainstaluj agenta v2." >&2; exit 2; }
test -f "$source_dir/cctv-probe-screen.service"
getent group cctv-probe >/dev/null || { echo "Brak grupy cctv-probe (agent v2)." >&2; exit 2; }
id cctv-screen >/dev/null 2>&1 ||
    useradd --system --no-create-home --shell /usr/sbin/nologin --user-group cctv-screen

# Agent: katalog z migawką stanu, czytelny dla grupy cctv-probe (do której należy ekran).
install -d -m 0755 "$(dirname "$dropin")"
cat >"$dropin" <<'CONF'
[Service]
RuntimeDirectory=cctv-probe-v2
RuntimeDirectoryMode=0750
CONF
install -m 0644 "$source_dir/cctv-probe-screen.service" "$unit"
install -m 0644 "$source_dir/90-cctv-probe-screen.rules" "$rules"
udevadm control --reload
systemctl daemon-reload
systemctl restart cctv-probe-v2.service
systemctl disable --now getty@tty1.service
systemctl enable --now cctv-probe-screen.service
echo "Ekran sondy działa na konsoli. Zdalnie: python -m agent.screen (bez --kiosk)."
echo "Cofnięcie: sudo bash install-probe-screen.sh --remove"
