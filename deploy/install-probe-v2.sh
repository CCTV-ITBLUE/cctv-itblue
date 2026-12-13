#!/usr/bin/env bash
set -euo pipefail
umask 022

if [[ $# -lt 2 || $# -gt 3 || $EUID -ne 0 ]]; then
    echo "Użycie: sudo bash install-probe-v2.sh PLIK_INI PUBLICZNY_CA [KATALOG_WHEELI]" >&2
    exit 2
fi

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
config=$(realpath -- "$1")
ca=$(realpath -- "$2")
root=/opt/itblue-probe-v2
state=/var/lib/cctv-probe-v2
config_path=/etc/cctv-probe-v2.ini
ca_path=/etc/cctv-probe-pilot-ca.pem
unit=/etc/systemd/system/cctv-probe-v2.service
[[ $(uname -m) == aarch64 ]] || { echo "Wymagany system ARM64." >&2; exit 2; }
python3 - <<'PY'
import sys, ssl, sqlite3
if not (3, 12) <= sys.version_info[:2] <= (3, 14) or not ssl.HAS_TLSv1_3:
    raise SystemExit("Wymagany Python 3.12–3.14 z TLS 1.3.")
PY
test -r "$config" && test -r "$ca" && test -r "$source_dir/requirements-probe.txt"
for destination in "$root/current" "$config_path" "$ca_path" "$unit" "$state"; do
    if [[ -e "$destination" || -L "$destination" ]]; then
        echo "Ścieżka już istnieje: $destination. Instalator służy do pierwszej instalacji." >&2
        exit 2
    fi
done

python3 - "$config" "$ca" <<'PY'
import configparser
import ssl
import sys
from urllib.parse import urlsplit

parser = configparser.ConfigParser(interpolation=None)
with open(sys.argv[1], encoding="utf-8") as file:
    parser.read_file(file)
cfg = parser["probe"]
assert cfg["state_dir"] == "/var/lib/cctv-probe-v2"
assert cfg["ca_file"] == "/etc/cctv-probe-pilot-ca.pem"
for field in ("server_url", "enrollment_url"):
    url = urlsplit(cfg[field])
    assert url.scheme == "https" and url.hostname and url.username is None
    assert url.path in ("", "/") and not url.query and not url.fragment
ssl.create_default_context(cafile=sys.argv[2])
PY

pip_source=()
if [[ $# -eq 3 ]]; then
    pip_source=(--no-index --find-links "$(realpath -- "$3")")
    python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 13))' ||
        { echo "Dołączone pakiety offline wymagają Pythona 3.13." >&2; exit 2; }
fi

install -d -m 0755 "$root/releases"
release=$(mktemp -d "$root/releases/agent.XXXXXXXX")
chmod 0755 "$release"
cp -r -- "$source_dir/agent" "$release/agent"
python3 -m venv "$release/.venv"
"$release/.venv/bin/python" -m pip --isolated install --require-hashes --only-binary=:all: "${pip_source[@]}" -r "$source_dir/requirements-probe.txt"
(cd "$release" && .venv/bin/python -c 'import cv2, ssl, sqlite3; import agent.probe_v2')

getent passwd cctv-probe >/dev/null ||
    useradd --system --user-group --home-dir "$state" --shell /usr/sbin/nologin cctv-probe
group=$(id -gn cctv-probe)
install -d -m 0700 -o cctv-probe -g "$group" "$state"
install -m 0644 "$config" "$config_path"
install -m 0644 "$ca" "$ca_path"
ln -s -- "$release" "$root/current"
sed -e "s/^Group=.*/Group=$group/" "$source_dir/cctv-probe-v2.service" > "$unit"
systemd-analyze verify "$unit"
systemctl daemon-reload
systemctl enable --now cctv-probe-v2
echo "Sonda działa. Dodaj ją w panelu: Sondy, Sondy znalezione w sieci."
