#!/usr/bin/env bash
set -euo pipefail

AGENT_SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEST_DIR="/opt/his/agent"
ETC_DIR="/etc/his-agent"
TLS_DIR="${ETC_DIR}/tls"
STATE_DIR="/var/lib/his-agent"
UNIT_SOURCE="${AGENT_SOURCE_DIR}/systemd/his-agent.service"
UNIT_DEST="/etc/systemd/system/his-agent.service"

usage() {
  cat <<'EOF'
Usage: sudo bash agent/install.sh --install

Installs the read-only HIS mTLS agent source and a disabled systemd unit.
It does not generate certificates, enable/start the service, open firewall
ports, or configure the allowed ProxUI client identity.
EOF
}

if [[ "${#}" -ne 1 || "${1}" != "--install" ]]; then
  usage >&2
  exit 2
fi
if [[ "${EUID}" -ne 0 ]]; then
  echo "This installer must run as root." >&2
  exit 1
fi
if [[ ! -f "${UNIT_SOURCE}" ]]; then
  echo "Missing systemd unit: ${UNIT_SOURCE}" >&2
  exit 1
fi

install -d -o root -g root -m 0755 "${DEST_DIR}" "${DEST_DIR}/wrappers"
install -d -o root -g root -m 0700 "${ETC_DIR}" "${TLS_DIR}" "${STATE_DIR}"

for source in dispatch.py protocol.py job_store.py server.py; do
  install -o root -g root -m 0644 "${AGENT_SOURCE_DIR}/${source}" "${DEST_DIR}/${source}"
done

find "${AGENT_SOURCE_DIR}/wrappers" -maxdepth 1 -type f -name '*.py' -print0 |
  while IFS= read -r -d '' wrapper; do
    install -o root -g root -m 0644 "${wrapper}" "${DEST_DIR}/wrappers/"
  done

install -o root -g root -m 0644 "${UNIT_SOURCE}" "${UNIT_DEST}"

ENV_FILE="${ETC_DIR}/agent.env"
if [[ -L "${ENV_FILE}" || ( -e "${ENV_FILE}" && ! -f "${ENV_FILE}" ) ]]; then
  echo "Refusing to overwrite a non-regular or symbolic-link environment file: ${ENV_FILE}" >&2
  exit 1
fi
if [[ ! -e "${ENV_FILE}" ]]; then
  umask 077
  cat > "${ENV_FILE}" <<'EOF'
# Keep the listener on loopback until the host firewall and client identity are configured.
HIS_AGENT_BIND=127.0.0.1
HIS_AGENT_PORT=9443
HIS_AGENT_DB=/var/lib/his-agent/jobs.sqlite3
HIS_AGENT_CERT=/etc/his-agent/tls/server.crt
HIS_AGENT_KEY=/etc/his-agent/tls/server.key
HIS_AGENT_CLIENT_CA=/etc/his-agent/tls/client-ca.crt
# Comma-separated exact client certificate Common Names. Empty disables startup.
HIS_ALLOWED_CLIENT_CN=
# Optional: root-owned file (one CN per line) re-read on every request. When set it
# replaces HIS_ALLOWED_CLIENT_CN, so removing a CN there revokes that client at once.
# HIS_ALLOWED_CLIENT_CN_FILE=/etc/his-agent/allowed-clients
HIS_AGENT_WORKERS=3
HIS_AGENT_RATE_LIMIT_PER_MINUTE=120
HIS_AGENT_RESULT_CACHE_SECONDS=10
EOF
fi
chown root:root "${ENV_FILE}"
chmod 0600 "${ENV_FILE}"

systemctl daemon-reload

cat <<'EOF'
HIS agent files installed. The service remains DISABLED and STOPPED.

Before enabling it:
  1. Provision a dedicated CA and server/client certificates through a trusted process.
  2. Install server.crt, server.key and client-ca.crt in /etc/his-agent/tls.
  3. Keep the CA private key offline; set server.key to root:root mode 0600.
  4. Edit /etc/his-agent/agent.env and set HIS_ALLOWED_CLIENT_CN to the exact
     Common Name of the ProxUI client certificate.
  5. Keep HIS_AGENT_BIND=127.0.0.1 until the Proxmox firewall is restricted to
     the ProxUI CT address; then bind only to the intended private host IP.
  6. Validate the systemd sandbox and all fixed probes on a disposable
     pre-production Proxmox host before starting the service.

Only after those checks, explicitly run:
  systemctl enable --now his-agent.service

The installer does not open firewall ports or start the service.
EOF
