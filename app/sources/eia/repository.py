from datetime import date
from sqlmodel import Session, func, select
from app.sources.eia.models import EiaData

# | 当前 MVP           | `series_id`    | 频率 | 单位        |
# | ---------------- | -------------- | -- | --------- |
# | Henry Hub 天然气现货价 | `NG.RNGWHHD.D` | 日度 | `$/MMBTU` |
# | WTI 原油现货价        | `PET.RWTC.D`   | 日度 | `$/BBL`   |


WTI_SERIES_ID = "PET.RWTC.D"

HENRY_HUB_SERIES_ID = "NG.RNGWHHD.D"


def list_eia_series(
    session: Session,
    *,
    series_id: str,
    limit: int = 30,
) -> list[EiaData]:

    statement = (
        select(EiaData)
        .where(
            EiaData.series_id == series_id
        )
        .where(
            EiaData.value.is_not(None)
        )
        .order_by(
            EiaData.period.desc(),
            EiaData.id.desc(),
        )
        .limit(limit)
    )

    rows = list(
        session.exec(statement).all()
    )

    rows.reverse()

    return rows
#PET.RWTC.D
# → 最新30个有效观测值
#
# NG.RNGWHHD.D
# → 最新30个有效观测值
def list_wti_prices(
    session: Session,
) -> list[EiaData]:

    return list_eia_series(
        session,
        series_id=WTI_SERIES_ID,
        limit=30,
    )


def list_henry_hub_prices(
    session: Session,
) -> list[EiaData]:

    return list_eia_series(
        session,
        series_id=HENRY_HUB_SERIES_ID,
        limit=30,
    )

def get_latest_series_period(
    session: Session,
    *,
    series_id: str,
) -> date | None:

    statement = select(
        func.max(EiaData.period)
    ).where(
        EiaData.series_id == series_id,
        EiaData.value.is_not(None),
    )

    return session.exec(
        statement
    ).one()
