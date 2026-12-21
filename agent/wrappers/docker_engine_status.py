#!/usr/bin/env python3
"""Fixed, read-only Docker Engine status probe for VM 103 via QEMU Guest Agent.

The only guest command is systemctl is-active docker. It runs as root in the
guest through QGA, but is read-only and has no user-controlled arguments.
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

VM_ID = os.environ.get("HIS_GUEST_ID", "103")
if not re.fullmatch(r"[1-9][0-9]{2,8}", VM_ID):
    raise SystemExit(2)
TIMEOUT_SECONDS = 8
MAX_OUTPUT_BYTES = 4096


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
            chunk = os.read(process.stdout.fileno(), min(1024, MAX_OUTPUT_BYTES + 1 - len(output)))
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


def parse_guest_exec(raw: str) -> str:
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProbeError("guest_exec_response_invalid") from exc
    if not isinstance(result, dict):
        raise ProbeError("guest_exec_response_invalid")
    if result.get("exited") not in (1, True):
        raise ProbeError("guest_exec_not_completed")
    if result.get("out-truncated") not in (0, False):
        raise ProbeError("guest_exec_output_truncated")
    if result.get("exitcode") not in (0, 3):
        raise ProbeError("guest_command_failed")
    output = result.get("out-data")
    if not isinstance(output, str) or len(output.encode("utf-8")) > 256:
        raise ProbeError("guest_exec_output_invalid")
    state = output.strip()
    if state not in {"active", "inactive", "failed"}:
        raise ProbeError("docker_service_state_unrecognized")
    return state


def probe() -> dict:
    vm_status = run_fixed(["/usr/sbin/qm", "status", VM_ID])
    if vm_status == "status: stopped":
        state = "not_running"
    elif vm_status == "status: running":
        raw = run_fixed([
            "/usr/sbin/qm", "guest", "exec", VM_ID,
            "--timeout", "5", "--",
            "/usr/bin/systemctl", "is-active", "docker",
        ])
        docker_state = parse_guest_exec(raw)
        state = "running" if docker_state == "active" else "stopped"
    else:
        raise ProbeError("vm_status_unrecognized")

    return {
        "schemaVersion": 1,
        "serviceId": "docker",
        "operation": "engine-status",
        "guestId": int(VM_ID),
        "state": state,
        "components": [],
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
