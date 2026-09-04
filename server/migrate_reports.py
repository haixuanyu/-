"""Safely load the material-map-2 report tables into the configured MySQL DB."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQL_ROOT = PROJECT_ROOT / "SQL" / "reports"
SQL_FILES = (
    "eia_meteo.sql",
    "gdacs_data.sql",
    "fao_food_price_indices.sql",
    "EPU.sql",
    "fact_shipping_indices.sql",
    "gscpi.sql",
    "fact_bdi.sql",
    "generated_reports.sql",
)
TARGET_TABLES = (
    "eia_data",
    "openmeteo_land_fcst",
    "openmeteo_land_obs",
    "openmeteo_marine_fcst",
    "openmeteo_marine_obs",
    "fact_gdacs_disasters",
    "fao_food_price_indices",
    "fact_epu",
    "fact_shipping_indices",
    "fact_gscpi",
    "fact_bdi",
    "generated_reports",
)


def _safe_identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"不安全的数据库标识符：{value!r}")
    return value


def _sanitized_dump(source: Path, destination: Path) -> None:
    with source.open("r", encoding="utf-8", errors="strict") as reader, destination.open(
        "w", encoding="utf-8", newline="\n"
    ) as writer:
        for line in reader:
            stripped = line.lstrip().upper()
            if stripped.startswith("CREATE DATABASE") or stripped.startswith("USE "):
                continue
            writer.write(line)


def _mysql_command(database_url: str) -> tuple[list[str], dict[str, str]]:
    url = make_url(database_url)
    if not url.drivername.startswith("mysql") or not url.database:
        raise ValueError("DATABASE_URL 必须指向一个明确的 MySQL 数据库")
    executable = shutil.which("mysql")
    if not executable:
        raise RuntimeError("未找到 mysql 客户端，无法安全导入大体积 SQL dump")

    command = [
        executable,
        "--default-character-set=utf8mb4",
        "--binary-mode=1",
        "--host",
        url.host or "127.0.0.1",
        "--port",
        str(url.port or 3306),
        "--user",
        url.username or "root",
        "--database",
        _safe_identifier(url.database),
    ]
    env = os.environ.copy()
    if url.password:
        env["MYSQL_PWD"] = url.password
    return command, env


def backup_existing_tables(database_url: str) -> list[tuple[str, str]]:
    engine = create_engine(database_url, pool_pre_ping=True)
    existing = set(inspect(engine).get_table_names())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    renamed: list[tuple[str, str]] = []
    with engine.begin() as connection:
        for table in TARGET_TABLES:
            if table not in existing:
                continue
            backup = _safe_identifier(f"backup_{table}_{stamp}")
            connection.execute(text(f"RENAME TABLE `{table}` TO `{backup}`"))
            renamed.append((table, backup))
    engine.dispose()
    return renamed


def verify_tables(database_url: str) -> dict[str, int]:
    engine = create_engine(database_url, pool_pre_ping=True)
    counts: dict[str, int] = {}
    with engine.connect() as connection:
        for table in TARGET_TABLES:
            counts[table] = int(connection.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar_one())
    engine.dispose()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="执行迁移；省略时只显示迁移范围")
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("未配置 DATABASE_URL")

    missing = [name for name in SQL_FILES if not (SQL_ROOT / name).is_file()]
    if missing:
        raise FileNotFoundError(f"缺少报告 SQL 文件：{', '.join(missing)}")

    print("将迁移报告表：" + ", ".join(TARGET_TABLES))
    print("material_records 不在迁移范围内。")
    if not args.yes:
        print("这是预检；确认后使用 --yes 执行。")
        return 0

    renamed = backup_existing_tables(database_url)
    for original, backup in renamed:
        print(f"已备份 {original} -> {backup}")

    command, env = _mysql_command(database_url)
    with tempfile.TemporaryDirectory(prefix="material-map-reports-") as temp_dir:
        for filename in SQL_FILES:
            source = SQL_ROOT / filename
            sanitized = Path(temp_dir) / filename
            _sanitized_dump(source, sanitized)
            print(f"正在导入 {filename} ...")
            with sanitized.open("rb") as input_file:
                subprocess.run(command, stdin=input_file, env=env, check=True)

    for table, count in verify_tables(database_url).items():
        print(f"{table}: {count} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
