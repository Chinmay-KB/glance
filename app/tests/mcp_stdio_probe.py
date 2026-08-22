"""Probe the MCP stdio server with raw JSON-RPC (PLAN.md M6 evidence).

Usage: python tests/mcp_stdio_probe.py
Expects: initialize -> server info; tools/list -> our five tools.
"""
import json
import subprocess
import sys


def main() -> int:
    proc = subprocess.Popen(
        [sys.executable, "wp_mirror.py", "mcp", "--allow-fake"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8")

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def recv():
        line = proc.stdout.readline()
        return json.loads(line) if line.strip() else None

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                         "clientInfo": {"name": "probe", "version": "0.0.1"}}})
        init = recv()
        assert init and "serverInfo" in init["result"], init
        print("initialize OK:", init["result"]["serverInfo"])

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tl = recv()
        names = sorted(t["name"] for t in tl["result"]["tools"])
        print("tools/list OK:", names)
        expected = {"device_status", "record_start", "record_stop",
                    "screenshot", "stream_url"}
        assert expected <= set(names), f"missing {expected - set(names)}"
        print("MCP_STDIO_PROBE=PASS")
        return 0
    finally:
        proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
