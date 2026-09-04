"""Import release-pinned UN/LOCODE city and transport locations.

The importer keeps UN/LOCODE as a location reference, not as an implicit
trade-to-city mapping.  A separate ``trade_location_provenance`` import is
required before a city/port can be used as a trade-route endpoint.

Examples::

    python -m server.unlocode_sync --country CN --release 2025-1
    python -m server.unlocode_sync --country CN --release 2025-1 --dry-run
    python -m server.unlocode_sync --file datasources/CN.csv --country CN
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import quote

import httpx
from sqlmodel import Session, select

try:
    from server.material_store import UNLocodeLocation, get_engine, get_session
    from server.map_data import ensure_map_schema
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import UNLocodeLocation, get_engine, get_session
    from map_data import ensure_map_schema


UNLOCODE_API_TEMPLATE = (
    "https://opensource.unicc.org/api/v4/projects/"
    "un%2Funece%2Funcefact%2Fvocab-locode/repository/files/"
    "locodes%2F{country}.csv/raw?ref={release}"
)

# ISO 3166-2 subdivision codes used by the Chinese UN/LOCODE release.  The
# names are presentation metadata; the official subdivision code remains the
# stable key used for filtering and audit.
CN_SUBDIVISION_NAMES = {
    "BJ": "北京市", "TJ": "天津市", "HE": "河北省", "SX": "山西省",
    "NM": "内蒙古自治区", "LN": "辽宁省", "JL": "吉林省", "HL": "黑龙江省",
    "SH": "上海市", "JS": "江苏省", "ZJ": "浙江省", "AH": "安徽省",
    "FJ": "福建省", "JX": "江西省", "SD": "山东省", "HA": "河南省",
    "HB": "湖北省", "HN": "湖南省", "GD": "广东省", "GX": "广西壮族自治区",
    "HI": "海南省", "CQ": "重庆市", "SC": "四川省", "GZ": "贵州省",
    "YN": "云南省", "XZ": "西藏自治区", "SN": "陕西省", "GS": "甘肃省",
    "QH": "青海省", "NX": "宁夏回族自治区", "XJ": "新疆维吾尔自治区",
    "HK": "中国香港", "MO": "中国澳门", "TW": "中国台湾",
}

_COORDINATE_RE = re.compile(
    r"^\s*(\d{2})(\d{2})([NS])\s+(\d{3})(\d{2})([EW])\s*$",
    re.IGNORECASE,
)
_DECIMAL_COORDINATE_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*[,; ]\s*([+-]?\d+(?:\.\d+)?)\s*$"
)


class UNLocodeSyncError(ValueError):
    """Raised when an UN/LOCODE payload cannot be imported safely."""


def _same_snapshot_value(current: Any, incoming: Any) -> bool:
    """Compare persisted values without churning on MySQL FLOAT rounding."""
    if current is incoming:
        return True
    if current is None or incoming is None:
        return current is incoming
    if isinstance(current, float) or isinstance(incoming, float):
        try:
            # Some existing deployments created the columns as MySQL FLOAT
            # and retain four decimal places.  UN/LOCODE coordinates are
            # minute-resolution, so a 5e-4 degree comparison is below that
            # source precision while preventing perpetual refresh updates in
            # installations that previously rounded coordinates to 3 places.
            return math.isclose(float(current), float(incoming), rel_tol=0.0, abs_tol=5e-4)
        except (TypeError, ValueError):
            return False
    return current == incoming


def _text(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def parse_unlocode_coordinate(value: Any) -> tuple[float | None, float | None]:
    """Parse UN/LOCODE ``DDMMN DDDMME`` coordinates into lon/lat WGS84."""
    raw = _text(value)
    if not raw:
        return None, None
    match = _COORDINATE_RE.match(raw)
    if match:
        lat_deg, lat_min, lat_hemi, lon_deg, lon_min, lon_hemi = match.groups()
        lat = int(lat_deg) + int(lat_min) / 60
        lon = int(lon_deg) + int(lon_min) / 60
        if lat_hemi.upper() == "S":
            lat = -lat
        if lon_hemi.upper() == "W":
            lon = -lon
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return round(lon, 8), round(lat, 8)
        return None, None
    decimal = _DECIMAL_COORDINATE_RE.match(raw)
    if decimal:
        try:
            lat = float(decimal.group(1))
            lon = float(decimal.group(2))
        except (TypeError, ValueError):
            return None, None
        if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            return round(lon, 8), round(lat, 8)
    return None, None


def location_category(function: Any) -> str:
    """Choose a stable display category from the UN/LOCODE function flags."""
    flags = set(str(function or "").upper())
    if "1" in flags:
        return "port"
    if "4" in flags:
        return "airport"
    if "6" in flags:
        return "inland_terminal"
    if "2" in flags:
        return "rail"
    if "3" in flags:
        return "road"
    if "7" in flags:
        return "fixed_transport"
    if "B" in flags:
        return "border_crossing"
    return "city"


def _status_is_usable(status: Any) -> bool:
    # RQ/QQ/XX are request/unknown/deleted-style statuses in published
    # releases.  Other status tokens are retained for audit but still require
    # valid coordinates before a map endpoint can use them.
    return str(status or "").strip().upper() not in {"RQ", "QQ", "XX"}


def parse_unlocode_csv(
    payload: str | bytes,
    *,
    country_code: str,
    release: str,
    source_url: str,
    fetched_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Normalize one official country CSV into database-ready dictionaries."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8-sig", errors="replace")
    content_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    country = str(country_code or "").strip().upper()
    if len(country) != 2 or not country.isalpha():
        raise UNLocodeSyncError("country_code 必须是 ISO alpha-2 代码")
    now = fetched_at or datetime.now(timezone.utc).replace(tzinfo=None)
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    reader = csv.reader(io.StringIO(payload))
    for row_number, row in enumerate(reader, start=1):
        if len(row) < 12:
            continue
        row_country = (_text(row[1]) or country).upper()
        location_code = (_text(row[2]) or "").upper()
        # The first row is a country heading and rows with no three-letter
        # location code are aliases/comments, not locations.
        if row_country != country or len(location_code) != 3 or not location_code.isalnum():
            continue
        locode = f"{country}{location_code}"
        if locode in seen:
            raise UNLocodeSyncError(f"第 {row_number} 行 LOCODE 重复：{locode}")
        seen.add(locode)
        name = _text(row[3]) or location_code
        name_without_diacritics = _text(row[4])
        subdivision = _text(row[5])
        function = _text(row[6])
        status = _text(row[7])
        location_date = _text(row[8])
        iata = _text(row[9])
        coordinate_text = _text(row[10])
        longitude, latitude = parse_unlocode_coordinate(coordinate_text)
        is_usable = bool(
            longitude is not None
            and latitude is not None
            and _status_is_usable(status)
        )
        normalized.append({
            "locode": locode,
            "country_code": country,
            "location_code": location_code,
            "name": name,
            "name_without_diacritics": name_without_diacritics,
            "subdivision": subdivision,
            "function": function,
            "status": status,
            "location_date": location_date,
            "iata": iata,
            "coordinate_text": coordinate_text,
            "longitude": longitude,
            "latitude": latitude,
            "coordinate_system": "EPSG:4326",
            "is_usable": is_usable,
            "category": location_category(function),
            "source": "UN/LOCODE",
            "source_url": source_url,
            "release": release,
            "fetched_at": now,
            "content_hash": content_hash,
            "raw_payload": {
                "country": country,
                "location": location_code,
                "name": name,
                "nameWithoutDiacritics": name_without_diacritics,
                "subdivision": subdivision,
                "function": function,
                "status": status,
                "date": location_date,
                "iata": iata,
                "coordinates": coordinate_text,
                "provinceName": CN_SUBDIVISION_NAMES.get(subdivision or ""),
            },
        })
    if not normalized:
        raise UNLocodeSyncError(f"未解析到 {country} 的有效 UN/LOCODE 位置")
    return normalized


def fetch_unlocode_csv(
    *,
    country_code: str = "CN",
    release: str = "2025-1",
    url: str | None = None,
    timeout: float = 60,
) -> tuple[str, str]:
    """Fetch an official country CSV and return ``(text, source_url)``."""
    country = str(country_code or "").strip().upper()
    source_url = url or UNLOCODE_API_TEMPLATE.format(
        country=quote(country, safe=""),
        release=quote(str(release or "").strip(), safe=""),
    )
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=True) as client:
            response = client.get(source_url, headers={"Accept": "text/csv, text/plain;q=0.9"})
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise UNLocodeSyncError(f"UN/LOCODE 下载失败：{type(exc).__name__}") from exc
    return response.content.decode("utf-8-sig", errors="replace"), source_url


def upsert_unlocode_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    session_factory= get_session,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Idempotently upsert normalized rows into ``unlocode_locations``."""
    incoming = [dict(row) for row in rows]
    if not incoming:
        raise UNLocodeSyncError("没有可导入的 UN/LOCODE 行")
    locodes = [str(row.get("locode") or "").strip().upper() for row in incoming]
    if any(not code for code in locodes):
        raise UNLocodeSyncError("UN/LOCODE 行缺少 locode")
    if len(set(locodes)) != len(locodes):
        duplicates = sorted({code for code in locodes if locodes.count(code) > 1})
        raise UNLocodeSyncError(f"UN/LOCODE 行重复：{', '.join(duplicates[:20])}")
    with session_factory() as session:
        existing_rows = list(session.exec(select(UNLocodeLocation).where(UNLocodeLocation.locode.in_(locodes))).all())
        existing = {str(row.locode).upper(): row for row in existing_rows}
        fields = tuple(field for field in UNLocodeLocation.__table__.columns.keys() if field != "id")
        # ``fetched_at`` describes this retrieval, not the identity of the
        # published location snapshot.  Comparing it would turn every
        # scheduled refresh into a full UPDATE even when the release content
        # is byte-for-byte identical.
        semantic_fields = tuple(field for field in fields if field != "fetched_at")
        inserted = updated = unchanged = 0
        for row in incoming:
            code = str(row["locode"]).strip().upper()
            current = existing.get(code)
            values = {field: row.get(field) for field in fields}
            if current is None:
                session.add(UNLocodeLocation(**values))
                inserted += 1
                continue
            changed = any(
                not _same_snapshot_value(getattr(current, field, None), values.get(field))
                for field in semantic_fields
            )
            if not changed:
                unchanged += 1
                continue
            for field in fields:
                setattr(current, field, values.get(field))
            session.add(current)
            updated += 1
        if dry_run:
            session.rollback()
        else:
            session.commit()
    return {
        "total": len(incoming),
        "inserted": inserted,
        "updated": updated,
        "unchanged": unchanged,
        "coordinateCount": sum(1 for row in incoming if row.get("longitude") is not None and row.get("latitude") is not None),
        "usableCount": sum(1 for row in incoming if row.get("is_usable")),
        "dryRun": bool(dry_run),
    }


def sync_unlocode(
    *,
    country_code: str = "CN",
    release: str = "2025-1",
    file_path: Path | None = None,
    url: str | None = None,
    session_factory=get_session,
    dry_run: bool = False,
) -> dict[str, Any]:
    if file_path:
        path = file_path.expanduser().resolve()
        if not path.is_file():
            raise UNLocodeSyncError(f"找不到 UN/LOCODE 文件：{path}")
        payload = path.read_bytes()
        source_url = url or str(path)
    else:
        payload, source_url = fetch_unlocode_csv(country_code=country_code, release=release, url=url)
    fetched_at = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = parse_unlocode_csv(
        payload,
        country_code=country_code,
        release=release,
        source_url=source_url,
        fetched_at=fetched_at,
    )
    stats = upsert_unlocode_rows(rows, session_factory=session_factory, dry_run=dry_run)
    return {
        "country": str(country_code).strip().upper(),
        "release": release,
        "sourceUrl": source_url,
        "fetchedAt": fetched_at.isoformat() + "Z",
        **stats,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导入官方 UN/LOCODE 城市/口岸位置主数据")
    parser.add_argument("--country", default="CN", help="ISO alpha-2 国家代码，默认 CN")
    parser.add_argument("--release", default="2025-1", help="UN/LOCODE 发行版，默认 2025-1")
    parser.add_argument("--file", type=Path, help="本地 CSV；不提供时从官方 GitLab API 下载")
    parser.add_argument("--url", help="自定义下载地址（只读 GET）")
    parser.add_argument("--dry-run", action="store_true", help="只解析/校验并统计，不写入数据库")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        ensure_map_schema(get_engine())
        result = sync_unlocode(
            country_code=args.country,
            release=args.release,
            file_path=args.file,
            url=args.url,
            dry_run=args.dry_run,
        )
    except (UNLocodeSyncError, OSError, ValueError) as exc:
        raise SystemExit(f"UN/LOCODE 导入失败：{exc}") from None
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


__all__ = [
    "CN_SUBDIVISION_NAMES",
    "UNLOCODE_API_TEMPLATE",
    "UNLocodeSyncError",
    "fetch_unlocode_csv",
    "location_category",
    "parse_unlocode_coordinate",
    "parse_unlocode_csv",
    "sync_unlocode",
    "upsert_unlocode_rows",
]


if __name__ == "__main__":
    raise SystemExit(main())
