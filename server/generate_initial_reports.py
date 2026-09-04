"""Generate the first persisted report for sources not seeded by the SQL dump."""

from __future__ import annotations

import asyncio
from pathlib import Path

from dotenv import load_dotenv
from sqlmodel import Session


PROJECT_ROOT = Path(__file__).resolve().parent.parent
INITIAL_SOURCES = (
    "fao",
    "openmeteo",
    "epu",
    "shipping",
    "gscpi",
    "worldbank",
    "bdi",
    "comtrade",
)


async def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")

    from app.database import get_engine
    from app.reporting.generation import generate_report_if_needed
    from app.reporting.schema import ensure_generated_report_schema

    engine = get_engine()
    ensure_generated_report_schema(engine)

    failed = False
    for source in INITIAL_SOURCES:
        try:
            with Session(engine) as session:
                result = await generate_report_if_needed(source=source, session=session, force=True)
            print(
                f"source={result.source} status={result.status} "
                f"report_id={result.report_id} message={result.message}"
            )
            failed = failed or result.status == "no_data"
        except Exception as exc:
            failed = True
            print(f"source={source} ERROR={type(exc).__name__}: {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
