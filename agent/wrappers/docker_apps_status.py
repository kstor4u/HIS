#!/usr/bin/env python3
"""Read-only, fixed-allowlist Docker Compose stack probe for VM 103 via QGA."""
from __future__ import annotations

import re
import json
import os
import selectors
import subprocess
import sys
import time
from datetime import datetime, timezone

VM_ID = os.environ.get("HIS_GUEST_ID", "103")
if not re.fullmatch(r"[1-9][0-9]{2,8}", VM_ID):
    raise SystemExit(2)
TIMEOUT_SECONDS = 8
MAX_COMMAND_OUTPUT = 16384
MAX_TOTAL_OUTPUT = 65536

# Paths and service names are code-owned. A request cannot select a project,
# Compose file, service, guest command, or argument.
STACKS = {
    "nextcloud": (
        "/opt/apps/nextcloud/docker-compose.yml",
        ("nextcloud-db", "nextcloud"),
    ),
    "syncin": (
        "/opt/apps/syncin/docker-compose.yml",
        ("syncin-db", "syncin"),
    ),
    "immich": (
        "/opt/apps/immich/docker-compose.yml",
        ("immich-server", "immich-machine-learning", "immich-redis", "immich-db"),
    ),
    "homeassistant": (
        "/opt/apps/homeassistant/docker-compose.yml",
        ("homeassistant",),
    ),
    "jellyfin": (
        "/opt/apps/jellyfin/docker-compose.yml",
        ("jellyfin",),
    ),
    "collabora": (
        "/opt/apps/collabora/docker-compose.yml",
        ("collabora",),
    ),
    "onlyoffice": (
        "/opt/apps/onlyoffice/docker-compose.yml",
        ("onlyoffice",),
    ),
    "arr": (
        "/opt/apps/arr/docker-compose.yml",
        ("prowlarr", "sonarr", "radarr"),
    ),
}
OPTIONAL_SERVICES = {
    "arr": ("qbittorrent", "gluetun"),
}


class ProbeError(Exception):
    pass


def run_fixed(argv: list[str], timeout: float = TIMEOUT_SECONDS) -> str:
    process = None
    selector = selectors.DefaultSelector()
    output = bytearray()
    deadline = time.monotonic() + timeout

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
            chunk = os.read(process.stdout.fileno(), min(4096, MAX_COMMAND_OUTPUT + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_COMMAND_OUTPUT:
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


def parse_guest_exec(raw: str, allowed_exitcodes: tuple[int, ...] = (0,)) -> tuple[int, str]:
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProbeError("guest_exec_response_invalid") from exc
    if not isinstance(result, dict) or result.get("exited") not in (1, True):
        raise ProbeError("guest_exec_not_completed")
    if result.get("out-truncated") not in (0, False):
        raise ProbeError("guest_exec_output_truncated")
    exitcode = result.get("exitcode")
    if type(exitcode) is not int or exitcode not in allowed_exitcodes:
        raise ProbeError("guest_command_failed")
    output = result.get("out-data", "")
    if not isinstance(output, str) or len(output.encode("utf-8")) > MAX_COMMAND_OUTPUT:
        raise ProbeError("guest_exec_output_invalid")
    return exitcode, output


def parse_compose_ps(
    raw: str,
    expected_services: tuple[str, ...],
    optional_services: tuple[str, ...] = (),
) -> dict[str, dict[str, str]]:
    if len(raw.encode("utf-8")) > MAX_COMMAND_OUTPUT:
        raise ProbeError("compose_output_too_large")
    text = raw.strip()
    if not text:
        rows = []
    else:
        try:
            parsed = json.loads(text)
            rows = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            rows = []
            try:
                for line in text.splitlines():
                    if line.strip():
                        rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ProbeError("compose_output_invalid") from exc

    if not isinstance(rows, list):
        raise ProbeError("compose_output_invalid")

    expected = set(expected_services)
    allowed = expected | set(optional_services)
    components: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ProbeError("compose_row_invalid")
        service = row.get("Service", row.get("service"))
        state_raw = row.get("State", row.get("state"))
        health_raw = row.get("Health", row.get("health", ""))
        if service not in allowed or service in components:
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
        if health_key in {"unhealthy", "starting"} and state == "running":
            state = "degraded"

        components[service] = {"name": service, "state": state}

    for service in expected_services:
        components.setdefault(service, {"name": service, "state": "not_found"})
    return components


def guest_exec(*guest_argv: str, timeout: int = 5, allowed_exitcodes: tuple[int, ...] = (0,)) -> tuple[int, str]:
    command = [
        "/usr/sbin/qm", "guest", "exec", VM_ID,
        "--timeout", str(timeout), "--", *guest_argv,
    ]
    raw = run_fixed(command)
    return parse_guest_exec(raw, allowed_exitcodes)


def probe() -> dict:
    vm_status = run_fixed(["/usr/sbin/qm", "status", VM_ID])
    if vm_status == "status: stopped":
        return {
            "schemaVersion": 1,
            "serviceId": "docker",
            "operation": "applications-status",
            "guestId": int(VM_ID),
            "state": "not_running",
            "components": [],
            "observedAt": datetime.now(timezone.utc).isoformat(),
        }
    if vm_status != "status: running":
        raise ProbeError("vm_status_unrecognized")

    all_components = []
    total_bytes = 0
    present_stacks = 0

    for stack_name, (compose_path, services) in STACKS.items():
        exists_code, _ = guest_exec("/usr/bin/test", "-f", compose_path, allowed_exitcodes=(0, 1))
        if exists_code == 1:
            continue
        present_stacks += 1
        _, compose_output = guest_exec(
            "/usr/bin/docker", "compose", "-f", compose_path, "ps", "--all", "--format", "json",
        )
        total_bytes += len(compose_output.encode("utf-8"))
        if total_bytes > MAX_TOTAL_OUTPUT:
            raise ProbeError("probe_total_output_too_large")
        parsed = parse_compose_ps(compose_output, services, OPTIONAL_SERVICES.get(stack_name, ()))
        all_components.extend(parsed[name] for name in services)
        all_components.extend(parsed[name] for name in OPTIONAL_SERVICES.get(stack_name, ()) if name in parsed)

    if not present_stacks:
        state = "not_found"
    elif all(item["state"] == "running" for item in all_components):
        state = "running"
    else:
        state = "degraded"

    return {
        "schemaVersion": 1,
        "serviceId": "docker",
        "operation": "applications-status",
        "guestId": int(VM_ID),
        "state": state,
        "components": all_components,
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
