from math import sqrt

from app.sources.fao.schemas import FaoIndexPoint, FaoIndexStats

"""
确定性分析:
    最新值
    +
    环比
    +
    窗口涨跌
"""
def calculate_pct_change(current: float, base: float) -> float | None:
    if base == 0:
        return None
    return round((current - base) / base * 100, 2)


def calculate_z_score(
    value: float,
    values: list[float],
) -> float | None:
    """Return the population Z-score, or None when variation is unavailable."""
    if len(values) < 2:
        return None

    average = sum(values) / len(values)
    variance = sum((item - average) ** 2 for item in values) / len(values)
    standard_deviation = sqrt(variance)
    if standard_deviation <= 1e-12:
        return None

    return round((value - average) / standard_deviation, 2)


def calculate_index_stats(points: list[FaoIndexPoint]) -> FaoIndexStats:
    if not points:
        raise ValueError("食品价格指数序列不能为空")

    latest = points[-1]                                 #最新月份
    first = points[0]                                   #当前查询窗口最早月份
    previous = points[-2] if len(points) >= 2 else None #上一个月份
    previous_year = next(
        (
            point
            for point in points
            if point.period.year == latest.period.year - 1
            and point.period.month == latest.period.month
        ),
        None,
    )
    values = [point.value for point in points]

    return FaoIndexStats(
        observation_count=len(points),
        latest_period=latest.period,
        latest_value=latest.value,
        previous_period=previous.period if previous else None,
        previous_value=previous.value if previous else None,
        latest_change_pct=(
            calculate_pct_change(latest.value, previous.value)
            if previous
            else None
        ),
        yoy_change_pct=(
            calculate_pct_change(latest.value, previous_year.value)
            if previous_year
            else None
        ),
        z_score=calculate_z_score(latest.value, values),
        window_start_period=first.period,
        window_start_value=first.value,
        window_change_pct=calculate_pct_change(latest.value, first.value),
    )
