#!/usr/bin/env bash
set -euo pipefail
umask 077

usage() {
  cat <<'EOF'
Usage:
  bash agent/certificates/issue.sh \
    --ca-cert <offline-ca.crt> \
    --ca-key <offline-ca.key> \
    --server-ip <private-proxmox-ipv4> \
    --client-cn <unique-proxui-client-cn> \
    --out-dir <new-output-directory>

Creates two leaf identities signed by the supplied offline CA:
  proxmox-host/: server.crt, server.key, client-ca.crt
  proxui-ct/:    client.crt, client.key, ca.crt

The CA private key is never copied to either output bundle.
EOF
}

CA_CERT=''
CA_KEY=''
SERVER_IP=''
CLIENT_CN=''
OUT_DIR=''

while (($#)); do
  case "$1" in
    --ca-cert) (($# >= 2)) || { usage >&2; exit 2; }; CA_CERT="$2"; shift 2 ;;
    --ca-key) (($# >= 2)) || { usage >&2; exit 2; }; CA_KEY="$2"; shift 2 ;;
    --server-ip) (($# >= 2)) || { usage >&2; exit 2; }; SERVER_IP="$2"; shift 2 ;;
    --client-cn) (($# >= 2)) || { usage >&2; exit 2; }; CLIENT_CN="$2"; shift 2 ;;
    --out-dir) (($# >= 2)) || { usage >&2; exit 2; }; OUT_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$CA_CERT" || -z "$CA_KEY" || -z "$SERVER_IP" || -z "$CLIENT_CN" || -z "$OUT_DIR" ]]; then
  usage >&2
  exit 2
fi
if [[ ! -f "$CA_CERT" || -L "$CA_CERT" || ! -f "$CA_KEY" || -L "$CA_KEY" ]]; then
  echo "CA certificate/key must be existing regular non-symlink files." >&2
  exit 1
fi
if [[ ! "$CLIENT_CN" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
  echo "Client CN must be 1-64 safe ASCII letters, digits, dot, underscore or hyphen." >&2
  exit 1
fi
if [[ -e "$OUT_DIR" || -L "$OUT_DIR" ]]; then
  echo "Output directory already exists; choose a new empty path." >&2
  exit 1
fi
command -v openssl >/dev/null 2>&1 || { echo "OpenSSL is required." >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "Python 3 is required for strict IP validation." >&2; exit 1; }
command -v install >/dev/null 2>&1 || { echo "The install utility is required." >&2; exit 1; }

python3 - "$SERVER_IP" <<'PY'
import ipaddress
import sys

try:
    address = ipaddress.ip_address(sys.argv[1])
except ValueError:
    raise SystemExit("Server address must be a valid IPv4 literal.")
if not isinstance(address, ipaddress.IPv4Address):
    raise SystemExit("Server address must be IPv4.")
private_ranges = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
if not any(address in network for network in private_ranges):
    raise SystemExit("Server address must be in an RFC1918 private range.")
if address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved:
    raise SystemExit("Server address is reserved or non-routable.")
PY

key_mode="$(stat -c '%a' "$CA_KEY")"
if (( (8#$key_mode & 077) != 0 )); then
  echo "Offline CA private key must have mode 0600 or stricter." >&2
  exit 1
fi

openssl x509 -in "$CA_CERT" -noout >/dev/null
openssl pkey -in "$CA_KEY" -check -noout >/dev/null
openssl x509 -in "$CA_CERT" -noout -ext basicConstraints | grep -q 'CA:TRUE' || {
  echo "The supplied certificate is not a CA certificate." >&2
  exit 1
}
openssl x509 -in "$CA_CERT" -noout -ext keyUsage | grep -Eq 'Certificate Sign|keyCertSign' || {
  echo "The CA certificate must allow certificate signing." >&2
  exit 1
}

cert_public="$(openssl x509 -in "$CA_CERT" -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256)"
key_public="$(openssl pkey -in "$CA_KEY" -pubout -outform DER | openssl dgst -sha256)"
if [[ "$cert_public" != "$key_public" ]]; then
  echo "The CA certificate and private key do not match." >&2
  exit 1
fi

mkdir -m 0700 -p "$OUT_DIR"
mkdir -m 0700 "$OUT_DIR/proxmox-host" "$OUT_DIR/proxui-ct"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$WORK_DIR/server.key"
openssl req -new -key "$WORK_DIR/server.key" -out "$WORK_DIR/server.csr" -subj "/CN=his-agent"
cat > "$WORK_DIR/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:$SERVER_IP
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EOF

openssl x509 -req -in "$WORK_DIR/server.csr" -CA "$CA_CERT" -CAkey "$CA_KEY" \
  -set_serial "0x$(openssl rand -hex 16)" -days 397 -sha256 \
  -extfile "$WORK_DIR/server.ext" -out "$WORK_DIR/server.crt"

openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$WORK_DIR/client.key"
openssl req -new -key "$WORK_DIR/client.key" -out "$WORK_DIR/client.csr" -subj "/CN=$CLIENT_CN"
cat > "$WORK_DIR/client.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=clientAuth
subjectAltName=URI:urn:proxui:instance:$CLIENT_CN
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EOF

openssl x509 -req -in "$WORK_DIR/client.csr" -CA "$CA_CERT" -CAkey "$CA_KEY" \
  -set_serial "0x$(openssl rand -hex 16)" -days 397 -sha256 \
  -extfile "$WORK_DIR/client.ext" -out "$WORK_DIR/client.crt"

openssl verify -CAfile "$CA_CERT" -purpose sslserver -verify_ip "$SERVER_IP" "$WORK_DIR/server.crt"
openssl verify -CAfile "$CA_CERT" -purpose sslclient "$WORK_DIR/client.crt"

install -m 0644 "$CA_CERT" "$OUT_DIR/proxmox-host/client-ca.crt"
install -m 0644 "$WORK_DIR/server.crt" "$OUT_DIR/proxmox-host/server.crt"
install -m 0600 "$WORK_DIR/server.key" "$OUT_DIR/proxmox-host/server.key"
install -m 0644 "$CA_CERT" "$OUT_DIR/proxui-ct/ca.crt"
install -m 0644 "$WORK_DIR/client.crt" "$OUT_DIR/proxui-ct/client.crt"
install -m 0600 "$WORK_DIR/client.key" "$OUT_DIR/proxui-ct/client.key"

echo "Issued server and client certificates valid for 397 days."
echo "Proxmox host bundle: $OUT_DIR/proxmox-host"
echo "ProxUI CT bundle:    $OUT_DIR/proxui-ct"
echo "Allowed client CN:   $CLIENT_CN"
echo "Server IP SAN:      $SERVER_IP"
echo "The CA private key was not copied. Keep it offline."
