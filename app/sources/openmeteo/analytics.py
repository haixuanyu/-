from app.sources.openmeteo.schemas import (
    LandForecastStats,
    LandWeatherDay,
    MarineForecastStats,
    MarineWeatherDay,
)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def calculate_land_forecast_stats(days: list[LandWeatherDay]) -> LandForecastStats:
    if not days:
        raise ValueError("陆域预报序列不能为空")

    temperatures = [day.t_mean for day in days if day.t_mean is not None]
    precipitation = [day.precip for day in days if day.precip is not None]
    winds = [day.wind_max for day in days if day.wind_max is not None]
    return LandForecastStats(
        start_period=days[0].period,
        end_period=days[-1].period,
        observation_count=len(days),
        mean_temperature=_mean(temperatures),
        total_precipitation=round(sum(precipitation), 2) if precipitation else None,
        max_wind=round(max(winds), 2) if winds else None,
    )


def calculate_marine_forecast_stats(days: list[MarineWeatherDay]) -> MarineForecastStats:
    if not days:
        raise ValueError("海洋预报序列不能为空")

    waves = [day.wave_height for day in days if day.wave_height is not None]
    temperatures = [day.sst for day in days if day.sst is not None]
    return MarineForecastStats(
        start_period=days[0].period,
        end_period=days[-1].period,
        observation_count=len(days),
        max_wave_height=round(max(waves), 2) if waves else None,
        mean_sst=_mean(temperatures),
    )
