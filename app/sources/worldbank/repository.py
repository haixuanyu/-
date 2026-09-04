from collections import defaultdict

from sqlmodel import Session

from app.sources.material_records import (
    REPORT_COMMODITIES,
    is_global_record,
    list_material_records,
    record_value,
    to_date,
    to_float,
)
from app.sources.worldbank.models import WorldBankObservation


def list_worldbank_prices(
    session: Session,
    *,
    limit_per_commodity: int = 24,
) -> dict[str, list[WorldBankObservation]]:
    rows = list_material_records(
        session,
        source="world_bank",
        metric_types=("price",),
        commodities=REPORT_COMMODITIES,
    )
    grouped: dict[str, list[WorldBankObservation]] = defaultdict(list)
    for row in rows:
        commodity = str(record_value(row, "sub_category", "")).strip()
        period = to_date(record_value(row, "period"))
        value = to_float(record_value(row, "value"))
        unit = str(record_value(row, "unit", "provider") or "provider").strip()
        if commodity not in REPORT_COMMODITIES or period is None or value is None or not is_global_record(row):
            continue
        grouped[commodity].append(WorldBankObservation(
            commodity=commodity,
            period=period,
            value=value,
            unit=unit,
        ))

    result: dict[str, list[WorldBankObservation]] = {}
    for commodity in REPORT_COMMODITIES:
        points = sorted(grouped.get(commodity, []), key=lambda item: item.period)
        # The normalized importer is idempotent, but old repairs may contain
        # two rows for the same visible date. Keep the last database row.
        by_period = {item.period: item for item in points}
        deduped = [by_period[key] for key in sorted(by_period)]
        if limit_per_commodity > 0:
            deduped = deduped[-limit_per_commodity:]
        if deduped:
            result[commodity] = deduped
    return result


def get_latest_worldbank_period(session: Session):
    grouped = list_worldbank_prices(session, limit_per_commodity=1)
    return max((points[-1].period for points in grouped.values()), default=None)

