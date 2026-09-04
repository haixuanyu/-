from datetime import date, timedelta

from sqlmodel import Session, func, select

from app.sources.openmeteo.models import (
    OpenMeteoLandForecast,
    OpenMeteoLandObservation,
    OpenMeteoMarineForecast,
    OpenMeteoMarineObservation,
)


def _max_date(session: Session, model: object, column: object) -> date | None:
    return session.exec(select(func.max(column))).one()


def get_latest_land_observation_period(session: Session) -> date | None:
    return _max_date(session, OpenMeteoLandObservation, OpenMeteoLandObservation.period)


def get_latest_marine_observation_period(session: Session) -> date | None:
    return _max_date(session, OpenMeteoMarineObservation, OpenMeteoMarineObservation.period)


def get_latest_land_forecast_snapshot(session: Session) -> date | None:
    return _max_date(session, OpenMeteoLandForecast, OpenMeteoLandForecast.fetched_at)


def get_latest_marine_forecast_snapshot(session: Session) -> date | None:
    return _max_date(session, OpenMeteoMarineForecast, OpenMeteoMarineForecast.fetched_at)


def get_latest_openmeteo_data_as_of(session: Session) -> date | None:
    dates = [
        get_latest_land_observation_period(session),
        get_latest_marine_observation_period(session),
        get_latest_land_forecast_snapshot(session),
        get_latest_marine_forecast_snapshot(session),
    ]
    return max((value for value in dates if value is not None), default=None)


def list_latest_land_observations(session: Session) -> list[OpenMeteoLandObservation]:
    latest = get_latest_land_observation_period(session)
    if latest is None:
        return []
    return list(session.exec(
        select(OpenMeteoLandObservation)
        .where(OpenMeteoLandObservation.period == latest)
        .order_by(OpenMeteoLandObservation.location_code)
    ).all())


def list_latest_marine_observations(session: Session) -> list[OpenMeteoMarineObservation]:
    latest = get_latest_marine_observation_period(session)
    if latest is None:
        return []
    return list(session.exec(
        select(OpenMeteoMarineObservation)
        .where(OpenMeteoMarineObservation.period == latest)
        .order_by(OpenMeteoMarineObservation.location_code)
    ).all())


def list_latest_land_forecasts(
    session: Session,
    *,
    horizon_days: int = 7,
) -> list[OpenMeteoLandForecast]:
    snapshot = get_latest_land_forecast_snapshot(session)
    if snapshot is None:
        return []
    return list(session.exec(
        select(OpenMeteoLandForecast)
        .where(OpenMeteoLandForecast.fetched_at == snapshot)
        .where(OpenMeteoLandForecast.period >= snapshot)
        .where(OpenMeteoLandForecast.period <= snapshot + timedelta(days=horizon_days - 1))
        .order_by(OpenMeteoLandForecast.location_code, OpenMeteoLandForecast.period)
    ).all())


def list_latest_marine_forecasts(
    session: Session,
    *,
    horizon_days: int = 7,
) -> list[OpenMeteoMarineForecast]:
    snapshot = get_latest_marine_forecast_snapshot(session)
    if snapshot is None:
        return []
    return list(session.exec(
        select(OpenMeteoMarineForecast)
        .where(OpenMeteoMarineForecast.fetched_at == snapshot)
        .where(OpenMeteoMarineForecast.period >= snapshot)
        .where(OpenMeteoMarineForecast.period <= snapshot + timedelta(days=horizon_days - 1))
        .order_by(OpenMeteoMarineForecast.location_code, OpenMeteoMarineForecast.period)
    ).all())
