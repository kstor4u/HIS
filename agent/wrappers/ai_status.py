#!/usr/bin/env python3
"""Fixed, read-only AI systemd status probe for CT 111."""
from __future__ import annotations

import re
import json
import os
import selectors
import subprocess
import sys
import time
from datetime import datetime, timezone

CT_ID = os.environ.get("HIS_GUEST_ID", "111")
if not re.fullmatch(r"[1-9][0-9]{2,8}", CT_ID):
    raise SystemExit(2)
TIMEOUT_SECONDS = 6
MAX_OUTPUT_BYTES = 1024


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


def probe() -> dict:
    status = run_fixed(["/usr/sbin/pct", "status", CT_ID])
    if status == "status: stopped":
        state = "stopped"
        components = []
    elif status == "status: running":
        ollama = run_fixed([
            "/usr/sbin/pct", "exec", CT_ID, "--",
            "/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", "ollama",
        ])
        if ollama not in {"active", "inactive", "failed", "activating", "deactivating"}:
            raise ProbeError("ollama_state_unrecognized")
        ollama_state = "running" if ollama == "active" else "degraded"
        webui = run_fixed([
            "/usr/sbin/pct", "exec", CT_ID, "--",
            "/usr/bin/docker", "ps", "-a", "--filter", "name=^/open-webui$",
            "--format", "{{.State}}",
        ])
        if webui == "running":
            webui_state = "running"
        elif webui == "":
            webui_state = "not_found"
        elif webui in {"created", "restarting", "paused", "exited", "dead"}:
            webui_state = "degraded"
        else:
            raise ProbeError("webui_state_unrecognized")
        components = [
            {"name": "ollama", "state": ollama_state},
            {"name": "open-webui", "state": webui_state},
        ]
        state = "running" if all(item["state"] == "running" for item in components) else "degraded"
    else:
        raise ProbeError("guest_status_unrecognized")

    return {
        "schemaVersion": 1,
        "serviceId": "ai",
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
