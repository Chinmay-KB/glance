"""MCP stdio server (PLAN.md M6): expose the mirror to AI agents.

Tools: device_status / screenshot / record_start / record_stop / stream_url.
Requires the `mcp` SDK (uv pip install mcp). Run: python wp_mirror.py mcp
"""
from __future__ import annotations

import json
import time
from pathlib import Path


def build_server(source_kind: str = "auto", allow_fake: bool = True):
    try:  # mcp >= 2.0
        from mcp.server.mcpserver import MCPServer
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore

    from .framesource import make_source
    from .screenshot import save_screenshot
    from .recorder import make_recorder

    mcp = MCPServer(name="wp-mirror")
    state = {"source": None, "recorder": None}

    def _get_source():
        if state["source"] is None:
            state["source"] = make_source(source_kind, allow_fake_fallback=allow_fake)
            state["source"].open()
        return state["source"]

    def _next_frame(timeout=10.0):
        src = _get_source()
        deadline = time.time() + timeout
        while time.time() < deadline:
            f = src.read_frame()
            if f is not None:
                return f
            time.sleep(0.01)
        raise RuntimeError("no frame within timeout — is the phone projecting?")

    @mcp.tool()
    def device_status() -> str:
        """List WP8.1 USB projection devices and the active frame source."""
        from .device import enumerate_projection_devices
        devs = enumerate_projection_devices()
        lines = [f"- {d.description or '<unnamed>'}: {d.device_path}" for d in devs]
        active = state["source"].info.name if state["source"] else "none yet"
        return json.dumps({"devices": len(devs),
                           "detail": lines or ["none present"],
                           "active_source": active})

    @mcp.tool()
    def screenshot(path: str = "") -> str:
        """Grab one frame from the phone; save PNG; return path + dimensions."""
        f = _next_frame()
        p = Path(path) if path else Path("shots") / f"mcp_{time.strftime('%Y%m%d_%H%M%S')}.png"
        save_screenshot(f, p)
        w, h, _ = f.rotated_rgb()
        return json.dumps({"saved": str(p), "width": w, "height": h,
                           "source": f.source, "orientation": f.orientation})

    @mcp.tool()
    def record_start(path: str = "") -> str:
        """Start recording frames to mp4 (PNG-seq fallback)."""
        if state["recorder"]:
            return json.dumps({"error": "already recording"})
        p = Path(path) if path else Path("clips") / f"clip_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        rec = make_recorder(p, fps=30.0)
        rec.open(_next_frame())
        state["recorder"] = rec
        return json.dumps({"started": str(rec.out_path if hasattr(rec, 'out_path') else rec.out_dir)})

    @mcp.tool()
    def record_stop() -> str:
        """Stop the active recording."""
        rec = state["recorder"]
        if not rec:
            return json.dumps({"error": "not recording"})
        rec.close()
        state["recorder"] = None
        return json.dumps(rec.stats())

    @mcp.tool()
    def stream_url(port: int = 8765) -> str:
        """Start the browser MJPEG viewer in the background; return its URL."""
        import threading
        from .webviewer import WebViewer
        v = WebViewer(_get_source(), port=port)
        threading.Thread(target=v.run, daemon=True).start()
        time.sleep(0.5)
        return json.dumps({"url": f"http://127.0.0.1:{port}"})

    return mcp


if __name__ == "__main__":
    build_server().run()
