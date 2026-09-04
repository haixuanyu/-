from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class WeatherLocation(BaseModel):
    code: str
    name: str
    latitude: float
    longitude: float


class LandWeatherDay(BaseModel):
    period: date
    t_mean: float | None = None
    t_max: float | None = None
    t_min: float | None = None
    precip: float | None = None
    wind_max: float | None = None
    sunshine_duration: float | None = None


class MarineWeatherDay(BaseModel):
    period: date
    wave_height: float | None = None
    wave_period: float | None = None
    swell_wave_height: float | None = None
    sst: float | None = None


class LandObservation(BaseModel):
    location: WeatherLocation
    data: LandWeatherDay


class MarineObservation(BaseModel):
    location: WeatherLocation
    data: MarineWeatherDay


class LandForecastStats(BaseModel):
    start_period: date
    end_period: date
    observation_count: int
    mean_temperature: float | None = None
    total_precipitation: float | None = None
    max_wind: float | None = None


class MarineForecastStats(BaseModel):
    start_period: date
    end_period: date
    observation_count: int
    max_wave_height: float | None = None
    mean_sst: float | None = None


class LandForecastSeries(BaseModel):
    location: WeatherLocation
    fetched_at: date
    data: list[LandWeatherDay]
    stats: LandForecastStats


class MarineForecastSeries(BaseModel):
    location: WeatherLocation
    fetched_at: date
    data: list[MarineWeatherDay]
    stats: MarineForecastStats


class OpenMeteoReportInput(BaseModel):
    data_as_of: date
    land_observations: list[LandObservation]
    marine_observations: list[MarineObservation]
    land_forecasts: list[LandForecastSeries]
    marine_forecasts: list[MarineForecastSeries]


class OpenMeteoBriefResult(BaseModel):
    summary: str
    land_weather_assessment: str
    marine_weather_assessment: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class OpenMeteoReportResponse(BaseModel):
    data: OpenMeteoReportInput
    analysis: OpenMeteoBriefResult
    search: SearchEvidence
