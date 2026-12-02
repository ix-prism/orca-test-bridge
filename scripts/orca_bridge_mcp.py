"""Entry point for the orca-test-bridge MCP server (stdio) without installing the package.

    claude mcp add orca-bridge -- python <repo>/scripts/orca_bridge_mcp.py --exe <pack>/snapmaker-orca.exe
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "python"))

from orca_bridge.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
