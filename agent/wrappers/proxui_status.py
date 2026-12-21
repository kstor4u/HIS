#!/usr/bin/env python3
"""Fixed, read-only ProxUI status probe for the future HIS host agent.

No arguments, environment-derived guest IDs, shell execution, or user input.
Install root-owned on the Proxmox host; do not expose this script directly.
"""
from __future__ import annotations

import re
import json
import os
import selectors
import subprocess
import sys
import time
from datetime import datetime, timezone

GUEST_ID = os.environ.get("HIS_GUEST_ID", "114")
if not re.fullmatch(r"[1-9][0-9]{2,8}", GUEST_ID):
    raise SystemExit(2)
TIMEOUT_SECONDS = 8
MAX_OUTPUT_BYTES = 16_384
ALLOWED_COMPONENTS = {"backend", "frontend", "mongodb"}


class ProbeError(Exception):
    pass


def run_fixed(argv: list[str]) -> str:
    """Run a fixed command while bounding both runtime and captured stdout."""
    process = None
    selector = selectors.DefaultSelector()
    output = bytearray()
    deadline = time.monotonic() + TIMEOUT_SECONDS

    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
            close_fds=True,
            start_new_session=True,
        )
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeError("probe_timeout")
            events = selector.select(remaining)
            if not events:
                raise ProbeError("probe_timeout")

            chunk = os.read(process.stdout.fileno(), min(4096, MAX_OUTPUT_BYTES + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_OUTPUT_BYTES:
                raise ProbeError("probe_output_too_large")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProbeError("probe_timeout")
        try:
            return_code = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise ProbeError("probe_timeout") from exc
        if return_code != 0:
            raise ProbeError("probe_command_failed")
        return output.decode("utf-8", errors="replace").strip()
    except ProbeError:
        raise
    except OSError as exc:
        raise ProbeError("probe_command_failed") from exc
    finally:
        selector.close()
        if process is not None:
            if process.poll() is None:
                try:
                    import signal
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            if process.stdout is not None:
                process.stdout.close()


def normalize_state(value: str) -> str:
    state = value.strip().lower()
    if state in {"running", "up"} or state.startswith("up "):
        return "running"
    if state in {"exited", "stopped", "dead", "created"}:
        return "stopped"
    return "unknown"


def parse_compose_status(raw: str) -> list[dict[str, str]]:
    if not raw:
        raise ProbeError("compose_status_empty")

    try:
        parsed = json.loads(raw)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        try:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise ProbeError("compose_status_invalid") from exc

    components: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ProbeError("compose_status_invalid")
        name = row.get("Service") or row.get("service")
        state = row.get("State") or row.get("state") or row.get("Status") or row.get("status")
        if name in ALLOWED_COMPONENTS and isinstance(state, str):
            components[name] = normalize_state(state)

    if set(components) != ALLOWED_COMPONENTS:
        raise ProbeError("compose_components_incomplete")

    return [
        {"name": name, "state": components[name]}
        for name in sorted(components)
    ]


def probe() -> dict:
    status = run_fixed(["/usr/sbin/pct", "status", GUEST_ID])
    if status != "status: running":
        if status == "status: stopped":
            return {
                "schemaVersion": 1,
                "serviceId": "proxui",
                "operation": "status",
                "guestId": int(GUEST_ID),
                "state": "stopped",
                "components": [],
                "observedAt": datetime.now(timezone.utc).isoformat(),
            }
        raise ProbeError("guest_status_unrecognized")

    compose = run_fixed([
        "/usr/sbin/pct", "exec", GUEST_ID, "--",
        "/usr/bin/docker", "compose", "-f",
        "/opt/proxui/source/deployment/docker-compose.yml",
        "ps", "--format", "json",
    ])
    components = parse_compose_status(compose)
    states = {component["state"] for component in components}
    overall = "running" if states == {"running"} else "degraded"
    return {
        "schemaVersion": 1,
        "serviceId": "proxui",
        "operation": "status",
        "guestId": int(GUEST_ID),
        "state": overall,
        "components": components,
        "observedAt": datetime.now(timezone.utc).isoformat(),
    }


def main() -> int:
    if len(sys.argv) != 1:
        print("arguments_not_supported", file=sys.stderr)
        return 2
    try:
        result = probe()
    except ProbeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
