# HIS host-agent groundwork

**Status: development only. A source-level mTLS listener and read-only job API now exist, but no service is installed, enabled, exposed, or connected to ProxUI.**

## Fixed ProxUI status probe

`wrappers/proxui_status.py` is an isolated, read-only status candidate.

- Targets CT 114 only; guest ID is a code constant, never an argument or environment override.
- Uses fixed absolute command paths and argument arrays; never invokes a shell.
- Does not source `install.sh`, `MANIFEST`, `main.sh`, or any HIS module.
- Does not accept command-line arguments.
- Does not return raw command output, IP addresses, domains, environment variables, or logs.
- Enforces its timeout and 16 KiB stdout cap while streaming output.
- Requires all three expected Compose services (`backend`, `frontend`, `mongodb`) before reporting a healthy aggregate state.

## Fixed SWAG status probe

`wrappers/swag_status.py` checks CT 101 and, only when it is running, inspects the fixed Docker container `swag` using `docker inspect --format {{.State.Status}}`. It returns only a normalized state; it does not expose Nginx configuration, certificates, domains, IPs, logs, or container metadata. The probe fails closed on unknown states and has no caller-controlled arguments.

This confirms only the container process state, not certificate validity, reverse-proxy correctness, or external reachability.

## Fixed Docker VM power-state probe

`wrappers/docker_vm_status.py` reports only the Proxmox power state of VM 103 using `qm status 103`. It does not inspect Docker or applications.

## Fixed Docker Engine status probe

`wrappers/docker_engine_status.py` adds a narrow guest-level check:

- First confirms VM 103 is running.
- Calls QEMU Guest Agent with the single fixed guest command `/usr/bin/systemctl is-active docker`.
- Parses the bounded JSON response from `qm guest exec`; requires completed execution, an untruncated result, an expected exit code, and an exact allowlisted service state.
- The guest command runs with the guest-agent's privileges (normally root), so this is deliberately restricted to a read-only systemd status query. No command, unit name, or argument can be supplied by a caller.
- Reports Docker Engine active/inactive only. It does **not** claim individual containers or applications are healthy.

Proxmox documents `qm guest exec` as a QEMU Guest Agent command, with synchronous execution and a configurable timeout. Actual QGA availability, command path, response shape, and permissions still need validation on the target host/VM.

## Shared execution safeguards

The probes use fixed argument arrays, no shell, a minimal environment, bounded stdout and runtime, and kill their child process group if the timeout or output limit is reached. Each wrapper has a closed target ID and rejects command-line arguments.

## Tests

Run from the repository root:

```sh
python3 -m unittest discover -s agent/tests -v
```

Tests mock Proxmox command sequences and exercise local child processes for timeout/output limits. They do not contact Proxmox and do not prove compatibility with a live host. The `pct`/`qm` paths, QGA behavior, and Docker Compose JSON output format still require validation on target versions.

## Not implemented

- No HTTP listener or mTLS configuration.
- No systemd unit or installer.
- No request/job endpoint, anti-replay store, or queue.
- No access from ProxUI.
- No remote execution permission.

Do not install or invoke these probes as a service until the agent protocol, host permissions, installation ownership, firewall policy, and live pre-production behavior have been reviewed.


## Fixed Docker application status probe

`wrappers/docker_apps_status.py` is a development-only, read-only probe for the known Compose stacks in VM 103.

It checks only these root-owned fixed Compose file paths and service names:

| Stack | Compose services |
|---|---|
| Nextcloud | `nextcloud-db`, `nextcloud` |
| Sync-in | `syncin-db`, `syncin` |
| Immich | `immich-server`, `immich-machine-learning`, `immich-redis`, `immich-db` |
| Home Assistant | `homeassistant` |
| Jellyfin | `jellyfin` |
| Collabora | `collabora` |
| OnlyOffice | `onlyoffice` |

For each known path it first checks whether the Compose file exists, then runs the fixed read-only command `docker compose -f <fixed-path> ps --all --format json` through QEMU Guest Agent. Missing Compose files are omitted, so disabled/uninstalled stacks are not reported as failed. Missing expected containers inside an existing stack are reported as `not_found`; stopped or unhealthy containers make the aggregate state degraded.

ARR is included with required services `prowlarr`, `sonarr`, `radarr` and optional services `qbittorrent`, `gluetun`; optional services are returned only when present in the Compose status output. No arbitrary project, path, service, guest command, or CLI argument is accepted.

The probe returns only the allowlisted service names and normalized states. It discards container IDs, names, images, ports, IP addresses, environment variables, and logs. It has bounded command output/runtime and rejects unknown services, duplicate rows, unknown states, incomplete QGA responses, and truncated output.

Tests use mocked QGA responses and fixtures. They do not prove the target Proxmox/QGA/Docker Compose versions produce the expected output. Validate on a disposable pre-production VM before considering installation. This probe is not connected to an agent or ProxUI.


## Fixed MONITOR status probe

`wrappers/monitor_status.py` checks CT 110 and queries only the fixed Compose file `/opt/monitor/docker-compose.yml`. Its closed service allowlist is `uptime-kuma`, `ntfy`, and `homepage`; only services actually returned by Compose are reported because these stacks are independently optional. It normalizes container and health states and discards all container metadata and logs. A running aggregate means all reported services are running; an empty Compose result is `not_found`. This is a process-level observation, not an application-level availability check.

## Fixed DNS status probe

`wrappers/dns_status.py` checks CT 109 and, only while it is running, reads the fixed systemd unit state for `AdGuardHome`. It returns only a normalized service state; it does not call the AdGuard API or expose DNS queries, client addresses, rewrite rules, upstreams, credentials, or statistics. An inactive or failed unit is reported as degraded. This does not verify DNS resolution or filtering behavior.

## Fixed mail status probe

`wrappers/mail_status.py` checks CT 108 and the single fixed Compose service `mailserver` in `/opt/mail/docker-compose.yml`. It returns only a normalized container/health state and does not expose mailboxes, queue contents, addresses, configuration, credentials, or logs. A running container does not establish SMTP/IMAP reachability, DNS correctness, or mail deliverability.


## Fixed CrowdSec status probe

`wrappers/crowdsec_status.py` checks the optional CrowdSec container in SWAG CT 101. CrowdSec is deployed as a Docker Compose override with the fixed container name `crowdsec`; the probe checks only whether that exact container exists and its Docker state. If SWAG is stopped, it does not enter the guest. If CrowdSec is not installed, it reports `not_found`.

It deliberately does not call `crowdsec_status` or `cscli`: the HIS diagnostic prints decisions and recent alerts (including potentially sensitive IP/security details) and masks command failures with `|| true`. The probe returns no bouncer names, decisions, alert data, IPs, metrics, configuration, or logs. A running CrowdSec container does not prove that the local API, acquisition pipeline, or SWAG bouncer is healthy.


## Fixed NODE stack status probe

`wrappers/node_status.py` checks CT 107 and the fixed Compose file `/opt/node/docker-compose.yml`. Its closed service set is `mongo` and `node`; both are required for an aggregate `running` state. Missing required services are reported as `not_found`, while stopped or unhealthy containers make the stack degraded. It returns only normalized component states, not container metadata, database details, application content, or logs.

This is a container/process-level check only. It does not call the Node application's HTTP health endpoint or verify MongoDB queries, and it does not prove that the deployed application code is functional. Tests are mocked and require live pre-production validation.


## Fixed XMRig status probe

`wrappers/xmrig_status.py` checks CT 105 and reads only the fixed systemd unit `xmrig` using `systemctl show -p ActiveState --value xmrig`. An active unit is reported as running; inactive, failed, activating, or deactivating states are degraded. No mining configuration, wallet/pool details, resource metrics, or logs are returned.

This reports only systemd's unit state. It does not validate mining pool connectivity, accepted shares, hash rate, or the behavior of the separate `xmrig-monitor` service. Tests are mocked and require live pre-production validation.


## Fixed AI stack status probe

`wrappers/ai_status.py` checks CT 111, the fixed systemd unit `ollama`, and the fixed Docker container `open-webui`. It returns only normalized process/container states. It deliberately does not enumerate models, report GPU name or memory, inspect active prompts, or expose Open WebUI data, users, configuration, or logs.

This is not a functional AI test: it does not call the Ollama API, load a model, verify inference, check GPU acceleration, or test Open WebUI HTTP health. A running Ollama unit and Open WebUI container only establish that those processes are started. Tests are mocked and require live pre-production validation.

## Fixed WireGuard status probe

`wrappers/wireguard_status.py` checks CT 106 and the fixed systemd unit `wg-quick@wg0`. It returns only the unit state and never calls `wg show`, `wg-homelab status`, peer listings, endpoint checks, or Tor tests. It therefore exposes no public keys, VPN addresses, peer names, endpoints, latest handshakes, exit routing, or Tor egress details.

This is a service-state check only. It does not prove that UDP is reachable, that a peer can establish a tunnel, that forwarding works, or that DNS/routes behave correctly. Tests are mocked and require live pre-production validation.


## Local allowlisted dispatcher

`dispatch.py` is a development-stage local dispatcher for the read-only probes. It accepts one bounded JSON request on standard input with exactly four fields: `schemaVersion`, UUID `requestId`, allowlisted `serviceId`, and `operation=status`. It rejects extra fields, duplicate JSON keys, unknown services/operations, malformed IDs, and oversized input.

The dispatcher maps each service ID to one fixed wrapper filename. It never accepts a path, executable, shell fragment, guest ID, or positional argument from the request. It starts the selected wrapper with the current Python interpreter, `shell=False`, a minimal environment, a timeout, and bounded output; then validates the wrapper's response before returning it with the request ID for correlation.

This is not a network service and does not implement authentication, mTLS, replay protection, durable jobs, rate limiting, or remote access. The dispatcher and wrapper directory must be installed as root-owned, non-writable files before any privileged use. It is not yet approved for production or service installation.


## Remote protocol foundation (not a network service)

`protocol.py` is the first isolated implementation of the v1 remote-request contract. It currently:

- accepts only bounded, strict JSON with protocol version 1 and exactly five fields;
- requires a UUID request ID and timezone-aware timestamp within a 60-second clock-skew window;
- accepts only the 13 existing read-only status probe IDs and operation `status`;
- rejects duplicate JSON keys, unknown fields, unknown services/operations, malformed timestamps and oversized bodies;
- hashes the exact request bytes and provides a SQLite replay ledger that classifies an identical request ID/body as duplicate and rejects reuse of the ID with a different body;
- translates the validated request into the existing local dispatcher's narrower four-field input.

The SQLite database and its parent directory must be owned by root and not writable by the ProxUI account. The caller must not dispatch a request classified as duplicate. The ledger is a primitive, not yet wired to an HTTP handler or durable job-result store.

**Still not implemented:** TLS/mTLS listener, certificate provisioning/rotation, HTTP endpoints, job queue/results, rate limiting, service unit, installer, firewall rules, ProxUI client, or live-host validation. No remote access is enabled by this change.


## mTLS API and durable status jobs (development implementation)

`server.py` adds a TLS server that requires a trusted client certificate and then checks its certificate Common Name against the exact comma-separated `HIS_ALLOWED_CLIENT_CN` allowlist. The certificate must also carry the URI SAN `urn:proxui:instance:<CN>` issued by `certificates/issue.sh`; a matching CN without that SAN is refused. Jobs left `running` for more than five minutes (for example after repeated storage errors) are requeued. TLS 1.2 is the minimum. The listener defaults to loopback (`127.0.0.1:9443`); remote binding must be an explicit deployment decision accompanied by firewall restrictions. It caps concurrent connections at 16, limits request reads to 10 seconds, and does not accept transfer-encoded request bodies.

Endpoints (all require mTLS and an allowlisted client certificate; JSON is required for submissions):

- `GET /health`: process health only.
- `GET /capabilities`: fixed protocol version, status operation, and service allowlist.
- `POST /jobs`: submit a bounded v1 status request; returns HTTP 202 and a job resource. An identical request retry returns the existing job, while reuse of its request ID with a different body is rejected.
- `GET /jobs/<job-uuid>`: retrieve a job's queued/running/succeeded/failed state and, on success, its normalized status result.

`job_store.py` uses SQLite transactions to atomically deduplicate and enqueue jobs, limits pending/running work to 128, retains completed records for seven days, and requeues interrupted read-only jobs after restart. A single worker invokes only the existing local `dispatch.py`. Failure responses deliberately omit exception text and command output.

Before startup, the runtime requires root execution, root-owned certificate/CA files, a private server key, and a root-owned non-group/world-writable database directory. Environment variables configure bind address, port, paths, and exact permitted client certificate CNs. No default client CN is trusted.

**Important boundary:** this is source code only. It is not installed, enabled, exposed through a firewall, or connected to ProxUI. Certificate issuance/rotation, systemd sandboxing, installer integration, rate limiting, operational monitoring, and live mTLS interoperability tests remain pending. The server must not be enabled until a separate deployment review and certificate provisioning procedure are completed.


The API rejects non-ASCII or duplicate `Content-Length` values, caps active connections at 16, and keeps the worker alive through transient SQLite failures. Interrupted in-flight status jobs are requeued on restart; status probes are read-only and may be safely repeated.


## systemd installation candidate (not enabled)

`agent/install.sh --install` installs the Python agent and fixed wrappers under `/opt/his/agent`, creates root-owned TLS/state directories, writes a root-only environment file if one does not already exist, installs `his-agent.service`, and runs `systemctl daemon-reload`. It deliberately does **not** enable or start the service, generate certificates, configure a client CN, or modify the firewall.

The service runs as root because the fixed Proxmox `pct`/`qm` commands require host privileges. The unit adds systemd filesystem/kernel/resource restrictions and allows only Unix/IPv4/IPv6 address families. These restrictions are a candidate profile, not yet validated against live Proxmox command behavior; `ProtectControlGroups`, `ProtectSystem`, and the QEMU guest-agent paths must be checked on a disposable Proxmox host before enabling it.

The default listener is loopback-only. Do not bind it to a LAN address until the client certificate CN is configured and the Proxmox firewall permits TCP/9443 only from the ProxUI CT. The server validates that TLS files and its state directory are root-owned and private at runtime. No production service has been installed or started by this change.

## Tuning and operations

All settings live in `/etc/his-agent/agent.env`.

| Variable | Default | Effect |
| --- | --- | --- |
| `HIS_AGENT_WORKERS` | `3` (1–8) | Parallel probe workers. Probes that target the same guest never overlap, so a second probe of the same Docker VM waits for the first. |
| `HIS_AGENT_RESULT_CACHE_SECONDS` | `10` (0–60) | A fresh result for a service is reused for this long. `observedAt` keeps the original probe time, so the age of the data stays visible. `0` disables the cache. |
| `HIS_AGENT_RATE_LIMIT_PER_MINUTE` | `120` (0–6000) | Per-client token bucket (burst = this value). Excess requests get `429 rate_limited` with `Retry-After`. `0` disables the limit. |
| `HIS_ALLOWED_CLIENT_CN_FILE` | unset | Root-owned file (not group/world writable) with one CN per line (`#` comments allowed), re-read on every request. When set it replaces `HIS_ALLOWED_CLIENT_CN`; removing a CN revokes that client immediately, and any problem with the file denies every client. |
| `HIS_AGENT_GUEST_IDS_FILE` | unset | Root-owned JSON file such as `{"swag": 201, "crowdsec": 201}` for installations that changed HIS guest IDs. Only known service names and integers 100–999999999 are accepted; any error makes probes fail rather than guess. |

Probes receive the resolved guest ID through `HIS_GUEST_ID`; run by hand without it, they use the HIS default IDs.
