from datetime import date

from sqlmodel import Session, func, select

from app.sources.epu.models import EconomicPolicyUncertainty


def get_latest_epu_period(session: Session) -> date | None:
    statement = select(func.max(EconomicPolicyUncertainty.period)).where(
        EconomicPolicyUncertainty.epu.is_not(None)
    )
    return session.exec(statement).one()


def list_current_epu_countries(session: Session) -> list[str]:
    """每个国家自己的最新数据日期 = 整张表最新日期"""
    latest_period = get_latest_epu_period(session)
    if latest_period is None:
        return []

    statement = (
        select(EconomicPolicyUncertainty.country)
        .where(EconomicPolicyUncertainty.period.is_not(None))
        .where(EconomicPolicyUncertainty.epu.is_not(None))
        .group_by(EconomicPolicyUncertainty.country)
        .having(func.max(EconomicPolicyUncertainty.period) == latest_period)
        .order_by(EconomicPolicyUncertainty.country)
    )
    countries = [country for country in session.exec(statement).all() if country]
    return ["Global", *[country for country in countries if country != "Global"]]


def list_epu_indices(
    session: Session,
    *,
    countries: list[str],
    limit_per_country: int = 13,
) -> dict[str, list[EconomicPolicyUncertainty]]:
    """根据国家列表，分别获取每个国家最近 N 个月的 EPU 数据。"""
    if not countries:
        return {}

    statement = (
        select(EconomicPolicyUncertainty)
        .where(EconomicPolicyUncertainty.country.in_(countries))
        .where(EconomicPolicyUncertainty.period.is_not(None))
        .where(EconomicPolicyUncertainty.epu.is_not(None))
        .order_by(
            EconomicPolicyUncertainty.country,
            EconomicPolicyUncertainty.period.desc(),
            EconomicPolicyUncertainty.id.desc(),
        )
    )
    rows_by_country: dict[str, list[EconomicPolicyUncertainty]] = {}
    for row in session.exec(statement).all():
        if row.country is None:
            continue
        rows_by_country.setdefault(row.country, []).append(row)

    return {
        country: list(reversed(rows[:limit_per_country]))
        for country, rows in rows_by_country.items()
    }
