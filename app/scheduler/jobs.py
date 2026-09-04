import asyncio
import logging

from sqlmodel import Session

from app.database import get_engine

from app.reporting.generation import (
    generate_report_if_needed,
)

from app.reporting.registry import (
    get_report_registry,
)


logger = logging.getLogger(__name__)


async def run_news_refresh() -> None:
    """Refresh the canonical news snapshot without blocking API requests."""
    try:
        from server.news_runtime import get_news_runtime
        await asyncio.to_thread(get_news_runtime().refresh)
    except Exception:
        logger.exception("Background news refresh failed")


async def run_event_ingestion_group(group: str) -> None:
    """Run one independently locked event-source cadence group."""
    try:
        from server.event_intelligence import get_event_ingestion_service
        await asyncio.to_thread(get_event_ingestion_service().collect_group, group)
    except Exception:
        logger.exception("Background event ingestion failed group=%s", group)

def _selected_report_sources(registry, requested_sources=None) -> list[str]:
    available = registry.keys()
    if requested_sources is None:
        return available
    selected: list[str] = []
    for source in requested_sources:
        source = str(source).strip()
        if not source:
            continue
        if source not in available:
            logger.warning("Unknown report scheduler source skipped: %s", source)
            continue
        if source not in selected:
            selected.append(source)
    return selected


async def run_report_generation_cycle2(*, sources=None) -> None:

    report_registry = (
        get_report_registry()
    )

    sources = _selected_report_sources(report_registry, sources)

    print(
        "scheduler sources:",
        sources,
    )

    for source in sources:

        print(
            f"checking source: {source}"
        )

        try:

            with Session(
                get_engine()
            ) as session:

                result = await (
                    generate_report_if_needed(
                        source=source,
                        session=session,
                        force=False,
                    )
                )

            print(
                f"source={source} "
                f"status={result.status} "
                f"report_id={result.report_id}"
            )

        except Exception as exc:

            print(
                f"source={source} "
                f"ERROR: {exc!r}"
            )

    print(
        "scheduler cycle completed"
    )

async def run_report_generation_cycle(*, sources=None) -> None:
    report_registry = (
        get_report_registry()
    )

    sources = _selected_report_sources(report_registry, sources)

    logger.info(
        "Report generation cycle started sources=%s",
        sources,
    )
    for source in sources:

        try:

            with Session(
                get_engine()
            ) as session:

                result = await (
                    generate_report_if_needed(
                        source=source,
                        session=session,
                        force=False,
                    )
                )


            logger.info(
                "Report generation result "
                "source=%s status=%s report_id=%s",
                source,
                result.status,
                result.report_id,
            )


        except Exception:

            logger.exception(
                "Automatic report generation failed "
                "source=%s",
                source,
            )


    logger.info(
        "Report generation cycle completed"
    )
