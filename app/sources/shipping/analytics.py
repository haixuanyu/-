from app.sources.shipping.schemas import ShippingIndexPoint, ShippingIndexStats


def calculate_pct_change(current: float, base: float) -> float | None:
    if base == 0:
        return None
    return round((current - base) / base * 100, 2)


def calculate_index_stats(points: list[ShippingIndexPoint]) -> ShippingIndexStats:
    if not points:
        raise ValueError("航运指数序列不能为空")

    latest = points[-1]
    previous = points[-2] if len(points) >= 2 else None
    first = points[0]
    values = [point.value for point in points]
    return ShippingIndexStats(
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
        window_start_period=first.period,
        window_start_value=first.value,
        window_change_pct=calculate_pct_change(latest.value, first.value),
        window_min=round(min(values), 2),
        window_max=round(max(values), 2),
    )
