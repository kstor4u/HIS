# HIS host-agent groundwork

**Status: development only. No agent service, listener, or remote execution is implemented.**

## Fixed ProxUI status probe

`wrappers/proxui_status.py` is an isolated, read-only status candidate.

- Targets CT 114 only; guest ID is a code constant, never an argument or environment override.
- Uses fixed absolute command paths and argument arrays; never invokes a shell.
- Does not source `install.sh`, `MANIFEST`, `main.sh`, or any HIS module.
- Does not accept command-line arguments.
- Does not return raw command output, IP addresses, domains, environment variables, or logs.
- Enforces its timeout and 16 KiB stdout cap while streaming output.
- Requires all three expected Compose services (`backend`, `frontend`, `mongodb`) before reporting a healthy aggregate state.

The probe deliberately does not call HIS `proxui_status`, which uses a nested `bash -lc`. A smaller standalone command path avoids loading the interactive HIS runtime.

## Fixed Docker VM status probe

`wrappers/docker_vm_status.py` reports only the Proxmox power state of VM 103.

- Uses only `/usr/sbin/qm status 103`; no guest command, Docker socket, shell, or user input.
- Returns only `running` or `stopped`; unknown output fails closed.
- This is an infrastructure status, **not** a health check of Docker or the applications inside the VM.
- Uses a five-second timeout and a 1 KiB streaming stdout cap.

This narrow scope is intentional. A future application-health probe needs a separately reviewed, fixed QEMU guest-agent command and an explicit allowlist of container services.

## Tests

Run from the repository root:

```sh
python3 -m unittest discover -s agent/tests -v
```

Tests exercise mocked Proxmox command sequences and local child processes for timeout/output limits. They do not contact Proxmox and do not prove compatibility with a live host. The `pct`/ `qm` paths and Docker Compose JSON output format still require validation on target versions.

## Not implemented

- No HTTP listener or mTLS configuration.
- No systemd unit or installer.
- No request/job endpoint, anti-replay store, or queue.
- No access from ProxUI.
- No CrowdSec or other service wrapper.
- No remote execution permission.

Do not install or invoke these probes as a service until the agent protocol, host permissions, installation ownership, firewall policy, and live pre-production behavior have been reviewed.
