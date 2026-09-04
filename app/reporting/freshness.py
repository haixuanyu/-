from datetime import date

from pydantic import BaseModel
from typing import Literal

SOURCE_FRESHNESS_DAYS = {
        "eia": 4,   #4 天以内认为 fresh
        "gdacs": 1, #1 天以内认为 fresh
        "fao": 45,  #月度指数，预留正常发布日期滞后
        "openmeteo": 2,  #日度观测与预报快照
        "epu": 90,  #月度指数，允许发布滞后
        "shipping": 14,  #周度指数，兼容节假日发布间隔
        "gscpi": 45,  #月度指数，预留正常发布日期滞后
        "worldbank": 45,  #月度商品价格，预留正常发布日期滞后
        "bdi": 7,  #工作日日度指数，兼容周末与节假日
        "comtrade": 75,  #月度/年度贸易数据，预留发布滞后
    }

class FreshnessInfo(BaseModel):

    status: Literal[
        "fresh",
        "stale",
        "unknown",
    ]

    age_days: int | None

    threshold_days: int | None


def calculate_freshness(
    *,
    source: str,
    data_as_of: date | None,
    today: date | None = None,
) -> FreshnessInfo:
    """
    当前日期
        2026-08-13

        EIA data_as_of
        2026-08-12
    那么：
        age_days = 1
        threshold = 4

        1 <= 4
        ↓
        fresh
    如果:
        data_as_of
        2026-08-03
    那么：
        age_days = 10

        10 > 4
        ↓
        stale
    """
    if data_as_of is None:
        return FreshnessInfo(
            status="unknown",
            age_days=None,
            threshold_days=None,
        )

    threshold_days = (
        SOURCE_FRESHNESS_DAYS.get(
            source
        )
    )

    if threshold_days is None:
        return FreshnessInfo(
            status="unknown",
            age_days=None,
            threshold_days=None,
        )

    current_date = (
        today
        or date.today()
    )

    age_days = (
        current_date - data_as_of
    ).days

    # 防止因为时间/数据问题出现负值
    age_days = max(
        age_days,
        0,
    )

    status = (
        "fresh"
        if age_days <= threshold_days
        else "stale"
    )

    return FreshnessInfo(
        status=status,
        age_days=age_days,
        threshold_days=threshold_days,
    )
