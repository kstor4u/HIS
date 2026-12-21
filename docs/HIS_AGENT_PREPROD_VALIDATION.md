# HIS mTLS agent — pre-production validation plan

This procedure is the mandatory gate before enabling the host agent on any real Proxmox node. CI verifies code and simulated behavior; it does not validate Proxmox CLI behavior under the systemd sandbox, the host firewall, or real mTLS routing.

**Do not run this first on the production Proxmox host.** Use a disposable/pre-production Proxmox installation with representative test guests and no valuable data. Record the exact Proxmox VE, Debian, kernel, systemd, Python and QEMU guest-agent versions used.

## 1. Preconditions and installation review

- [ ] The HIS mTLS protocol, systemd installer, certificate issuer and integration tests are merged.
- [ ] The ProxUI mTLS client is merged but remains disabled until its certificate files and all `HIS_AGENT_*` values are explicitly configured.
- [ ] A dedicated CA has been created on a trusted administration workstation. Its private key is encrypted, backed up securely and kept offline.
- [ ] Server and client leaf certificates were issued with separate EKUs; the server certificate contains the exact Proxmox host IP as an IP SAN.
- [ ] The ProxUI client certificate has a unique CN. That exact CN is configured in `HIS_ALLOWED_CLIENT_CN`.
- [ ] Server private key is root-owned mode 0600. The host CA certificate and server certificate are root-owned and not writable by group/other.
- [ ] ProxUI client files are owned by UID 1000 in the ProxUI CT; client key mode is 0600 and the mounted directory is mode 0700.
- [ ] The ProxUI Compose overlay is optional and is not part of the default stack.
- [ ] TCP/9443 is not exposed to the Internet or the general LAN.

Install the agent files on the disposable Proxmox host:

```bash
sudo bash agent/install.sh --install
```

The installer must leave the service disabled and stopped. Review `/etc/his-agent/agent.env`, certificate paths and file permissions manually. Keep `HIS_AGENT_BIND=127.0.0.1` until the host firewall rule is prepared.

## 2. Validate systemd restrictions before enabling

Run the static checks:

```bash
sudo systemd-analyze verify /etc/systemd/system/his-agent.service
sudo systemd-analyze security his-agent.service
systemctl is-enabled his-agent.service
systemctl is-active his-agent.service
```

The expected initial service state is disabled/inactive. Review the unit and verify that:
- `/opt/his/agent` and `/etc/his-agent` are read-only to the service;
- only `/var/lib/his-agent` is writable for the persistent job database;
- the database directory is root-owned mode 0700 and the database file is root-owned mode 0600;
- `NoNewPrivileges`, filesystem/kernel restrictions, address-family restrictions and resource limits are active;
- the process runs as root only because the fixed Proxmox `pct`/`qm` commands require host privileges.

**High-risk compatibility checks:** `ProtectControlGroups=true`, `ProtectSystem=strict`, `PrivateTmp=true` and the read-only filesystem policy may affect `pct`, `qm`, QEMU guest-agent sockets or Proxmox lock paths. Do not weaken the unit broadly if a command fails. Identify the exact required path/capability, make the smallest reviewed exception, and rerun the complete matrix.

## 3. Network and listener validation

Before starting the service:
1. Set `HIS_AGENT_BIND` to the intended private Proxmox host IPv4 address, not `0.0.0.0`.
2. Configure the host firewall to allow TCP/9443 only from the exact ProxUI CT IP.
3. Confirm no other host or LAN address is allowed.
4. Confirm `HIS_ALLOWED_CLIENT_CN` contains only the unique ProxUI client CN.

After the explicit human GO to start on the disposable host:

```bash
sudo systemctl enable --now his-agent.service
sudo systemctl status --no-pager his-agent.service
sudo journalctl -u his-agent.service -n 100 --no-pager
sudo ss -lntp | grep ':9443'
```

Verify the listener is bound only to the intended private host IP and port 9443. If it binds to loopback, all-interface wildcard, an unexpected address, or a second port, stop the test and investigate.

## 4. mTLS handshake from the ProxUI CT

From the ProxUI CT, using its mounted certificate bundle:

```bash
curl --fail --silent --show-error \
  --cacert /run/secrets/his-agent/ca.crt \
  --cert /run/secrets/his-agent/client.crt \
  --key /run/secrets/his-agent/client.key \
  https://<PROXMOX_PRIVATE_IPV4>:9443/health

curl --fail --silent --show-error \
  --cacert /run/secrets/his-agent/ca.crt \
  --cert /run/secrets/his-agent/client.crt \
  --key /run/secrets/his-agent/client.key \
  https://<PROXMOX_PRIVATE_IPV4>:9443/capabilities
```

Expected:
- `/health` returns protocol version 1 and status `ok`.
- `/capabilities` lists only operation `status` and the fixed 13-service allowlist.
- TLS hostname/IP validation succeeds using the configured CA and server IP SAN.

Negative checks:
- [ ] No client certificate: TLS handshake fails.
- [ ] Client certificate signed by an untrusted CA: TLS handshake fails.
- [ ] Client certificate signed by the trusted CA but with a CN not in the allowlist: HTTP 403.
- [ ] Request from a source address other than the ProxUI CT: blocked by firewall.
- [ ] HTTP/plaintext, DNS names, redirects and non-9443 endpoints are not used by ProxUI.

## 5. Exercise one read-only job end to end

Create a single status request from the ProxUI CT. Use a fresh UUID and UTC timestamp:

```bash
REQUEST_ID="$(cat /proc/sys/kernel/random/uuid)"
ISSUED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
cat > /tmp/his-status-request.json <<EOF
{"protocolVersion":1,"requestId":"$REQUEST_ID","issuedAt":"$ISSUED_AT","serviceId":"swag","operation":"status"}
EOF

curl --fail --silent --show-error \
  --cacert /run/secrets/his-agent/ca.crt \
  --cert /run/secrets/his-agent/client.crt \
  --key /run/secrets/his-agent/client.key \
  -H 'Content-Type: application/json' \
  --data-binary @/tmp/his-status-request.json \
  https://<PROXMOX_PRIVATE_IPV4>:9443/jobs
```

Record the returned `jobId`, then poll:

```bash
curl --fail --silent --show-error \
  --cacert /run/secrets/his-agent/ca.crt \
  --cert /run/secrets/his-agent/client.crt \
  --key /run/secrets/his-agent/client.key \
  https://<PROXMOX_PRIVATE_IPV4>:9443/jobs/<JOB_UUID>
```

Expected progression: `queued` → `running` → `succeeded` or `failed`. A successful result contains only the normalized status schema; it must not contain command output, environment variables, tokens, private keys, IP inventories or logs.

Idempotency checks:
- [ ] Resubmit the exact same request file: the API returns the same job ID and does not enqueue a second execution.
- [ ] Reuse the same request ID with a different body: request is rejected as `request_id_reused`.
- [ ] Restart the agent while a read-only job is running: after restart, the job is safely requeued and eventually completes.
- [ ] Completed jobs remain queryable until their documented retention expiry.

## 6. Negative protocol and authorization tests

All of these must fail closed:

| Test | Expected result |
|---|---|
| Unknown service ID | HTTP 400 |
| Operation `install`, `reconfigure` or `remove` | HTTP 400 |
| Extra JSON field or duplicate JSON key | HTTP 400 |
| Missing/invalid timestamp or timestamp outside 60 seconds | HTTP 400 |
| Request body over 4096 bytes | HTTP 400 |
| Non-JSON content type | HTTP 415 |
| Query string on endpoint | HTTP 400 |
| Request ID reused with a different body | HTTP 409 |
| Pending/running queue reaches 128 jobs | HTTP 409 |
| Unknown job UUID | HTTP 404 |
| Client CN not allowlisted | HTTP 403 |

Confirm the service does not log request bodies, certificate private material, command output or exception text. Check that the SQLite database, WAL and SHM files remain inside the root-only state directory.

## 7. Validate all fixed probes under the systemd sandbox

Run each service status probe against a representative disposable guest. Do not skip a probe because its guest is stopped; stopped-guest behavior must be verified too.

- [ ] `proxui` — CT 114 and the fixed ProxUI Compose components.
- [ ] `docker` — VM 103 power state.
- [ ] `docker-engine` — Docker daemon state via QEMU guest agent.
- [ ] `docker-apps` — only the fixed Compose files and known service names.
- [ ] `swag` — CT 101 and the fixed SWAG container.
- [ ] `monitor` — CT 110 and fixed monitoring services.
- [ ] `dns` — CT 109 AdGuardHome service state.
- [ ] `mail` — CT 108 fixed mail Compose service.
- [ ] `crowdsec` — embedded container state only.
- [ ] `node` — CT 107 fixed Node/Mongo services.
- [ ] `xmrig` — CT 105 systemd unit state.
- [ ] `ai` — CT 111 Ollama and Open WebUI service state.
- [ ] `wireguard` — CT 106 unit state only; no peer, key or traffic details.

The 13 probes must not create guests, install packages, change configurations, restart services, alter firewall/network state, read secrets or execute user-provided shell. The Docker app probe reports only its fixed allowlisted component states. Portal, ARR, Maps, Files and dynamic Webapps are not remotely probed in this tranche.

## 8. ProxUI interface and role checks

With all five `HIS_AGENT_*` variables configured and the optional Compose overlay mounted, restart the ProxUI backend and verify:

- [ ] `GET /api/his/services` reports `statusReady: true` and keeps `executionReady: false`.
- [ ] An administrator sees status controls only for services advertised by the agent.
- [ ] Status submission returns a job and the UI polls until a terminal state.
- [ ] A non-administrator cannot submit or poll HIS jobs.
- [ ] Catalogue users cannot trigger installation, reconfiguration, removal or arbitrary commands.
- [ ] If the agent is unavailable, the catalogue remains usable and reports status unavailable.
- [ ] If mTLS settings are empty, the default deployment remains disconnected and no listener is contacted.

## 9. Stop conditions and rollback

Stop and record NO-GO if:
- any status probe fails only when the systemd sandbox is active;
- any request can invoke an operation other than `status`;
- the listener is reachable from outside the allowed ProxUI CT address;
- a client without an allowed certificate can access an endpoint;
- secrets or raw command output appear in API responses or logs;
- any guest, service, network or firewall state changes during a status request;
- job deduplication, persistence or output bounds fail.

Rollback on the disposable host:
```bash
sudo systemctl disable --now his-agent.service
sudo systemctl status --no-pager his-agent.service
```

Remove the TCP/9443 firewall allowance, restore `HIS_AGENT_BIND=127.0.0.1`, clear the ProxUI `HIS_AGENT_*` values and restart the backend. Preserve logs and test artifacts for investigation, but never retain private keys in the test report.

## 10. GO/NO-GO record

Record the tested Proxmox VE version, Debian/kernel/systemd/Python versions, guest-agent versions, firewall rule, certificate issuer/expiry and test results for all 13 probes. A human must explicitly approve the exact tested environment before any production enablement.

Passing CI or this disposable test plan is not blanket approval for future mutation operations. Every future HIS write operation requires a separate protocol, authorization, audit, confirmation, rollback and test review.
