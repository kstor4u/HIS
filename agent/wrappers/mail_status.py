#!/usr/bin/env python3
"""Fixed, read-only mail stack status probe for CT 108."""
from __future__ import annotations

import re
import json
import os
import selectors
import subprocess
import sys
import time
from datetime import datetime, timezone

CT_ID = os.environ.get("HIS_GUEST_ID", "108")
if not re.fullmatch(r"[1-9][0-9]{2,8}", CT_ID):
    raise SystemExit(2)
TIMEOUT_SECONDS = 8
MAX_OUTPUT_BYTES = 2048
COMPOSE_FILE = "/opt/mail/docker-compose.yml"


class ProbeError(Exception):
    pass


def run_fixed(argv: list[str]) -> str:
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
            if remaining <= 0 or not selector.select(remaining):
                raise ProbeError("probe_timeout")
            chunk = os.read(process.stdout.fileno(), min(512, MAX_OUTPUT_BYTES + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_OUTPUT_BYTES:
                raise ProbeError("probe_output_too_large")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProbeError("probe_timeout")
        try:
            code = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise ProbeError("probe_timeout") from exc
        if code != 0:
            raise ProbeError("probe_command_failed")
        return output.decode("utf-8", errors="strict").strip()
    except ProbeError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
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


def parse_status(raw: str) -> str:
    if len(raw.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise ProbeError("compose_output_too_large")
    try:
        parsed = json.loads(raw)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        try:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise ProbeError("compose_output_invalid") from exc
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ProbeError("compose_service_missing")
    row = rows[0]
    if row.get("Service", row.get("service")) != "mailserver":
        raise ProbeError("compose_service_unrecognized")
    state_raw = row.get("State", row.get("state"))
    health_raw = row.get("Health", row.get("health", ""))
    if not isinstance(state_raw, str) or not isinstance(health_raw, str):
        raise ProbeError("compose_state_invalid")
    state_key, health_key = state_raw.strip().lower(), health_raw.strip().lower()
    if health_key not in {"", "healthy", "unhealthy", "starting"}:
        raise ProbeError("compose_health_unrecognized")
    if state_key == "running":
        return "degraded" if health_key in {"unhealthy", "starting"} else "running"
    if state_key in {"exited", "created"}:
        return "stopped"
    if state_key in {"restarting", "paused", "dead"}:
        return "degraded"
    raise ProbeError("compose_state_unrecognized")


def probe() -> dict:
    status = run_fixed(["/usr/sbin/pct", "status", CT_ID])
    if status == "status: stopped":
        state = "stopped"
        components = []
    elif status == "status: running":
        raw = run_fixed([
            "/usr/sbin/pct", "exec", CT_ID, "--",
            "/usr/bin/docker", "compose", "-f", COMPOSE_FILE, "ps", "--all", "--format", "json",
        ])
        state = parse_status(raw)
        components = [{"name": "mailserver", "state": state}]
    else:
        raise ProbeError("guest_status_unrecognized")
    return {
        "schemaVersion": 1,
        "serviceId": "mail",
        "operation": "status",
        "guestId": int(CT_ID),
        "state": state,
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
