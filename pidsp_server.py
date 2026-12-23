#!/usr/bin/env python3
"""
PiDSP Multi-Chain USB Audio DSP Bridge — Server Entry Point

Runs on Raspberry Pi (Debian/DietPi, default port 80 when root) or locally for
development (default port 8080 on Windows / non-root). Override via PIDSP_HOST / PIDSP_PORT.
"""

from __future__ import annotations

import os

import uvicorn

from pidsp.api import app  # noqa: F401  (re-exported for ASGI runners like uvicorn pidsp_server:app)


def _default_port() -> int:
    env_port = os.environ.get("PIDSP_PORT")
    if env_port:
        return int(env_port)
    if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0:
        return 80
    return 8080


if __name__ == "__main__":
    host = os.environ.get("PIDSP_HOST", "0.0.0.0")
    port = _default_port()
    uvicorn.run(app, host=host, port=port)
