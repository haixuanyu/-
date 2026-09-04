#以数据库中最新事件时间作为简报截止时间。
from datetime import timedelta
from sqlalchemy import func
from sqlmodel import Session, select

from app.sources.gdacs.models import (
    GdacsDisaster,
)


def get_latest_event_date(
    session: Session,
):
    """拿数据库最新日期。"""
    statement = select(
        func.max(GdacsDisaster.fromdate)
    )

    return session.exec(
        statement
    ).one()



def list_recent_disasters(
    session: Session,
    *,
    window_days: int = 7,
    limit: int = 30,
) -> list[GdacsDisaster]:

    latest_date = get_latest_event_date(
        session
    )

    if latest_date is None:
        return []

    cutoff = (
        latest_date
        - timedelta(days=window_days)
    )

    statement = (
        select(GdacsDisaster)
        .where(
            GdacsDisaster.fromdate >= cutoff
        )
        .where(
            GdacsDisaster.fromdate <= latest_date
        )
        .order_by(
            GdacsDisaster.fromdate.desc(),
            GdacsDisaster.id.desc(),
        )
        .limit(limit)
    )

    return list(
        session.exec(statement).all()
    )
