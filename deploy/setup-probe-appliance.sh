#!/usr/bin/env bash
# Turns a Raspberry Pi with the desktop system into a probe that starts straight into its own screen.
#
#   sudo bash deploy/setup-probe-appliance.sh --check        show what would go, change nothing
#   sudo bash deploy/setup-probe-appliance.sh --boot         start-up picture and console start
#   sudo bash deploy/setup-probe-appliance.sh --remove-desktop   uninstall the desktop
#   sudo bash deploy/setup-probe-appliance.sh --undo-boot    back to the previous start-up
#
# Restarts nothing by itself. Use --boot, restart, look at the screen, and only then remove the desktop.
# Never touches: /home, the probe program and its data, Docker, network connections, SSH, WireGuard.
set -euo pipefail

MODE="${1:---check}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SAVED=/var/backups/itblue/appliance
BOOT=/boot/firmware
THEME=/usr/share/plymouth/themes/itblue

# What makes the desktop. Everything installed only for these goes with them.
DESKTOP=(
  'rpd-*' 'lightdm*' labwc wayvnc 'realvnc-vnc-*' rpi-connect 'chromium*' 'firefox*' 'libreoffice*'
  'kicad*' 'scratch*' claws-mail zenmap code-the-classics thonny geany vlc mousepad 'xserver-xorg*'
  cups cups-browsed modemmanager
)
# What the probe needs. The script stops if any of these is on the list to remove.
NEEDED=(
  python3 python3-venv ffmpeg iputils-ping openssh-server sudo wireguard-tools network-manager
  wpasupplicant iw rfkill wireless-regdb firmware-brcm80211 raspi-config raspi-firmware rpi-eeprom
  raspberrypi-sys-mods raspi-utils plymouth kbd console-setup keyboard-configuration initramfs-tools
  linux-image-rpi-2712 linux-image-rpi-v8 "linux-image-$(uname -r)" systemd-timesyncd ca-certificates
  curl openssl nmap cron logrotate avahi-daemon docker-ce docker-ce-cli docker.io containerd.io containerd
  docker-compose-plugin docker-buildx-plugin netplan.io dbus polkitd locales
)

say() { printf '%s\n' "$*"; }
die() { printf 'STOP: %s\n' "$*" >&2; exit 1; }
installed() { dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' "$@" 2>/dev/null | awk '$1=="ii"{print $2}' | sort -u; }

[[ $EUID -eq 0 ]] || die "uruchom przez sudo"
[[ -f $BOOT/cmdline.txt ]] || die "to nie wygląda na Raspberry Pi OS"
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

mapfile -t gone < <(installed "${DESKTOP[@]}")
mapfile -t needed < <(installed "${NEEDED[@]}")

# With the needed packages counted as installed on purpose, without writing that anywhere.
plan() {
  local states
  states="$(mktemp)"
  cp /var/lib/apt/extended_states "$states"
  apt-mark -o Dir::State::extended_states="$states" manual "${needed[@]}" >/dev/null
  apt-get -o Dir::State::extended_states="$states" -s purge --autoremove "${gone[@]}" |
    awk '/^(Purg|Remv) /{print $2}' | sort -u
  rm -f "$states"
}

check_plan() {
  mapfile -t removed < <(plan)
  ((${#removed[@]})) || die "pusta lista do usunięcia"
  local hit
  hit="$(comm -12 <(printf '%s\n' "${removed[@]%%:*}" | sort -u) <(printf '%s\n' "${needed[@]}" | sort -u))"
  [[ -z $hit ]] || die "na liście są potrzebne pakiety: $hit"
}

save() {
  install -d -m 700 "$SAVED"
  # The first copy is the original state. Later runs must not replace it.
  [[ -e $SAVED/cmdline.txt ]] || cp -a "$BOOT/cmdline.txt" "$SAVED/cmdline.txt"
  [[ -e $SAVED/config.txt ]] || cp -a "$BOOT/config.txt" "$SAVED/config.txt"
  [[ -e $SAVED/target ]] || systemctl get-default >"$SAVED/target"
  [[ -e $SAVED/theme ]] || plymouth-set-default-theme >"$SAVED/theme"
  [[ -e $SAVED/manual.txt ]] || apt-mark showmanual >"$SAVED/manual.txt"
  [[ -e $SAVED/packages.txt ]] || dpkg --get-selections >"$SAVED/packages.txt"
}

boot() {
  save
  install -d -m 755 "$THEME"
  install -m 644 "$HERE"/plymouth/itblue/* "$THEME/"
  local line word
  line="$(tr -d '\n' <"$BOOT/cmdline.txt")"
  [[ $line == *root=* ]] || die "nieznana postać cmdline.txt"
  for word in quiet splash plymouth.ignore-serial-consoles logo.nologo vt.global_cursor_default=0; do
    [[ " $line " == *" $word "* ]] || line+=" $word"
  done
  printf '%s\n' "$line" >"$BOOT/cmdline.txt.new"
  mv "$BOOT/cmdline.txt.new" "$BOOT/cmdline.txt"
  grep -q '^disable_splash=1' "$BOOT/config.txt" ||
    printf '\n[all]\n# IT-BLUE CCTV: bez tęczowego obrazu przed ekranem startowym\ndisable_splash=1\n' >>"$BOOT/config.txt"
  systemctl set-default multi-user.target
  plymouth-set-default-theme itblue
  update-initramfs -u
  sync
  say "Ekran startowy gotowy. Zmiana będzie widoczna po ponownym uruchomieniu."
}

undo_boot() {
  [[ -f $SAVED/cmdline.txt && -f $SAVED/config.txt ]] || die "brak kopii w $SAVED"
  cp "$SAVED/cmdline.txt" "$BOOT/cmdline.txt"
  cp "$SAVED/config.txt" "$BOOT/config.txt"
  systemctl set-default "$(cat "$SAVED/target")"
  plymouth-set-default-theme "$(cat "$SAVED/theme")" || plymouth-set-default-theme text
  update-initramfs -u
  sync
  say "Przywrócono poprzedni sposób startu."
}

remove_desktop() {
  [[ $(systemctl get-default) == multi-user.target ]] || die "najpierw --boot i ponowne uruchomienie"
  ! systemctl is-active --quiet lightdm || die "pulpit jeszcze działa, najpierw uruchom urządzenie ponownie"
  ((${#gone[@]})) || { say "Pulpitu już nie ma."; return; }
  check_plan
  save
  local owner=""
  if [[ " ${gone[*]} " == *" rpi-connect "* ]]; then
    # The same remote access without the desktop: the console in a browser stays.
    owner="$(getent passwd 1000 | cut -d: -f1)"
    apt-get update -qq || true
    apt-get -y install rpi-connect-lite
    mapfile -t gone < <(installed "${DESKTOP[@]}")
    [[ -z $owner ]] || loginctl enable-linger "$owner"
  fi
  apt-mark manual "${needed[@]}" >/dev/null
  check_plan
  apt-get -y purge --autoremove "${gone[@]}"
  apt-get clean
  local unit
  for unit in bluetooth.service nfs-blkmap.service rpcbind.service rpcbind.socket; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
  done
  systemctl daemon-reload
  boot
  say "Pulpit usunięty. Lista poprzednich pakietów: $SAVED/packages.txt"
}

case "$MODE" in
  --check)
    ((${#gone[@]})) || { say "Pulpitu już nie ma."; exit 0; }
    check_plan
    say "Wskazane pakiety (${#gone[@]}): ${gone[*]}"
    say "Razem z zależnościami do usunięcia: ${#removed[@]}"
    printf '  %s\n' "${removed[@]}"
    ;;
  --boot) boot ;;
  --undo-boot) undo_boot ;;
  --remove-desktop) remove_desktop ;;
  *) die "nieznana opcja $MODE" ;;
esac
