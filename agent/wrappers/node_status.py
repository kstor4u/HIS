#!/usr/bin/env python3
"""Fixed, read-only status probe for the NODE stack in CT 107."""
from __future__ import annotations

import re
import json
import os
import selectors
import subprocess
import sys
import time
from datetime import datetime, timezone

CT_ID = os.environ.get("HIS_GUEST_ID", "107")
if not re.fullmatch(r"[1-9][0-9]{2,8}", CT_ID):
    raise SystemExit(2)
TIMEOUT_SECONDS = 8
MAX_OUTPUT_BYTES = 8192
ALLOWED_SERVICES = {"mongo", "node"}
COMPOSE_FILE = "/opt/node/docker-compose.yml"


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
            chunk = os.read(process.stdout.fileno(), min(2048, MAX_OUTPUT_BYTES + 1 - len(output)))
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


def parse_compose_status(raw: str) -> list[dict[str, str]]:
    if len(raw.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise ProbeError("compose_output_too_large")
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        try:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise ProbeError("compose_output_invalid") from exc

    components = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ProbeError("compose_row_invalid")
        service = row.get("Service", row.get("service"))
        state_raw = row.get("State", row.get("state"))
        health_raw = row.get("Health", row.get("health", ""))
        if service not in ALLOWED_SERVICES or service in components:
            raise ProbeError("compose_service_unrecognized")
        if not isinstance(state_raw, str) or not isinstance(health_raw, str):
            raise ProbeError("compose_state_invalid")
        state_key = state_raw.strip().lower()
        health_key = health_raw.strip().lower()
        if state_key == "running":
            state = "running"
        elif state_key in {"exited", "created"}:
            state = "stopped"
        elif state_key in {"restarting", "paused", "dead"}:
            state = "degraded"
        else:
            raise ProbeError("compose_state_unrecognized")
        if health_key not in {"", "healthy", "unhealthy", "starting"}:
            raise ProbeError("compose_health_unrecognized")
        if state == "running" and health_key in {"unhealthy", "starting"}:
            state = "degraded"
        components[service] = state

    return [{"name": name, "state": components[name]} for name in sorted(components)]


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
        components = parse_compose_status(raw)
        if not components:
            state = "not_found"
        else:
            present = {item["name"] for item in components}
            for required in sorted(ALLOWED_SERVICES - present):
                components.append({"name": required, "state": "not_found"})
            components.sort(key=lambda item: item["name"])
            state = "running" if all(item["state"] == "running" for item in components) else "degraded"
    else:
        raise ProbeError("guest_status_unrecognized")

    return {
        "schemaVersion": 1,
        "serviceId": "node",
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
