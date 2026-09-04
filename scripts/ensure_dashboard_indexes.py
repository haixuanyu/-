"""Create the read index used by dashboard chart queries.

The dashboard reads the same material-record dimensions on every filter
change.  Keeping this migration idempotent makes it safe to run after a
database restore or during a deployment without touching existing rows.
"""

from __future__ import annotations

import os
import json
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text


INDEX_NAME = "idx_dashboard_lookup"


def _database_engine():
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL 未配置，无法创建 dashboard 索引")
    return create_engine(database_url, pool_pre_ping=True)


def ensure_dashboard_index() -> bool:
    engine = _database_engine()
    try:
        indexes = inspect(engine).get_indexes("material_records")
        if any(index.get("name") == INDEX_NAME for index in indexes):
            return False
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE INDEX idx_dashboard_lookup "
                "ON material_records (sub_category, metric_type, period)"
            ))
        return True
    finally:
        engine.dispose()


def explain_dashboard_index() -> dict:
    """Run the deployed dashboard predicate and report the chosen index."""
    engine = _database_engine()
    statement = text(
        "EXPLAIN SELECT record_id FROM material_records "
        "WHERE sub_category = :commodity AND metric_type = :metric "
        "AND period >= :start_at AND period <= :end_at "
        "ORDER BY period ASC"
    )
    try:
        with engine.connect() as connection:
            rows = [dict(row) for row in connection.execute(statement, {
                "commodity": "corn",
                "metric": "price",
                "start_at": "2025-01-01",
                "end_at": "2025-12-31",
            }).mappings()]
        selected_keys = {
            str(row.get("key") or row.get("KEY") or "")
            for row in rows
        }
        plan_text = json.dumps(rows, ensure_ascii=False, default=str).lower()
        used = INDEX_NAME in selected_keys or (
            INDEX_NAME.lower() in plan_text
            and any(token in plan_text for token in ("using index", "index scan", "search"))
        )
        return {"index": INDEX_NAME, "used": used, "plan": rows}
    finally:
        engine.dispose()


if __name__ == "__main__":
    created = ensure_dashboard_index()
    verification = explain_dashboard_index()
    print(json.dumps({
        "migration": "created" if created else "already-present",
        "verification": verification,
    }, ensure_ascii=False, default=str))
    if not verification["used"]:
        raise SystemExit("EXPLAIN 未命中 idx_dashboard_lookup")
