#!/usr/bin/env python3
"""Push-only server metrics agent for AI Infrastructure Doctor.

The agent collects CPU, memory, disk, load and uptime with psutil and posts one
sample per configured interval. It never opens a listening port and never accepts
commands from the server.

Install the optional dependency and run:

    pip install "ai-infrastructure-doctor[agent]"
    export AID_API_URL="https://doctor.example.com"
    export AID_AGENT_TOKEN="aid_agent_..."
    python agent/aid_agent.py

Environment variables:
    AID_API_URL          Base URL of the API (required).
    AID_AGENT_TOKEN      One-time agent token shown when the agent was created (required).
    AID_INTERVAL_SECONDS Fallback report interval when the server does not provide one.
    AID_INSECURE         Set to "1" only for a locally trusted self-signed HTTPS server.
"""

from __future__ import annotations

import argparse
import json
import os
import platform as platform_module
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request

try:
    import psutil
except ImportError:  # pragma: no cover - exercised only when psutil is absent
    sys.stderr.write(
        "psutil is required. Install it with: pip install \"ai-infrastructure-doctor[agent]\"\n"
    )
    raise SystemExit(2)

AGENT_VERSION = "0.1.0"
DEFAULT_INTERVAL = 30


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def collect_sample() -> dict:
    load_1 = load_5 = load_15 = None
    try:
        raw_load = os.getloadavg()
        load_1, load_5, load_15 = (round(value, 3) for value in raw_load)
    except (AttributeError, OSError):
        pass

    boot_time = psutil.boot_time()
    uptime = max(0, int(time.time() - boot_time))
    try:
        process_count = len(psutil.pids())
    except (psutil.Error, OSError):
        process_count = None

    return {
        "hostname": socket.gethostname()[:120],
        "cpu_percent": round(psutil.cpu_percent(interval=1.0), 2),
        "memory_percent": round(psutil.virtual_memory().percent, 2),
        "disk_percent": round(psutil.disk_usage(os.path.abspath(os.sep)).percent, 2),
        "load_1": load_1,
        "load_5": load_5,
        "load_15": load_15,
        "uptime_seconds": uptime,
        "process_count": process_count,
        "agent_version": AGENT_VERSION,
        "platform": f"{platform_module.system()} {platform_module.release()}"[:80],
        "metadata": {
            "python": platform_module.python_version(),
            "machine": platform_module.machine()[:40],
        },
    }


def _build_request(api_url: str, token: str, payload: dict) -> urllib.request.Request:
    endpoint = api_url.rstrip("/") + "/api/v1/ingest/server"
    body = json.dumps(payload).encode("utf-8")
    return urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"AIDAgent/{AGENT_VERSION}",
        },
    )


def send_sample(
    api_url: str, token: str, payload: dict, *, insecure: bool = False
) -> dict:
    request = _build_request(api_url, token, payload)
    context = ssl._create_unverified_context() if insecure else None
    with urllib.request.urlopen(request, timeout=20, context=context) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Infrastructure Doctor agent")
    parser.add_argument(
        "--once", action="store_true", help="Send one sample and exit."
    )
    args = parser.parse_args()

    api_url = _env("AID_API_URL")
    token = _env("AID_AGENT_TOKEN")
    if not api_url or not token:
        sys.stderr.write("AID_API_URL and AID_AGENT_TOKEN are required.\n")
        return 2
    if not token.startswith("aid_agent_"):
        sys.stderr.write("AID_AGENT_TOKEN does not look like an agent token.\n")
        return 2

    try:
        interval = int(_env("AID_INTERVAL_SECONDS", str(DEFAULT_INTERVAL)))
    except ValueError:
        interval = DEFAULT_INTERVAL
    interval = max(5, interval)
    insecure = _env("AID_INSECURE") == "1"

    backoff = interval
    while True:
        try:
            result = send_sample(api_url, token, collect_sample(), insecure=insecure)
            server_interval = int(result.get("next_report_in_seconds", interval))
            interval = max(5, server_interval)
            backoff = interval
            sys.stdout.write(
                f"[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] "
                f"sample accepted={result.get('accepted')} "
                f"next={interval}s\n"
            )
            sys.stdout.flush()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("error", {}).get("message", "")
                retry_after = body.get("error", {}).get("details", {}).get(
                    "retry_after_seconds"
                )
            except (ValueError, AttributeError):
                retry_after = None
            if exc.code in {401, 403}:
                sys.stderr.write(
                    "Agent token was rejected or revoked. Create a new agent token.\n"
                )
                return 3
            if exc.code == 429 and isinstance(retry_after, int):
                backoff = max(1, retry_after)
            else:
                backoff = min(max(interval, 5), 300)
            sys.stderr.write(f"HTTP {exc.code}: {detail or exc.reason}\n")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            sys.stderr.write(f"Request failed: {exc}\n")
            backoff = min(max(interval, 5), 300)

        if args.once:
            return 0
        time.sleep(backoff)


if __name__ == "__main__":
    raise SystemExit(main())
