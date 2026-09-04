from datetime import date
from decimal import Decimal

from sqlmodel import Field, SQLModel


class OpenMeteoLandObservation(SQLModel, table=True):
    __tablename__ = "openmeteo_land_obs"

    location_code: str = Field(primary_key=True, max_length=20)
    location_name: str = Field(max_length=50)
    latitude: Decimal
    longitude: Decimal
    period: date = Field(primary_key=True)
    timezone: str | None = None
    utc_offset_seconds: int | None = None
    t_mean: Decimal | None = None
    t_max: Decimal | None = None
    t_min: Decimal | None = None
    precip: Decimal | None = None
    wind_max: Decimal | None = None
    sunshine_duration: Decimal | None = None


class OpenMeteoLandForecast(SQLModel, table=True):
    __tablename__ = "openmeteo_land_fcst"

    location_code: str = Field(primary_key=True, max_length=20)
    location_name: str = Field(max_length=50)
    latitude: Decimal
    longitude: Decimal
    period: date = Field(primary_key=True)
    fetched_at: date = Field(primary_key=True)
    timezone: str | None = None
    utc_offset_seconds: int | None = None
    t_mean: Decimal | None = None
    t_max: Decimal | None = None
    t_min: Decimal | None = None
    precip: Decimal | None = None
    wind_max: Decimal | None = None
    sunshine_duration: Decimal | None = None


class OpenMeteoMarineObservation(SQLModel, table=True):
    __tablename__ = "openmeteo_marine_obs"

    location_code: str = Field(primary_key=True, max_length=20)
    location_name: str = Field(max_length=50)
    latitude: Decimal
    longitude: Decimal
    period: date = Field(primary_key=True)
    timezone: str | None = None
    utc_offset_seconds: int | None = None
    wave_height: Decimal | None = None
    wave_period: Decimal | None = None
    swell_wave_height: Decimal | None = None
    sst: Decimal | None = None


class OpenMeteoMarineForecast(SQLModel, table=True):
    __tablename__ = "openmeteo_marine_fcst"

    location_code: str = Field(primary_key=True, max_length=20)
    location_name: str = Field(max_length=50)
    latitude: Decimal
    longitude: Decimal
    period: date = Field(primary_key=True)
    fetched_at: date = Field(primary_key=True)
    timezone: str | None = None
    utc_offset_seconds: int | None = None
    wave_height: Decimal | None = None
    wave_period: Decimal | None = None
    swell_wave_height: Decimal | None = None
    sst: Decimal | None = None
