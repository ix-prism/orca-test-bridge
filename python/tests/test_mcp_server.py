"""Offline tests for the MCP server (no Orca needed).

- ROUTES stays in sync with cpp/src/BridgeServer.cpp
- stdio JSON-RPC protocol: initialize / tools/list / tools/call / errors (real subprocess)
- tool behaviour against a mock bridge: attach, load, config, slice, export overwrite guard,
  ORCA_BRIDGE_MCP_ROOTS confinement, orca_rpc route allowlist, blocking-modal hint

Run: python python/tests/test_mcp_server.py   (or pytest)
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from orca_bridge import mcp_server as m  # noqa: E402

TOKEN = "t0k"


# ----------------------------------------------------------------------------- mock bridge

class _Mock(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _route(self, method: str) -> None:
        if self.headers.get("X-Orca-Test-Token") != TOKEN:
            return self._send(401, {"ok": False, "error": "bad token"})
        path = self.path.split("?", 1)[0]
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        st = _Mock.state
        st.setdefault("calls", []).append((method, path, body))
        if (method, path) == ("GET", "/health"):
            return self._send(200, {"ok": True, "initialized": True, "has_plater": True, "instrumented": True})
        if (method, path) == ("POST", "/project/load"):
            st["objects"] = [{"name": pathlib.Path(body.get("path") or body["paths"][0]).name}]
            return self._send(200, {"ok": True, "async": bool(body.get("async"))})
        if (method, path) == ("GET", "/project/load_status"):
            return self._send(200, {"ok": True, "loading": False, "object_count": len(st.get("objects", []))})
        if (method, path) == ("GET", "/objects"):
            return self._send(200, {"ok": True, "objects": st.get("objects", [])})
        if (method, path) == ("POST", "/config/get"):
            return self._send(200, {"ok": True, "values": {k: "0.2" for k in body.get("keys", [])}})
        if (method, path) == ("POST", "/slice/start"):
            return self._send(200, {"ok": True, "slice_generation": 7})
        if (method, path) == ("POST", "/slice/wait"):
            return self._send(200, {"ok": True, "slice_result_valid": True})
        if (method, path) == ("POST", "/project/export_3mf"):
            pathlib.Path(body["output_path"]).write_bytes(b"PK\x03\x04fake")
            return self._send(200, {"ok": True})
        if (method, path) == ("POST", "/plate/arrange"):
            return self._send(504, {"ok": False, "timeout": True, "executed": False, "blocking_modal": "Spiral Mode"})
        if (method, path) == ("GET", "/camera"):
            return self._send(200, {"ok": True, "zoom": 1.0})
        return self._send(404, {"ok": False, "error": f"mock has no {method} {path}"})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


def _mock_server():
    _Mock.state = {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _call(host, name, args=None):
    resp = m.handle(host, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": args or {}}})
    res = resp["result"]
    return res, json.loads(res["content"][0]["text"])


# ----------------------------------------------------------------------------- tests

def test_routes_match_bridge_server():
    src = (ROOT / "cpp" / "src" / "BridgeServer.cpp").read_text(encoding="utf-8")
    registered = {f"{a.upper()} {b}" for a, b in re.findall(r'srv\.(Get|Post)\("([^"]+)"', src)}
    assert registered == set(m.ROUTES), (registered ^ set(m.ROUTES))


def test_tool_definitions_are_well_formed():
    names = [t["name"] for t in m.TOOLS]
    assert len(names) == len(set(names)) and len(names) >= 25
    for t in m.tool_listing():
        assert t["inputSchema"]["type"] == "object" and t["description"]
        ann = t["annotations"]
        assert not (ann["readOnlyHint"] and ann["destructiveHint"])
        for req in t["inputSchema"].get("required", []):
            assert req in t["inputSchema"]["properties"], (t["name"], req)
    ro = {t["name"] for t in m.TOOLS if t["annotations"]["readOnlyHint"]}
    assert {"orca_status", "orca_objects", "orca_config_get", "orca_modals", "orca_logs"} <= ro
    destructive = {t["name"] for t in m.TOOLS if t["annotations"]["destructiveHint"]}
    assert {"orca_close", "orca_new_project", "orca_object_delete", "orca_rpc"} <= destructive


def test_stdio_protocol_roundtrip():
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "orca_status", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "bogus/method"},
        {"jsonrpc": "2.0", "id": 6, "method": "ping"},
    ]
    stdin = "".join(json.dumps(x) + "\n" for x in msgs) + "not json\n"
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "orca_bridge_mcp.py")], input=stdin.encode(),
                          capture_output=True, timeout=60, env={**os.environ, "ORCA_BRIDGE_EXE": ""})
    out = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
    by_id = {r.get("id"): r for r in out}
    assert by_id[1]["result"]["protocolVersion"] == "2025-06-18"
    assert by_id[1]["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert len(by_id[2]["result"]["tools"]) == len(m.TOOLS)
    assert "handler" not in by_id[2]["result"]["tools"][0]
    status = json.loads(by_id[3]["result"]["content"][0]["text"])
    assert status["active"] is False and by_id[3]["result"]["isError"] is False
    assert by_id[4]["error"]["code"] == -32602
    assert by_id[5]["error"]["code"] == -32601
    assert by_id[6]["result"] == {}
    assert by_id[None]["error"]["code"] == -32700           # parse error
    assert len(out) == 7                                     # no response to the notification
    assert b"ready" in proc.stderr                           # diagnostics on stderr, never stdout


def test_unsupported_protocol_version_falls_back_to_latest():
    r = m.handle(m.BridgeHost(), {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "1999-01-01"}})
    assert r["result"]["protocolVersion"] == m.PROTOCOL_VERSIONS[0]


def test_tools_against_mock_bridge():
    srv = _mock_server()
    host = m.BridgeHost()
    try:
        res, body = _call(host, "orca_objects")
        assert res["isError"] and "orca_launch" in body["error"]          # nothing attached yet

        res, body = _call(host, "orca_attach", {"port": srv.server_address[1], "token": TOKEN})
        assert not res["isError"] and body["health"]["has_plater"]

        with tempfile.TemporaryDirectory() as td:
            model = pathlib.Path(td) / "cube.3mf"
            model.write_bytes(b"x")
            res, body = _call(host, "orca_load_project", {"path": "relative.3mf"})
            assert res["isError"] and "absolute" in body["error"]
            res, body = _call(host, "orca_load_project", {"path": str(pathlib.Path(td) / "missing.3mf")})
            assert res["isError"] and "not found" in body["error"]
            res, body = _call(host, "orca_load_project", {"path": str(model)})
            assert not res["isError"] and body["objects"] == 1
            assert ("POST", "/project/load", {"path": str(model.resolve()), "mode": "project", "async": True}) \
                in _Mock.state["calls"]

            res, body = _call(host, "orca_config_get", {})
            assert res["isError"]
            res, body = _call(host, "orca_config_get", {"keys": ["layer_height"]})
            assert body["values"] == {"layer_height": "0.2"} and res["structuredContent"] == body

            res, body = _call(host, "orca_slice", {"timeout_s": 5})
            assert body["slice_result_valid"] and body["slice_generation"] == 7

            out = pathlib.Path(td) / "out" / "p.gcode.3mf"
            res, body = _call(host, "orca_export_3mf", {"output_path": str(out)})
            assert not res["isError"] and body["size_bytes"] > 0
            res, body = _call(host, "orca_export_3mf", {"output_path": str(out)})
            assert res["isError"] and "overwrite" in body["error"]          # never replaces silently
            res, body = _call(host, "orca_export_3mf", {"output_path": str(out), "overwrite": True})
            assert not res["isError"]

            os.environ["ORCA_BRIDGE_MCP_ROOTS"] = str(pathlib.Path(td) / "out")
            try:
                res, body = _call(host, "orca_load_project", {"path": str(model)})
                assert res["isError"] and "ORCA_BRIDGE_MCP_ROOTS" in body["error"]
                res, body = _call(host, "orca_rpc", {"method": "POST", "path": "/project/load",
                                                     "body": {"path": str(model)}})
                assert res["isError"] and "ORCA_BRIDGE_MCP_ROOTS" in body["error"]
            finally:
                del os.environ["ORCA_BRIDGE_MCP_ROOTS"]

        res, body = _call(host, "orca_rpc", {"method": "POST", "path": "/shell/exec"})
        assert res["isError"] and "unknown route" in body["error"]
        res, body = _call(host, "orca_rpc", {"method": "GET", "path": "/camera"})
        assert not res["isError"] and body["zoom"] == 1.0

        res, body = _call(host, "orca_arrange")
        assert res["isError"] and "orca_modals" in body["detail"]["hint"]   # blocking modal guidance

        res, body = _call(host, "orca_close")
        assert body["closed"] and "detached" in body["shutdown"]
        assert host.client is None
    finally:
        srv.shutdown()


def test_large_results_are_truncated():
    r = m._result({"blob": "x" * (m.MAX_TEXT + 10)})
    assert r["content"][0]["text"].endswith("narrow the request]") and "structuredContent" not in r


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
