"""Offline check: client timeouts never undercut the server's main-thread timeouts.

Parses cpp/src/BridgeServer.cpp for every route's run_on_main_thread(..., seconds(N)) and
compares it with orca_bridge.client.SERVER_MAIN_THREAD_TIMEOUT_S. Run: python python/tests/test_client_timeouts.py
"""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from orca_bridge.client import (  # noqa: E402
    CLIENT_TIMEOUT_MARGIN_S,
    SERVER_DEFAULT_TIMEOUT_S,
    SERVER_MAIN_THREAD_TIMEOUT_S,
    min_client_timeout,
)


def server_timeouts() -> dict[str, float]:
    src = (ROOT / "cpp" / "src" / "BridgeServer.cpp").read_text(encoding="utf-8")
    routes = [(m.start(), m.group(1).upper(), m.group(2)) for m in re.finditer(r'srv\.(Get|Post)\("([^"]+)"', src)]
    out: dict[str, float] = {}
    for i, (pos, meth, path) in enumerate(routes):
        end = routes[i + 1][0] if i + 1 < len(routes) else len(src)
        body = src[pos:end]
        secs = [int(x) for x in re.findall(r"std::chrono::seconds\((\d+)\)", body)]
        has_call = "run_on_main_thread(" in body
        out[f"{meth} {path}"] = float(max(secs)) if secs else (SERVER_DEFAULT_TIMEOUT_S if has_call else 0.0)
    return out


def main() -> int:
    errors = []
    for route, server_s in server_timeouts().items():
        if route == "POST /slice/wait":
            continue  # bounded by the request's own timeout_ms (slice_and_wait adds 15 s)
        client_floor = min_client_timeout(*route.split(" ", 1))
        need = server_s + CLIENT_TIMEOUT_MARGIN_S if server_s > 0 else 0.0
        if client_floor < need:
            errors.append(f"{route}: server {server_s:g}s but client floor {client_floor:g}s "
                          f"(update SERVER_MAIN_THREAD_TIMEOUT_S)")
    stale = [r for r in SERVER_MAIN_THREAD_TIMEOUT_S if r not in server_timeouts()]
    errors += [f"{r}: listed in client table but no such route" for r in stale]
    if errors:
        print("[FAIL]\n  " + "\n  ".join(errors))
        return 1
    print(f"[PASS] client timeouts cover all {len(server_timeouts())} routes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
