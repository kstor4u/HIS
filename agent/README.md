# HIS host-agent groundwork

**Status: development only. No agent service, listener, or remote execution is implemented.**

## Fixed ProxUI status probe

`wrappers/proxui_status.py` is the first isolated, read-only probe candidate.

- Targets CT 114 only; guest ID is a code constant, never an argument or environment override.
- Uses fixed absolute command paths and argument arrays; never invokes a shell.
- Does not source `install.sh`, `MANIFEST`, `main.sh`, or any HIS module.
- Does not accept command-line arguments.
- Does not return raw command output, IP addresses, domains, environment variables, or logs.
- Has a per-command timeout, output-size check, closed component-name allowlist, and explicit failure exit.
- Returns a small JSON status document on stdout; diagnostics are fixed error codes on stderr.

This deliberately does not call HIS `proxui_status`: that function runs a nested `bash -lc` and loads its behavior through the normal HIS runtime. For this read-only operation, a smaller standalone probe avoids sourcing the interactive dispatcher or inheriting HIS configuration. The probe must be reviewed on the actual Proxmox host before any use.

## Tests

Run from the repository root:

```sh
python3 -m unittest discover -s agent/tests -v
```

Tests mock all host commands; they do not contact Proxmox and do not prove compatibility with a live host.

## Not implemented

- No HTTP listener or mTLS configuration.
- No systemd unit or installer.
- No request/job endpoint, anti-replay store, or queue.
- No access from ProxUI.
- No CrowdSec or other service wrapper.
- No remote execution permission.

Do not install or invoke this probe as a service until the agent protocol, host permissions, installation ownership, firewall policy, and live pre-production behavior have been reviewed.
