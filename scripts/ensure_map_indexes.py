"""Create the additive warehouse schema and indexes used by map snapshots."""

from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text

from server.map_data import ensure_map_schema


INDEXES = {
    "idx_material_map_metric_period_region": (
        "material_records",
        "CREATE INDEX idx_material_map_metric_period_region "
        "ON material_records (sub_category, metric_type, period, region)",
    ),
    "idx_gdacs_map_window": (
        "fact_gdacs_disasters",
        "CREATE INDEX idx_gdacs_map_window "
        "ON fact_gdacs_disasters (fromdate, todate, alertlevel)",
    ),
}


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL 未配置，无法创建地图索引")
    engine = create_engine(database_url, pool_pre_ping=True)
    created: list[str] = []
    try:
        ensure_map_schema(engine)
        existing_indexes = {
            name: {index.get("name") for index in inspect(engine).get_indexes(table)}
            for name, (table, _statement) in INDEXES.items()
        }
        with engine.begin() as connection:
            for name, (table, statement) in INDEXES.items():
                if name in existing_indexes[name]:
                    continue
                try:
                    connection.execute(text(statement))
                    created.append(name)
                except Exception as exc:
                    if "duplicate" not in str(exc).lower() and "exists" not in str(exc).lower():
                        raise
    finally:
        engine.dispose()
    print(json.dumps({"created": created, "indexes": list(INDEXES)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
