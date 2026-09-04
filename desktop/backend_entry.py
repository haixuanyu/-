"""PyInstaller entry point for the local desktop backend."""

from __future__ import annotations

import os

# Pydantic's optional Logfire plugin calls inspect.getsource during model
# creation. Frozen modules do not have source files, so disable optional
# instrumentation for the desktop sidecar while retaining normal validation.
os.environ.setdefault("PYDANTIC_DISABLE_PLUGINS", "true")

import uvicorn

from server.main import app


def _port() -> int:
    raw = str(os.getenv("SERVER_PORT", "8765")).strip()
    try:
        value = int(raw)
    except ValueError as exc:  # pragma: no cover - validated by the launcher
        raise SystemExit("SERVER_PORT must be an integer between 1 and 65535") from exc
    if not 1 <= value <= 65535:
        raise SystemExit("SERVER_PORT must be an integer between 1 and 65535")
    return value


if __name__ == "__main__":
    uvicorn.run(
        app,
        host=os.getenv("SERVER_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_port(),
        log_level=os.getenv("LOG_LEVEL", "warning").strip().lower() or "warning",
        access_log=False,
    )
