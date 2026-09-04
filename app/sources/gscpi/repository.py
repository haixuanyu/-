from datetime import date

from sqlmodel import Session, func, select

from app.sources.gscpi.models import GscpiObservation


def get_latest_gscpi_period(session: Session) -> date | None:
    statement = select(func.max(GscpiObservation.period)).where(
        GscpiObservation.gscpi.is_not(None)
    )
    return session.exec(statement).one()


def list_gscpi_observations(
    session: Session,
    *,
    limit: int = 25,
) -> list[GscpiObservation]:
    statement = (
        select(GscpiObservation)
        .where(GscpiObservation.period.is_not(None))
        .where(GscpiObservation.gscpi.is_not(None))
        .order_by(
            GscpiObservation.period.desc(),
            GscpiObservation.id.desc(),
        )
        .limit(limit)
    )
    return list(reversed(session.exec(statement).all()))
