#!/usr/bin/env bash
# Zdalna aktualizacja programu sondy z panelu. Jednorazowo, jako root na sondzie z agentem v2:
#   sudo bash install-probe-update.sh update-signing.pub
# Plik update-signing.pub to klucz publiczny z centrali (scripts/agent_package.py keygen).
set -euo pipefail
umask 022
[[ $EUID -eq 0 ]] || { echo "Uruchom przez sudo." >&2; exit 2; }
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
key=${1:?Podaj plik klucza publicznego centrali}
[[ -f /etc/systemd/system/cctv-probe-v2.service ]] || { echo "Najpierw zainstaluj agenta v2." >&2; exit 2; }
grep -q "BEGIN PUBLIC KEY" "$key" || { echo "To nie jest klucz publiczny." >&2; exit 2; }
! grep -q "PRIVATE" "$key" || { echo "Klucz prywatny nie może trafić na sondę." >&2; exit 2; }
test -f "$source_dir/../agent/update.py"
test -f "$source_dir/cctv-probe-update.path"
test -f "$source_dir/cctv-probe-update.service"

version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' /opt/itblue-probe-v2/current/agent/__init__.py)
python3 -c "import sys; v=tuple(map(int, sys.argv[1].split('.'))); sys.exit(v < (1, 5, 0))" "$version" ||
    { echo "Sonda ma wersję $version; najpierw wgraj 1.5.0 lub nowszą." >&2; exit 2; }

install -d -m 755 -o root -g root /usr/local/lib/itblue-probe-update /var/lib/cctv-probe-update
install -m 644 -o root -g root "$source_dir/../agent/update.py" /usr/local/lib/itblue-probe-update/probe_update.py
install -d -m 755 -o root -g root /etc/cctv-probe-v2
install -m 644 -o root -g root "$key" /etc/cctv-probe-v2/update-signing.pub
install -m 644 -o root -g root "$source_dir/cctv-probe-update.service" /etc/systemd/system/
install -m 644 -o root -g root "$source_dir/cctv-probe-update.path" /etc/systemd/system/
/opt/itblue-probe-v2/current/.venv/bin/python -I -c "
import importlib.util as u
s = u.spec_from_file_location('probe_update', '/usr/local/lib/itblue-probe-update/probe_update.py')
m = u.module_from_spec(s); s.loader.exec_module(m)
from cryptography.hazmat.primitives.serialization import load_pem_public_key
load_pem_public_key(open('/etc/cctv-probe-v2/update-signing.pub', 'rb').read())
print('program instalujący gotowy')"
systemctl daemon-reload
systemctl enable cctv-probe-update.service
systemctl enable --now cctv-probe-update.path
systemctl is-active cctv-probe-update.path
