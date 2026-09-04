from datetime import date

from sqlmodel import Session, func, select

from app.sources.bdi.models import BdiObservation


def get_latest_bdi_period(session: Session) -> date | None:
    return session.exec(select(func.max(BdiObservation.period))).one()


def list_bdi_observations(
    session: Session,
    *,
    limit: int = 30,
) -> list[BdiObservation]:
    statement = (
        select(BdiObservation)
        .where(BdiObservation.period.is_not(None))
        .where(BdiObservation.value.is_not(None))
        .order_by(BdiObservation.period.desc(), BdiObservation.id.desc())
        .limit(limit)
    )
    return list(reversed(session.exec(statement).all()))
