"""Small, idempotent schema checks for the report store."""

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


def ensure_generated_report_schema(engine: Engine) -> None:
    """Add report columns introduced after the initial SQL dump.

    The project intentionally does not require a migration framework for this
    one small compatibility change.  The check is safe to run on every
    startup and also works when more than one worker starts at the same time.
    """

    inspector = inspect(engine)
    if "generated_reports" not in inspector.get_table_names():
        raise RuntimeError(
            "缺少 generated_reports 表，请先运行 python -m server.migrate_reports --yes"
        )

    columns = {
        column["name"]
        for column in inspector.get_columns("generated_reports")
    }
    if "source_revision" in columns:
        return

    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE `generated_reports` "
                    "ADD COLUMN `source_revision` VARCHAR(64) NULL"
                )
            )
    except Exception:
        # Another worker may have added the column between inspect() and the
        # ALTER TABLE.  Re-check before surfacing a real schema failure.
        columns = {
            column["name"]
            for column in inspect(engine).get_columns("generated_reports")
        }
        if "source_revision" not in columns:
            raise
