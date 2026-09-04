"""Backward-compatible import for the historical report-only entry point.

``server.main`` is the single runtime application. Keeping this module as a
thin alias avoids two independent lifespan/scheduler implementations while
preserving imports used by older local tooling.
"""

from pathlib import Path

from fastapi.staticfiles import StaticFiles

from server.main import app, lifespan


# The static preview was part of the old report-only app. Mount it on the
# canonical application once so old preview links remain valid without
# creating a second FastAPI process.
if not any(getattr(route, "path", None) == "/preview" for route in app.routes):
    app.mount(
        "/preview",
        StaticFiles(directory=str(Path(__file__).resolve().parent / "static"), html=True),
        name="preview",
    )

__all__ = ["app", "lifespan"]
