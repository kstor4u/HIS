#!/usr/bin/env python3
"""Local allowlisted dispatcher for read-only HIS probes; no remote listener."""
from __future__ import annotations

import json
import os
import copy
import selectors
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MAX_REQUEST_BYTES = 4096
MAX_RESPONSE_BYTES = 16384
PROCESS_TIMEOUT_SECONDS = 12
SERVICE_TIMEOUT_SECONDS = {"docker-apps": 70}

WRAPPERS = {
    "proxui": "proxui_status.py",
    "docker": "docker_vm_status.py",
    "docker-engine": "docker_engine_status.py",
    "docker-apps": "docker_apps_status.py",
    "swag": "swag_status.py",
    "monitor": "monitor_status.py",
    "dns": "dns_status.py",
    "mail": "mail_status.py",
    "crowdsec": "crowdsec_status.py",
    "node": "node_status.py",
    "xmrig": "xmrig_status.py",
    "ai": "ai_status.py",
    "wireguard": "wireguard_status.py",
}
EXPECTED_GUEST_IDS = {
    "proxui": 114, "docker": 103, "docker-engine": 103, "docker-apps": 103,
    "swag": 101, "monitor": 110, "dns": 109, "mail": 108,
    "crowdsec": 101, "node": 107, "xmrig": 105, "ai": 111, "wireguard": 106,
}
GUEST_IDS_FILE_ENV = "HIS_AGENT_GUEST_IDS_FILE"
GUEST_IDS_REQUIRED_UID = 0
ALLOWED_STATES = {"running", "stopped", "degraded", "not_found", "unknown", "failed"}


class DispatchError(Exception):
    pass


def _guest_ids() -> dict[str, int]:
    """Guest IDs per service: the defaults, overridden by an optional root-owned
    JSON file ({"swag": 101, ...}) so installations that changed HIS IDs still
    work. Any problem with the file fails closed."""
    ids = dict(EXPECTED_GUEST_IDS)
    path = os.environ.get(GUEST_IDS_FILE_ENV, "").strip()
    if not path:
        return ids
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != GUEST_IDS_REQUIRED_UID \
                or info.st_mode & 0o022 or info.st_size > 4096:
            raise DispatchError("guest_ids_invalid")
        with open(path, "r", encoding="utf-8") as handle:
            overrides = json.loads(handle.read(4097), object_pairs_hook=_unique_object)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, DispatchError) as exc:
        raise DispatchError("guest_ids_invalid") from exc
    if not isinstance(overrides, dict) or not set(overrides) <= set(WRAPPERS):
        raise DispatchError("guest_ids_invalid")
    for service_id, guest_id in overrides.items():
        if type(guest_id) is not int or not 100 <= guest_id <= 999999999:
            raise DispatchError("guest_ids_invalid")
        ids[service_id] = guest_id
    return ids


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DispatchError("duplicate_json_key")
        result[key] = value
    return result


def parse_request(raw: bytes) -> dict[str, str | int]:
    if not raw or len(raw) > MAX_REQUEST_BYTES:
        raise DispatchError("request_size_invalid")
    try:
        request = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchError("request_json_invalid") from exc
    if not isinstance(request, dict) or set(request) != {"schemaVersion", "requestId", "serviceId", "operation"}:
        raise DispatchError("request_shape_invalid")
    if type(request["schemaVersion"]) is not int or request["schemaVersion"] != 1:
        raise DispatchError("schema_version_unsupported")
    if not isinstance(request["requestId"], str):
        raise DispatchError("request_id_invalid")
    try:
        uuid.UUID(request["requestId"])
    except (ValueError, AttributeError) as exc:
        raise DispatchError("request_id_invalid") from exc
    if not isinstance(request["serviceId"], str) or request["serviceId"] not in WRAPPERS:
        raise DispatchError("service_not_allowed")
    if request["operation"] != "status":
        raise DispatchError("operation_not_allowed")
    return request


def _run_wrapper(service_id: str) -> dict[str, Any]:
    wrapper_path = Path(__file__).resolve().parent / "wrappers" / WRAPPERS[service_id]
    if not wrapper_path.is_file():
        raise DispatchError("wrapper_unavailable")
    process = None
    selector = selectors.DefaultSelector()
    output = bytearray()
    deadline = time.monotonic() + SERVICE_TIMEOUT_SECONDS.get(service_id, PROCESS_TIMEOUT_SECONDS)
    try:
        process = subprocess.Popen(
            [sys.executable, str(wrapper_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
            env={
                "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "PYTHONUNBUFFERED": "1",
                "HIS_GUEST_ID": str(_guest_ids()[service_id]),
            },
            close_fds=True,
            start_new_session=True,
        )
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise DispatchError("wrapper_timeout")
            chunk = os.read(process.stdout.fileno(), min(2048, MAX_RESPONSE_BYTES + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_RESPONSE_BYTES:
                raise DispatchError("wrapper_output_too_large")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DispatchError("wrapper_timeout")
        try:
            code = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise DispatchError("wrapper_timeout") from exc
        if code != 0:
            raise DispatchError("wrapper_failed")
        try:
            result = json.loads(output.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DispatchError("wrapper_response_invalid") from exc
        _validate_result(result, service_id)
        return result
    except DispatchError:
        raise
    except OSError as exc:
        raise DispatchError("wrapper_failed") from exc
    finally:
        selector.close()
        if process is not None:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            if process.stdout is not None:
                process.stdout.close()


def _validate_result(result: Any, service_id: str) -> None:
    required = {"schemaVersion", "serviceId", "operation", "guestId", "state", "components", "observedAt"}
    if not isinstance(result, dict) or set(result) != required:
        raise DispatchError("wrapper_response_shape_invalid")
    if type(result["schemaVersion"]) is not int or result["schemaVersion"] != 1:
        raise DispatchError("wrapper_response_identity_invalid")
    if result["serviceId"] != service_id or result["operation"] != "status":
        raise DispatchError("wrapper_response_identity_invalid")
    if type(result["guestId"]) is not int or result["guestId"] != _guest_ids()[service_id]:
        raise DispatchError("wrapper_guest_id_invalid")
    if not isinstance(result["state"], str) or result["state"] not in ALLOWED_STATES:
        raise DispatchError("wrapper_state_invalid")
    if not isinstance(result["components"], list) or len(result["components"]) > 16:
        raise DispatchError("wrapper_components_invalid")
    for component in result["components"]:
        if not isinstance(component, dict) or set(component) != {"name", "state"}:
            raise DispatchError("wrapper_component_invalid")
        if not isinstance(component["name"], str) or not component["name"] or len(component["name"]) > 64:
            raise DispatchError("wrapper_component_invalid")
        if not isinstance(component["state"], str) or component["state"] not in ALLOWED_STATES:
            raise DispatchError("wrapper_component_invalid")
    if not isinstance(result["observedAt"], str) or len(result["observedAt"]) > 64:
        raise DispatchError("wrapper_timestamp_invalid")


# Probes on the same guest never run concurrently, and a fresh result for a
# service is reused for a few seconds so that several administrators (or a
# refreshing page) do not multiply `qm guest exec` calls. The result keeps its
# original `observedAt`, so the age of the data stays visible.
_GUEST_LOCKS: dict[int, threading.Lock] = {}
_GUEST_LOCKS_GUARD = threading.Lock()


def _guest_lock(guest_id: int) -> threading.Lock:
    with _GUEST_LOCKS_GUARD:
        return _GUEST_LOCKS.setdefault(guest_id, threading.Lock())

_RESULT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()
DEFAULT_RESULT_CACHE_SECONDS = 10.0
MAX_RESULT_CACHE_SECONDS = 60.0


def _cache_ttl() -> float:
    try:
        ttl = float(os.environ.get("HIS_AGENT_RESULT_CACHE_SECONDS", DEFAULT_RESULT_CACHE_SECONDS))
    except ValueError:
        return DEFAULT_RESULT_CACHE_SECONDS
    return min(max(ttl, 0.0), MAX_RESULT_CACHE_SECONDS)


def clear_result_cache() -> None:
    with _CACHE_LOCK:
        _RESULT_CACHE.clear()


def _cached_result(service_id: str, ttl: float) -> dict[str, Any] | None:
    if ttl <= 0:
        return None
    with _CACHE_LOCK:
        entry = _RESULT_CACHE.get(service_id)
    if entry is None or time.monotonic() - entry[0] > ttl:
        return None
    return copy.deepcopy(entry[1])


def dispatch(raw: bytes) -> dict[str, Any]:
    request = parse_request(raw)
    service_id = str(request["serviceId"])
    ttl = _cache_ttl()
    with _guest_lock(_guest_ids()[service_id]):
        result = _cached_result(service_id, ttl)
        if result is None:
            result = _run_wrapper(service_id)
            if ttl > 0:
                with _CACHE_LOCK:
                    _RESULT_CACHE[service_id] = (time.monotonic(), copy.deepcopy(result))
    return {"schemaVersion": 1, "requestId": request["requestId"], "result": result}


def main() -> int:
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    try:
        response = dispatch(raw)
    except DispatchError as exc:
        print(json.dumps({"schemaVersion": 1, "error": str(exc)}, separators=(",", ":"), sort_keys=True))
        return 1
    print(json.dumps(response, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
