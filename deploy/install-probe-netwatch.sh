#!/usr/bin/env bash
# Strażnik sieci sondy. Jednorazowo, jako root na sondzie z agentem v2:
#   sudo bash install-probe-netwatch.sh            instalacja i start
#   sudo bash install-probe-netwatch.sh --remove   wyłączenie i usunięcie
set -euo pipefail
umask 022
[[ $EUID -eq 0 ]] || { echo "Uruchom przez sudo." >&2; exit 2; }
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
unit=/etc/systemd/system/cctv-probe-netwatch.service
lib=/usr/local/lib/itblue-probe-netwatch

if [[ ${1:-} == --remove ]]; then
    systemctl disable --now cctv-probe-netwatch.service 2>/dev/null || true
    rm -f "$unit"; rm -rf "$lib"
    systemctl daemon-reload
    echo "Strażnik sieci usunięty."
    exit 0
fi

[[ -f /etc/systemd/system/cctv-probe-v2.service ]] || { echo "Najpierw zainstaluj agenta v2." >&2; exit 2; }
command -v nmcli >/dev/null || { echo "Brak NetworkManagera (nmcli)." >&2; exit 2; }
nmcli device help 2>&1 | grep -qw connect || { echo "nmcli bez polecenia device connect." >&2; exit 2; }
test -f "$source_dir/../agent/netwatch.py"
test -f "$source_dir/cctv-probe-netwatch.service"
install -d -m 755 -o root -g root "$lib"
install -m 644 -o root -g root "$source_dir/../agent/netwatch.py" "$lib/netwatch.py"
/opt/itblue-probe-v2/current/.venv/bin/python -I -c "
import importlib.util as u
s = u.spec_from_file_location('netwatch', '$lib/netwatch.py')
m = u.module_from_spec(s); s.loader.exec_module(m)
r = m.default_route()
print('trasa domyślna:', r)
print('router odpowiada:' if m.router_answers(r) else 'UWAGA: router nie odpowiada na ping; strażnik zadziała dopiero, gdy odpowie choć raz.')"
install -m 644 -o root -g root "$source_dir/cctv-probe-netwatch.service" "$unit"
systemctl daemon-reload
systemctl enable --now cctv-probe-netwatch.service
sleep 3
systemctl is-active cctv-probe-netwatch.service
