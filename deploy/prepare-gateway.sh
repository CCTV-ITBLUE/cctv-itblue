#!/usr/bin/env bash
# Urzędy certyfikatów, certyfikat bramy i sekret bramy. Jednorazowo, jako root:
#   sudo bash prepare-gateway.sh NAZWA_PAROWANIA NAZWA_PRACY
# Niczego nie nadpisuje. Sekret dopisuje do /etc/cctv-itblue.env i nie wypisuje go na ekran.
set -euo pipefail
[[ $# -eq 2 && $EUID -eq 0 ]] || { echo "Użycie: sudo bash $0 NAZWA_PAROWANIA NAZWA_PRACY" >&2; exit 2; }
pair=$1 work=$2 base=/etc/itblue env=/etc/cctv-itblue.env
for name in "$pair" "$work"; do
    [[ $name =~ ^[a-z0-9.-]+$ ]] || { echo "Nieprawidłowa nazwa: $name" >&2; exit 2; }
done
[[ ! -e $base ]] || { echo "$base już istnieje, nic nie zmieniono." >&2; exit 2; }
[[ -f $env ]] || { echo "Najpierw utwórz $env." >&2; exit 2; }
! grep -q '^PROBE_V2_' "$env" || { echo "$env ma już ustawienia sond." >&2; exit 2; }
getent group cctv >/dev/null || { echo "Brak grupy cctv." >&2; exit 2; }

work_dir=$(mktemp -d)
trap 'rm -rf -- "$work_dir"' EXIT
(
    umask 077
    cd "$work_dir"
    for ca in probe-client-ca gateway-ca; do
        openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -noenc -days 1825 -sha256 \
            -subj "/CN=ITBLUE $ca" -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
            -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout $ca.key -out $ca.pem 2>/dev/null
    done
    openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -noenc -sha256 \
        -subj "/CN=$work" -keyout gateway.key -out gateway.csr 2>/dev/null
    printf '%s\n' "basicConstraints=critical,CA:FALSE" "keyUsage=critical,digitalSignature" \
        "extendedKeyUsage=serverAuth" "subjectAltName=DNS:$pair,DNS:$work" \
        "authorityKeyIdentifier=keyid" "subjectKeyIdentifier=hash" > ext
    openssl x509 -req -in gateway.csr -CA gateway-ca.pem -CAkey gateway-ca.key -CAcreateserial \
        -days 820 -sha256 -extfile ext -out gateway.pem 2>/dev/null
    openssl verify -CAfile gateway-ca.pem gateway.pem >/dev/null
    openssl rand 32 | base64 | tr '+/' '-_' | tr -d '=\n' > secret
)
install -d -m 755 $base $base/tls
install -d -m 750 -g cctv $base/probe-ca
install -d -m 700 $base/nginx $base/gateway-ca
install -m 640 -g cctv "$work_dir/probe-client-ca.key" $base/probe-ca/
install -m 644 "$work_dir/probe-client-ca.pem" $base/probe-ca/
install -m 644 "$work_dir/probe-client-ca.pem" "$work_dir/gateway.pem" "$work_dir/gateway-ca.pem" $base/tls/
install -m 600 "$work_dir/gateway.key" $base/tls/
install -m 600 "$work_dir/gateway-ca.key" $base/gateway-ca/
install -m 600 /dev/null $base/nginx/probe-gateway-secret.conf
printf 'proxy_set_header X-ITBLUE-Probe-Gateway "%s";\n' "$(<"$work_dir/secret")" > $base/nginx/probe-gateway-secret.conf
printf '%s\n' "PROBE_V2_CA_CERT=$base/probe-ca/probe-client-ca.pem" "PROBE_V2_CA_KEY=$base/probe-ca/probe-client-ca.key" \
    "PROBE_V2_ENROLLMENT_URL=https://$pair" "PROBE_V2_GATEWAY_SECRET=$(<"$work_dir/secret")" >> "$env"
echo "Gotowe. Sondom przekaż publiczny plik $base/tls/gateway-ca.pem."
openssl x509 -in $base/tls/gateway.pem -noout -enddate -ext subjectAltName
