#!/usr/bin/env python3
"""Antigravity 2.0 Web UI sidecar launcher for Antigravity Quota Portal."""

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def resolve_port() -> int:
    """Resolve the listening port injected by Antigravity 2.0 or fall back to 8080."""
    for env_var in (
        "ANTIGRAVITY_SIDECAR_WEB_PORT",
        "SIDECAR_PORT",
        "ANTIGRAVITY_SIDECAR_PORT",
        "PORT",
    ):
        raw = os.environ.get(env_var, "").strip()
        if raw:
            try:
                port = int(raw)
                if 1 <= port <= 65535:
                    return port
            except ValueError:
                continue
    return 8080


def resolve_host() -> str:
    """Resolve the bind host, defaulting to loopback for local desktop sidecar safety."""
    for env_var in ("SIDECAR_HOST", "HOST"):
        raw = os.environ.get(env_var, "").strip()
        if raw:
            return raw
    return "127.0.0.1"


def main() -> None:
    os.chdir(REPO_ROOT)
    repo_str = str(REPO_ROOT)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)

    import uvicorn

    host = resolve_host()
    port = resolve_port()
    log_level = os.environ.get("SIDECAR_LOG_LEVEL", "info").lower()

    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        log_level=log_level,
    )


if __name__ == "__main__":
    main()
