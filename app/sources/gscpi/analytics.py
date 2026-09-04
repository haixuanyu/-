from app.sources.gscpi.schemas import GscpiPoint, GscpiStats


def calculate_gscpi_stats(points: list[GscpiPoint]) -> GscpiStats:
    if not points:
        raise ValueError("GSCPI 序列不能为空")

    latest = points[-1]
    previous = points[-2] if len(points) >= 2 else None
    first = points[0]
    values = [point.value for point in points]
    return GscpiStats(
        observation_count=len(points),
        latest_period=latest.period,
        latest_value=latest.value,
        previous_period=previous.period if previous else None,
        previous_value=previous.value if previous else None,
        latest_change_points=(
            round(latest.value - previous.value, 2)
            if previous
            else None
        ),
        window_start_period=first.period,
        window_start_value=first.value,
        window_change_points=round(latest.value - first.value, 2),
        window_min=round(min(values), 2),
        window_max=round(max(values), 2),
        positive_observation_count=sum(value > 0 for value in values),
    )
