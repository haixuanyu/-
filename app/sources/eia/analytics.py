from app.sources.eia.schemas import (
    PricePoint,
    PriceSeriesStats,
)

"""
目前的确定性算法：

    ✓ 最新值
    ✓ 上一观测值
    ✓ 最新涨跌%
    ✓ 窗口涨跌%
    ✓ 窗口最高
    ✓ 窗口最低
    ✓ 观测数量
"""
def calculate_pct_change(
    current: float,
    base: float,
) -> float | None:

    if base == 0:
        return None

    return round(
        (current - base) / base * 100,
        2,
    )


def calculate_price_stats(
    points: list[PricePoint],
) -> PriceSeriesStats:

    if not points:
        raise ValueError(
            "价格序列不能为空"
        )

    latest = points[-1]
    first = points[0]

    minimum = min(
        points,
        key=lambda item: item.value,
    )

    maximum = max(
        points,
        key=lambda item: item.value,
    )

    previous = (
        points[-2]
        if len(points) >= 2
        else None
    )

    latest_change_pct = None

    if previous is not None:
        latest_change_pct = (
            calculate_pct_change(
                latest.value,
                previous.value,
            )
        )

    window_change_pct = (
        calculate_pct_change(
            latest.value,
            first.value,
        )
    )

    return PriceSeriesStats(
        observation_count=len(points),

        latest_period=latest.period,
        latest_value=latest.value,

        previous_period=(
            previous.period
            if previous
            else None
        ),

        previous_value=(
            previous.value
            if previous
            else None
        ),

        latest_change_pct=(
            latest_change_pct
        ),

        window_start_period=first.period,
        window_start_value=first.value,
        window_change_pct=window_change_pct,

        min_period=minimum.period,
        min_value=minimum.value,

        max_period=maximum.period,
        max_value=maximum.value,
    )