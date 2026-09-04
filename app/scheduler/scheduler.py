from apscheduler.schedulers.asyncio import (
    AsyncIOScheduler,
)
from datetime import datetime, timezone

from app.scheduler.jobs import (
    run_event_ingestion_group,
    run_news_refresh,
    run_report_generation_cycle,
)


def create_scheduler(
    *,
    interval_minutes: int,
    sources: tuple[str, ...] | None = None,
) -> AsyncIOScheduler:

    scheduler = AsyncIOScheduler()

    scheduler.add_job(
        run_report_generation_cycle,

        trigger="interval",

        minutes=interval_minutes,

        id="report-generation-cycle",

        replace_existing=True,

        max_instances=1,

        coalesce=True,
        kwargs={"sources": sources},
    )

    scheduler.add_job(run_news_refresh, trigger="interval", minutes=10,
                      id="news-background-refresh", replace_existing=True,
                      max_instances=1, coalesce=True, misfire_grace_time=120,
                      next_run_time=datetime.now(timezone.utc))
    scheduler.add_job(run_event_ingestion_group, trigger="interval", minutes=5,
                      args=["disaster"], id="event-disaster-refresh",
                      replace_existing=True, max_instances=1, coalesce=True,
                      misfire_grace_time=120, next_run_time=datetime.now(timezone.utc))
    scheduler.add_job(run_event_ingestion_group, trigger="interval", minutes=10,
                      args=["news"], id="event-news-refresh",
                      replace_existing=True, max_instances=1, coalesce=True,
                      misfire_grace_time=180, next_run_time=datetime.now(timezone.utc))
    scheduler.add_job(run_event_ingestion_group, trigger="interval", minutes=30,
                      args=["policy"], id="event-policy-refresh",
                      replace_existing=True, max_instances=1, coalesce=True,
                      misfire_grace_time=300, next_run_time=datetime.now(timezone.utc))

    return scheduler
