"""Backfill the formal NASA POWER weather window and retire legacy anomalies.

This is intentionally a small, repeatable repair command rather than a one-off
SQL script.  The source-window replacement helper validates the complete batch,
writes a SHA-256 backup, and commits the delete/insert as one transaction.
Open-Meteo is not mixed into the NASA series; its legacy rows are only removed
from the formal query range and may be re-imported separately as validation
records when that workflow is enabled.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from server.dashboard_data import DashboardDataService
from server.data_import import ImportStats, replace_records


DEFAULT_START = datetime(1991, 1, 1)


def _stats_line(label: str, stats: ImportStats) -> str:
    return (
        f"{label}: total={stats.total} inserted={stats.inserted} "
        f"updated={stats.updated} unchanged={stats.unchanged} deleted={stats.deleted}"
    )


def repair_weather(*, start: datetime = DEFAULT_START, end: datetime | None = None, dry_run: bool = False) -> dict[str, object]:
    requested_end = end or datetime.now(timezone.utc).replace(tzinfo=None)
    if requested_end < start:
        raise ValueError("气象替换窗口 end 不能早于 start")

    service = DashboardDataService(allowed_sources={"nasa_power"})
    all_records: list[dict[str, object]] = []
    warnings: dict[str, str | None] = {}
    for commodity in ("corn", "soybean"):
        records, warning = service._fetch_nasa_power(commodity, start, requested_end)
        if not records:
            raise RuntimeError(f"NASA POWER 未返回 {commodity} 有效日度记录：{warning or 'unknown'}")
        all_records.extend(records)
        warnings[commodity] = warning

    latest = max(record["period"] for record in all_records)
    if not isinstance(latest, datetime):
        raise RuntimeError("NASA POWER 返回记录缺少有效 period")
    window_end = max(requested_end, latest)
    backup_dir = PROJECT_ROOT / "tmp" / "repair_backups"
    nasa_backup = backup_dir / "nasa_power_weather_legacy_and_window.json"
    open_backup = backup_dir / "open_meteo_weather_anomaly_legacy.json"
    weather_metrics = {"weather_temperature", "weather_precipitation", "weather_anomaly"}

    nasa_stats = replace_records(
        all_records,
        source="nasa_power",
        commodities={"corn", "soybean"},
        metrics=weather_metrics,
        start=start,
        end=window_end,
        dry_run=dry_run,
        backup_path=nasa_backup,
    )
    # Open-Meteo remains an independent validation source.  Remove only its
    # obsolete weather_anomaly metric; no NASA values are copied into it.
    open_stats = replace_records(
        [],
        source="open_meteo",
        commodities={"corn", "soybean"},
        metrics={"weather_anomaly"},
        start=start,
        end=window_end,
        dry_run=dry_run,
        backup_path=open_backup,
    )
    return {
        "requestedEnd": requested_end.isoformat(),
        "latestAvailableDate": latest.isoformat(),
        "recordCount": len(all_records),
        "warnings": warnings,
        "nasa": nasa_stats,
        "openMeteo": open_stats,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="回填 NASA POWER 原始气象指标并清理旧 weather_anomaly")
    parser.add_argument("--start", default=DEFAULT_START.date().isoformat(), help="窗口起点 YYYY-MM-DD")
    parser.add_argument("--end", help="窗口终点 YYYY-MM-DD；默认当前时间")
    parser.add_argument("--dry-run", action="store_true", help="只做预检和计数，不写入")
    args = parser.parse_args()
    start = datetime.fromisoformat(args.start)
    end = datetime.fromisoformat(args.end) if args.end else None
    result = repair_weather(start=start, end=end, dry_run=args.dry_run)
    mode = "预检" if args.dry_run else "替换"
    print(f"{mode}完成：记录 {result['recordCount']}，最新可得日 {result['latestAvailableDate']}")
    print(_stats_line("NASA", result["nasa"]))
    print(_stats_line("Open-Meteo legacy", result["openMeteo"]))
    print(f"warnings={result['warnings']}")
    for key in ("nasa", "openMeteo"):
        stats = result[key]
        if stats.backup_path:
            print(f"{key} backup={stats.backup_path} sha256={stats.backup_sha256}")


if __name__ == "__main__":
    main()
