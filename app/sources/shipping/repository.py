from datetime import date

from sqlalchemy import or_
from sqlmodel import Session, func, select

from app.sources.shipping.models import ShippingIndex


def get_latest_shipping_period(session: Session) -> date | None:
    statement = select(func.max(ShippingIndex.period)).where(
        or_(ShippingIndex.scfi.is_not(None), ShippingIndex.ccfi.is_not(None))
    )
    return session.exec(statement).one()


def list_shipping_indices(
    session: Session,
    *,
    limit: int = 26,
) -> list[ShippingIndex]:
    statement = (
        select(ShippingIndex)
        .where(or_(ShippingIndex.scfi.is_not(None), ShippingIndex.ccfi.is_not(None)))
        .order_by(
            ShippingIndex.period.desc(),
            ShippingIndex.id.desc(),
        )
        .limit(limit)
    )
    return list(reversed(session.exec(statement).all()))
