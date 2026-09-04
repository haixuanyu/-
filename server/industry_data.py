"""Query service for source-linked industrial and mining locations."""

from __future__ import annotations

import heapq
import math
import re
from dataclasses import dataclass
import unicodedata
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from threading import RLock
from time import monotonic
from typing import Any, Optional

from sqlalchemy import Double, Index, JSON, Text, UniqueConstraint, func, inspect, literal, or_, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Field, Session, SQLModel, select

try:
    from server.material_store import get_engine, get_session
    from server.map_data import COUNTRY_CODE_ALIASES, COUNTRY_NAME_ALIASES, ISO3_TO_M49, _trade_country_code
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import get_engine, get_session
    from map_data import COUNTRY_CODE_ALIASES, COUNTRY_NAME_ALIASES, ISO3_TO_M49, _trade_country_code


INDUSTRY_LOCATION_TOP_PERCENT = 0.1
INDUSTRY_OVERVIEW_LIMIT = 600
INDUSTRY_VIEWPORT_LIMIT = 800
INDUSTRY_SAMPLE_CACHE_TTL_SECONDS = 90
INDUSTRY_SAMPLE_MODES = frozenset({"overview", "viewport"})
INDUSTRY_LOCATION_GROUPS = frozenset({"mineral", "port"})
MINING_LOCATION_TYPES = frozenset({"mine", "mine_area", "mining", "mining_area", "矿区", "矿山"})
INDUSTRY_SAMPLE_TYPE_ORDER = ("mine", "mine_area", "port")
INDUSTRY_MINE_COLOR = "#b388ff"
INDUSTRY_MINE_AREA_COLOR = "#9c6ade"
INDUSTRY_PORT_COLOR = "#5cc8ff"
INDUSTRY_CAPACITY_FIELDS = (
    "capacity",
    "capacity_value",
    "capacity_mt",
    "capacity_tons",
    "production_capacity",
    "annual_capacity",
    "production",
    "annual_production",
    "output",
    "annual_output",
    "throughput",
    "tonnage",
    "annual_tonnage",
    "reserves",
    "reserve",
    "resource_tonnage",
    "resource",
    "volume",
)
INDUSTRY_CAPACITY_KEY_PATTERN = re.compile(
    r"capacity|production|output|throughput|tonnage|reserve|resource|volume",
    re.IGNORECASE,
)
INDUSTRY_AREA_KEY_PATTERN = re.compile(r"area|surface|hectare|acre|sq.?_?km", re.IGNORECASE)
INDUSTRY_NON_CAPACITY_KEY_PATTERN = re.compile(
    r"(?:^|[_\s-])(start|end|year|date|status|score|size|rank|latitude|longitude|lon|lat|id|code|count|percent|ratio)(?:$|[_\s-])",
    re.IGNORECASE,
)
PRODUCTION_SIZE_RANK = {
    "large": 4,
    "l": 4,
    "y": 3,
    "medium": 3,
    "m": 3,
    "small": 2,
    "s": 2,
    "n": 1,
    "no": 1,
    "unknown": 0,
    "u": 0,
}
ACTIVITY_STATUS_RANK = {
    "producer": 4,
    "producing": 4,
    "active": 3,
    "operating": 3,
    "past producer": 2,
    "closed": 1,
    "exploration": 1,
    "prospect": 1,
    "occurrence": 0,
    "unknown": 0,
}


class IndustryLocation(SQLModel, table=True):
    """One geocoded mine, mining area or port from an external source."""

    __tablename__ = "industry_locations"
    __table_args__ = (
        UniqueConstraint("location_id", name="uq_industry_locations_location_id"),
        Index("idx_industry_location_type", "location_type"),
        Index("idx_industry_location_country", "country"),
        Index("idx_industry_location_source", "source"),
        Index("idx_industry_location_mappable", "is_mappable"),
        Index(
            "idx_industry_location_sampling",
            "is_mappable",
            "location_type",
            "country",
            "longitude",
            "latitude",
        ),
        Index(
            "idx_industry_location_bbox",
            "is_mappable",
            "latitude",
            "longitude",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    location_id: str = Field(index=True, max_length=80)
    location_name: str = Field(max_length=255)
    location_type: str = Field(index=True, max_length=40)
    commodity: Optional[str] = Field(default=None, sa_type=Text)
    country: Optional[str] = Field(default=None, index=True, max_length=120)
    latitude: Optional[float] = Field(default=None, sa_type=Double)
    longitude: Optional[float] = Field(default=None, sa_type=Double)
    source: str = Field(index=True, max_length=120)
    source_detail: Optional[str] = Field(default=None, max_length=500)
    raw_id: Optional[str] = Field(default=None, max_length=120)
    raw_properties: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    coordinate_status: str = Field(default="valid", index=True, max_length=32)
    is_mappable: bool = Field(default=True, index=True)
    source_file: Optional[str] = Field(default=None, max_length=512)
    source_created_at: Optional[datetime] = None
    source_updated_at: Optional[datetime] = None
    ingested_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


@dataclass(frozen=True, slots=True)
class _IndustrySamplingRecord:
    """Compact scalar projection used by the interactive map sampler.

    The map never needs ``raw_properties`` for its overview/viewport pass.
    Keeping this projection separate from the ORM object avoids materializing
    hundreds of thousands of JSON documents just to choose representative
    coordinates.
    """

    id: int | None
    location_id: str
    location_name: str
    location_type: str
    commodity: str | None
    country: str | None
    latitude: float | None
    longitude: float | None
    source: str
    source_detail: str | None
    raw_id: str | None
    coordinate_status: str
    is_mappable: bool
    source_file: str | None
    updated_at: datetime | None


@dataclass(slots=True)
class _IndustrySampleGroup:
    representative: _IndustrySamplingRecord
    type_key: str
    country_key: str
    longitude: float
    latitude: float
    represented_count: int = 0
    source_record_ids: list[str] | None = None
    type_keys: set[str] | None = None

    def __post_init__(self):
        if self.source_record_ids is None:
            self.source_record_ids = []
        if self.type_keys is None:
            self.type_keys = {self.type_key}


@dataclass(frozen=True, slots=True)
class _IndustrySamplingCacheEntry:
    stored_at: float
    records: tuple[_IndustrySamplingRecord, ...]


@dataclass(frozen=True, slots=True)
class _IndustrySamplingCandidate:
    representative: _IndustrySamplingRecord
    type_key: str
    country_key: str
    grid_x: int
    grid_y: int


@dataclass(frozen=True, slots=True)
class _IndustrySqlSamplingCacheEntry:
    stored_at: float
    candidates: tuple[_IndustrySamplingCandidate, ...]
    total_count: int


def ensure_industry_schema(engine: Engine | None = None) -> bool:
    """Create only the additive industry-location table, if needed."""

    target = engine or get_engine()
    existed = bool(inspect(target).has_table(IndustryLocation.__tablename__))
    IndustryLocation.__table__.create(bind=target, checkfirst=True)
    # ``create(checkfirst=True)`` also upgrades an already-existing additive
    # table with the composite indexes used by the map sampling path.
    for index in IndustryLocation.__table__.indexes:
        try:
            index.create(bind=target, checkfirst=True)
        except OperationalError as exc:
            # MySQL can report an existing index after another worker created
            # it between SQLAlchemy's inspector check and CREATE INDEX.
            message = str(exc).casefold()
            if "duplicate key name" not in message and "already exists" not in message:
                raise
    return existed


def _scalar(value):
    if isinstance(value, tuple):
        return value[0]
    try:
        return value[0]
    except (TypeError, KeyError):
        return value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _normalize_property_key(value: Any) -> str:
    text = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(value or "").strip().casefold())
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", text)
    return text.strip("_")


def _normalize_location_group(value: Any) -> str | None:
    token = str(value or "").strip().casefold()
    if not token:
        return None
    if token not in INDUSTRY_LOCATION_GROUPS:
        raise ValueError("locationGroup must be mineral or port")
    return token


def _industry_layer_id_for_group(location_group: str | None) -> str:
    return {
        "mineral": "mineral-location",
        "port": "port-location",
    }.get(location_group, "industry-location")


def _industry_sample_type_key(value: Any) -> str:
    """Collapse source-native type spellings into map sampling strata."""

    token = _normalize_property_key(value)
    compact = token.replace("_", "")
    if (
        token == "port"
        or "port" in token
        or "harbor" in token
        or "terminal" in token
        or "港口" in token
        or "口岸" in token
    ):
        return "port"
    if (
        token in {"mine_area", "mining_area", "矿区"}
        or compact in {"minearea", "miningarea"}
        or "quarry" in token
        or "矿区" in token
    ):
        return "mine_area"
    if token in MINING_LOCATION_TYPES or "mine" in token or "mining" in token or "矿山" in token:
        return "mine"
    return token or "other"


def _raw_property(raw_properties: Any, keys: tuple[str, ...] | list[str]) -> Any:
    if not isinstance(raw_properties, dict):
        return None
    wanted = [_normalize_property_key(key) for key in keys]
    for wanted_key in wanted:
        for key, value in raw_properties.items():
            if _normalize_property_key(key) == wanted_key:
                return value
    return None


def _parse_capacity(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        numeric = float(value)
        return numeric if math.isfinite(numeric) and numeric >= 0 else None
    text = str(value).strip().replace(",", "")
    if not text or re.fullmatch(r"(?:n/?a|na|null|none|unknown)", text, re.IGNORECASE):
        return None
    match = re.search(
        r"([-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*"
        r"(billion|bn|million|mn|thousand|kt|mt|kg|tonnes?|tons?|t|lb)?",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    numeric = float(match.group(1))
    if not math.isfinite(numeric) or numeric < 0:
        return None
    unit = (match.group(2) or "").casefold()
    if unit in {"billion", "bn"}:
        return numeric * 1e9
    if unit in {"million", "mn", "mt"}:
        return numeric * 1e6
    if unit in {"thousand", "kt"}:
        return numeric * 1e3
    if unit == "kg":
        return numeric / 1000
    if unit == "lb":
        return numeric * 0.000453592
    return numeric


def _rank_text(value: Any, ranking: dict[str, int]) -> int:
    normalized = re.sub(r"[_-]+", " ", str(value or "").strip().casefold())
    normalized = re.sub(r"\s+", " ", normalized)
    if not normalized:
        return 0
    if normalized in ranking:
        return ranking[normalized]
    return max((rank for label, rank in ranking.items() if label in normalized), default=0)


def _is_mining_type(value: Any) -> bool:
    normalized = _normalize_property_key(value)
    return normalized in MINING_LOCATION_TYPES or "mine" in normalized or "mining" in normalized


def _industry_capacity_score(row: IndustryLocation) -> tuple[int, float]:
    raw_properties = row.raw_properties if isinstance(row.raw_properties, dict) else {}
    for field in INDUSTRY_CAPACITY_FIELDS:
        numeric = _parse_capacity(_raw_property(raw_properties, [field]))
        if numeric is not None:
            return 3, numeric

    numeric_properties = []
    area_properties = []
    for key, value in raw_properties.items():
        normalized_key = _normalize_property_key(key)
        numeric = _parse_capacity(value)
        if numeric is None:
            continue
        if (
            INDUSTRY_CAPACITY_KEY_PATTERN.search(normalized_key)
            and not INDUSTRY_NON_CAPACITY_KEY_PATTERN.search(normalized_key)
        ):
            numeric_properties.append(numeric)
        elif (
            INDUSTRY_AREA_KEY_PATTERN.search(normalized_key)
            and not INDUSTRY_NON_CAPACITY_KEY_PATTERN.search(normalized_key)
        ):
            area_properties.append(numeric)
    if numeric_properties:
        return 3, max(numeric_properties)
    if area_properties:
        return 2, max(area_properties)

    production_size = _rank_text(
        _raw_property(raw_properties, ["prod_size", "production_size", "production_scale", "mine_size"]),
        PRODUCTION_SIZE_RANK,
    )
    activity_status = _rank_text(
        _raw_property(raw_properties, ["activity_status", "dev_stat", "development_status", "status"]),
        ACTIVITY_STATUS_RANK,
    )
    return 1, float(activity_status * 100 + production_size)


@lru_cache(maxsize=2048)
def _industry_country_key(country: Any) -> str:
    """Return one stable key for codes, names and source-native aliases.

    MRDS rows are not consistent: the same country can arrive as an alpha-2
    code (``US``), a M49 code (``840``), or several English source labels
    (``United States`` / ``United States of America``).  Grouping the raw
    column directly makes the 10% rule run once per spelling and causes the
    displayed set to be biased.  The map service already owns the project's
    country aliases, so use those mappings here as the single grouping key.
    """
    raw = str(country or "").strip()
    if not raw:
        return ""

    # Match map_data's case-insensitive aliases while also making accented
    # names and curly apostrophes equivalent to their source variants.
    token = unicodedata.normalize("NFKD", raw)
    token = "".join(character for character in token if not unicodedata.combining(character))
    token = token.replace("’", "'").replace("`", "'")
    token = re.sub(r"\s+", " ", token).strip().casefold()
    upper = token.upper()
    mapped = None
    for alias_map in (COUNTRY_CODE_ALIASES, COUNTRY_NAME_ALIASES, ISO3_TO_M49):
        mapped = alias_map.get(upper)
        if mapped:
            break
        # The source may use an accented name while the shared alias table is
        # ASCII-normalized.  Keep the lookup small and deterministic; these
        # maps are module constants, not database-sized collections.
        mapped = next(
            (value for alias, value in alias_map.items() if _country_token(alias) == token),
            None,
        )
        if mapped:
            break
    if mapped:
        return str(_trade_country_code(mapped) or mapped).strip().casefold().zfill(3)

    if raw.endswith(".0") and raw[:-2].isdigit():
        raw = raw[:-2]
    if raw.isdigit():
        return raw.zfill(3).casefold()
    return token


def _country_token(value: Any) -> str:
    token = unicodedata.normalize("NFKD", str(value or "").strip())
    token = "".join(character for character in token if not unicodedata.combining(character))
    token = token.replace("’", "'").replace("`", "'")
    return re.sub(r"\s+", " ", token).strip().casefold()


def _industry_priority(row: IndustryLocation, sequence: int) -> tuple[int, float, int, int]:
    evidence_rank, value = _industry_capacity_score(row)
    row_id = int(row.id) if row.id is not None else sequence
    # Lower primary keys win ties, while the negative values make the tuple
    # usable as a min-heap whose root is the weakest retained candidate.
    return evidence_rank, value, -row_id, -sequence


def _industry_priority_from_values(
    capacity: Any,
    area: Any,
    activity_status: Any,
    production_size: Any,
    row_id: Any,
    sequence: int,
) -> tuple[int, float, int, int]:
    capacity_value = _parse_capacity(capacity)
    if capacity_value is not None:
        evidence_rank, value = 3, capacity_value
    else:
        area_value = _parse_capacity(area)
        if area_value is not None:
            evidence_rank, value = 2, area_value
        else:
            activity_score = _rank_text(activity_status, ACTIVITY_STATUS_RANK)
            size_score = _rank_text(production_size, PRODUCTION_SIZE_RANK)
            evidence_rank, value = 1, float(activity_score * 100 + size_score)
    numeric_id = int(row_id) if row_id is not None else sequence
    return evidence_rank, value, -numeric_id, -sequence


def _top_mining_rows_python(session: Session, filters: list, ratio: float) -> list[IndustryLocation]:
    mining_filter = func.lower(IndustryLocation.location_type).in_(MINING_LOCATION_TYPES)
    country_counts = session.exec(
        select(IndustryLocation.country, func.count(IndustryLocation.id))
        .where(*filters, mining_filter)
        .group_by(IndustryLocation.country)
    ).all()
    country_totals: dict[str, int] = {}
    for country, count in country_counts:
        numeric_count = int(count or 0)
        if numeric_count <= 0:
            continue
        country_key = _industry_country_key(country)
        country_totals[country_key] = country_totals.get(country_key, 0) + numeric_count
    keep_by_country = {
        country_key: max(1, math.ceil(count * ratio))
        for country_key, count in country_totals.items()
    }
    if not keep_by_country:
        return []

    heaps: dict[str, list[tuple[int, float, int, int, IndustryLocation]]] = {}
    statement = (
        select(IndustryLocation)
        .where(*filters, mining_filter)
        .order_by(IndustryLocation.id)
        .execution_options(stream_results=True, yield_per=2000)
    )
    result = session.exec(statement)
    for sequence, row in enumerate(result.yield_per(2000)):
        country_key = _industry_country_key(row.country)
        keep_count = keep_by_country.get(country_key)
        if not keep_count:
            continue
        priority = _industry_priority(row, sequence)
        entry = (*priority, row)
        heap = heaps.setdefault(country_key, [])
        if len(heap) < keep_count:
            heapq.heappush(heap, entry)
        elif entry[:4] > heap[0][:4]:
            heapq.heapreplace(heap, entry)

    selected = [entry[-1] for heap in heaps.values() for entry in heap]
    selected.sort(key=lambda row: row.id if row.id is not None else 0)
    return selected


def _mysql_json_text(column, keys: tuple[str, ...] | list[str]):
    values = [func.json_unquote(func.json_extract(column, f"$.{key}")) for key in keys]
    return func.lower(func.coalesce(*values, literal("")))


def _mysql_json_value_present(column, keys: tuple[str, ...] | list[str]):
    return func.json_contains_path(
        column,
        literal("one"),
        *[literal(f"$.{key}") for key in keys],
    ) == 1


def _top_mining_rows_mysql(session: Session, filters: list, ratio: float) -> list[IndustryLocation]:
    """Rank all MySQL country partitions without downloading the full JSON table.

    The table contains hundreds of thousands of rows and the source stores
    ranking evidence inside JSON. A per-country ``ORDER BY`` repeats the JSON
    extraction for every partition. Instead, fetch only the compact scalar
    evidence columns once, keep the requested top rows in Python heaps, then
    fetch full ORM rows for the small selected set. This also lets the Python
    canonical country key merge code/name variants before rounding 10%.
    """

    raw_column = IndustryLocation.raw_properties
    sql_capacity_fields = [
        "capacity",
        "capacity_value",
        "capacity_mt",
        "capacity_tons",
        "production_capacity",
        "annual_capacity",
        "production",
        "annual_production",
        "output",
        "annual_output",
        "throughput",
        "tonnage",
        "annual_tonnage",
        "reserves",
        "reserve",
        "resource_tonnage",
        "resource",
        "volume",
    ]
    sql_area_fields = ["surface_area_sq_km", "concession_area_sq_km", "area"]
    mining_filter = func.lower(IndustryLocation.location_type).in_(tuple(MINING_LOCATION_TYPES))
    capacity_present = int(_scalar(session.exec(
        select(func.count(IndustryLocation.id))
        .where(*filters, mining_filter, _mysql_json_value_present(raw_column, sql_capacity_fields))
    ).one()) or 0) > 0

    country_counts = session.exec(
        select(IndustryLocation.country, func.count(IndustryLocation.id))
        .where(*filters, mining_filter)
        .group_by(IndustryLocation.country)
    ).all()
    country_totals: dict[str, int] = {}
    for country, count in country_counts:
        numeric_count = int(count or 0)
        if numeric_count <= 0:
            continue
        country_key = _industry_country_key(country)
        country_totals[country_key] = country_totals.get(country_key, 0) + numeric_count
    keep_by_country = {
        country_key: max(1, math.ceil(count * ratio))
        for country_key, count in country_totals.items()
    }
    if not keep_by_country:
        return []

    # Coalesce aliases inside each evidence family in SQL, but score and keep
    # rows in Python so the backend and browser use exactly the same ramp.
    capacity_text = _mysql_json_text(raw_column, sql_capacity_fields) if capacity_present else literal("")
    area_text = _mysql_json_text(raw_column, sql_area_fields)
    activity_text = _mysql_json_text(raw_column, ["activity_status", "dev_stat", "development_status", "status"])
    size_text = _mysql_json_text(raw_column, ["prod_size", "production_size"])
    statement = select(
        IndustryLocation.id.label("row_id"),
        IndustryLocation.country.label("row_country"),
        capacity_text.label("capacity_value"),
        area_text.label("area_value"),
        activity_text.label("activity_status"),
        size_text.label("production_size"),
    ).where(*filters, mining_filter).order_by(IndustryLocation.id).execution_options(
        stream_results=True,
        yield_per=2000,
    )
    heaps: dict[str, list[tuple[int, float, int, int, int]]] = {}
    result = session.exec(statement)
    for sequence, row in enumerate(result.yield_per(2000)):
        row_data = row._mapping
        country_key = _industry_country_key(row_data["row_country"])
        keep_count = keep_by_country.get(country_key)
        if not keep_count:
            continue
        priority = _industry_priority_from_values(
            row_data["capacity_value"],
            row_data["area_value"],
            row_data["activity_status"],
            row_data["production_size"],
            row_data["row_id"],
            sequence,
        )
        entry = (*priority, int(row_data["row_id"]))
        heap = heaps.setdefault(country_key, [])
        if len(heap) < keep_count:
            heapq.heappush(heap, entry)
        elif entry[:4] > heap[0][:4]:
            heapq.heapreplace(heap, entry)

    selected_ids = [entry[-1] for heap in heaps.values() for entry in heap]
    if not selected_ids:
        return []

    # Top-percent responses deliberately omit rawProperties. Select only the
    # fields needed by that payload instead of materializing tens of thousands
    # of large JSON documents a second time.
    payload_fields = (
        "id",
        "location_id",
        "location_name",
        "location_type",
        "commodity",
        "country",
        "latitude",
        "longitude",
        "source",
        "source_detail",
        "raw_id",
        "coordinate_status",
        "is_mappable",
        "source_file",
        "source_created_at",
        "source_updated_at",
        "updated_at",
    )
    selected: list[IndustryLocation] = []
    for start in range(0, len(selected_ids), 20000):
        rows = session.exec(select(
            *(getattr(IndustryLocation, field) for field in payload_fields)
        ).where(IndustryLocation.id.in_(selected_ids[start:start + 20000]))).all()
        selected.extend(
            IndustryLocation(**{field: row._mapping[field] for field in payload_fields})
            for row in rows
        )
    selected.sort(key=lambda row: row.id if row.id is not None else 0)
    return selected


def _top_mining_rows(session: Session, filters: list, ratio: float) -> list[IndustryLocation]:
    dialect = str(session.get_bind().dialect.name).casefold()
    if dialect in {"mysql", "mariadb"}:
        return _top_mining_rows_mysql(session, filters, ratio)
    return _top_mining_rows_python(session, filters, ratio)


def _industry_location_color(location_type: Any) -> str:
    """Return a stable industrial palette that is disjoint from GDACS risk colors."""

    token = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", str(location_type or "").strip().casefold()).strip("_")
    compact = token.replace("_", "")
    if (
        token == "port"
        or "port" in token
        or "harbor" in token
        or "terminal" in token
        or "港口" in token
        or "口岸" in token
    ):
        return INDUSTRY_PORT_COLOR
    if (
        token in {"mine_area", "mining_area", "矿区"}
        or compact in {"minearea", "miningarea"}
        or "quarry" in token
        or "矿区" in token
    ):
        return INDUSTRY_MINE_AREA_COLOR
    return INDUSTRY_MINE_COLOR


def _payload(
    row: IndustryLocation | _IndustrySamplingRecord,
    *,
    include_raw_properties: bool = True,
    represented_count: int = 1,
    source_record_ids: list[str] | None = None,
) -> dict[str, Any]:
    color = _industry_location_color(row.location_type)
    location_id = str(row.location_id)
    represented_count = max(1, int(represented_count or 1))
    payload = {
        "id": location_id,
        "entityType": "industry-location",
        "recordId": location_id,
        "sourceRecordIds": source_record_ids or [location_id],
        "locationId": location_id,
        "name": row.location_name,
        "subtitle": " · ".join(item for item in [row.location_type, row.country] if item) or "工业地点",
        "locationType": row.location_type,
        "metric": row.location_type,
        "color": color,
        "commodity": row.commodity,
        "country": row.country,
        "countryKey": _industry_country_key(row.country) or None,
        "lat": row.latitude,
        "lon": row.longitude,
        "source": row.source,
        "sourceDetail": row.source_detail,
        "sourceUrl": row.source_detail if str(row.source_detail or "").startswith(("http://", "https://")) else None,
        "rawId": row.raw_id,
        "coordinateStatus": row.coordinate_status,
        "isMappable": bool(row.is_mappable),
        "sourceFile": row.source_file,
        "sourceCreatedAt": _iso(getattr(row, "source_created_at", None)),
        "sourceUpdatedAt": _iso(getattr(row, "source_updated_at", None)),
        "updatedAt": _iso(row.updated_at),
        "representedCount": represented_count,
        "sourceRecordCount": represented_count,
    }
    if include_raw_properties and hasattr(row, "raw_properties"):
        payload["rawProperties"] = row.raw_properties
    return payload


_INDUSTRY_SAMPLING_CACHE: dict[tuple[Any, ...], _IndustrySamplingCacheEntry] = {}
_INDUSTRY_SQL_SAMPLING_CACHE: dict[tuple[Any, ...], _IndustrySqlSamplingCacheEntry] = {}
_INDUSTRY_SAMPLING_CACHE_LOCK = RLock()


def _industry_sample_cache_key(
    *,
    session_factory: Callable[[], Session],
    commodity: str | None,
    country: str | None,
    location_type: str | None,
    location_group: str | None,
    include_unmappable: bool,
) -> tuple[Any, ...]:
    return (
        id(session_factory),
        str(commodity or "").strip().casefold(),
        str(country or "").strip().casefold(),
        str(location_type or "").strip().casefold(),
        str(location_group or "").strip().casefold(),
        bool(include_unmappable),
    )


def _sampling_record_from_row(row: Any) -> _IndustrySamplingRecord:
    if isinstance(row, tuple):
        # The sampling query deliberately uses ``tuples()``.  RowMapping
        # performs a dictionary lookup for every projected field and becomes
        # disproportionately expensive when the initial overview scans the
        # full industry table.
        return _IndustrySamplingRecord(
            id=int(row[0]) if row[0] is not None else None,
            location_id=str(row[1] or ""),
            location_name=str(row[2] or "未命名地点"),
            location_type=str(row[3] or "other"),
            commodity=row[4],
            country=row[5],
            latitude=float(row[6]) if row[6] is not None else None,
            longitude=float(row[7]) if row[7] is not None else None,
            source=str(row[8] or "未知来源"),
            source_detail=row[9] if len(row) > 9 else None,
            raw_id=row[10] if len(row) > 10 else None,
            coordinate_status=str(row[11] or "valid") if len(row) > 11 else "valid",
            is_mappable=True if len(row) <= 12 or row[12] is None else bool(row[12]),
            source_file=row[13] if len(row) > 13 else None,
            updated_at=row[14] if len(row) > 14 else None,
        )
    mapping = getattr(row, "_mapping", {})
    if mapping:
        value = mapping.get
    else:
        value = lambda name: getattr(row, name, None)

    row_id = value("id")
    latitude = value("latitude")
    longitude = value("longitude")
    is_mappable = value("is_mappable")

    return _IndustrySamplingRecord(
        id=int(row_id) if row_id is not None else None,
        location_id=str(value("location_id") or ""),
        location_name=str(value("location_name") or "未命名地点"),
        location_type=str(value("location_type") or "other"),
        commodity=value("commodity"),
        country=value("country"),
        latitude=float(latitude) if latitude is not None else None,
        longitude=float(longitude) if longitude is not None else None,
        source=str(value("source") or "未知来源"),
        source_detail=value("source_detail"),
        raw_id=value("raw_id"),
        coordinate_status=str(value("coordinate_status") or "valid"),
        is_mappable=True if is_mappable is None else bool(is_mappable),
        source_file=value("source_file"),
        updated_at=value("updated_at"),
    )


def _load_sampling_records(
    session_factory: Callable[[], Session],
    *,
    commodity: str | None,
    country: str | None,
    location_type: str | None,
    location_group: str | None,
    include_unmappable: bool,
) -> tuple[_IndustrySamplingRecord, ...]:
    """Load/cache only scalar fields used to choose map representatives."""

    key = _industry_sample_cache_key(
        session_factory=session_factory,
        commodity=commodity,
        country=country,
        location_type=location_type,
        location_group=location_group,
        include_unmappable=include_unmappable,
    )
    now = monotonic()
    with _INDUSTRY_SAMPLING_CACHE_LOCK:
        cached = _INDUSTRY_SAMPLING_CACHE.get(key)
        if cached and now - cached.stored_at < INDUSTRY_SAMPLE_CACHE_TTL_SECONDS:
            return cached.records
        _INDUSTRY_SAMPLING_CACHE.pop(key, None)

    filters = []
    if not include_unmappable:
        filters.append(IndustryLocation.is_mappable.is_(True))
    if commodity:
        filters.append(func.lower(IndustryLocation.commodity).contains(str(commodity).strip().casefold()))
    if country:
        filters.append(func.lower(IndustryLocation.country) == str(country).strip().casefold())
    if location_type:
        filters.append(func.lower(IndustryLocation.location_type) == str(location_type).strip().casefold())
    group_filter = _industry_location_group_filter(location_group)
    if group_filter is not None:
        filters.append(group_filter)

    scalar_fields = (
        IndustryLocation.id.label("id"),
        IndustryLocation.location_id.label("location_id"),
        IndustryLocation.location_name.label("location_name"),
        IndustryLocation.location_type.label("location_type"),
        IndustryLocation.commodity.label("commodity"),
        IndustryLocation.country.label("country"),
        IndustryLocation.latitude.label("latitude"),
        IndustryLocation.longitude.label("longitude"),
        IndustryLocation.source.label("source"),
    )
    with session_factory() as session:
        # This is a scalar projection, not an ORM entity query. Executing it
        # on the connection avoids SQLModel's per-row ORM adaptation cost on
        # the 300k+ row first-load path.
        rows = session.connection().execute(
            select(*scalar_fields)
            .where(*filters)
        ).tuples().all()
    # Keep representative choice deterministic without forcing the database
    # to sort hundreds of thousands of rows before sending them to Python.
    records = tuple(sorted(
        (_sampling_record_from_row(row) for row in rows),
        key=lambda record: record.id if record.id is not None else 0,
    ))
    with _INDUSTRY_SAMPLING_CACHE_LOCK:
        _INDUSTRY_SAMPLING_CACHE[key] = _IndustrySamplingCacheEntry(monotonic(), records)
    return records


def _sampling_sql_type_expression() -> str:
    """Return the SQL equivalent of ``_industry_sample_type_key``."""

    return """CASE
        WHEN LOWER(COALESCE(location_type, '')) LIKE '%port%'
          OR LOWER(COALESCE(location_type, '')) LIKE '%harbor%'
          OR LOWER(COALESCE(location_type, '')) LIKE '%terminal%'
          OR COALESCE(location_type, '') LIKE '%港口%'
          OR COALESCE(location_type, '') LIKE '%口岸%'
          THEN 'port'
        WHEN LOWER(REPLACE(COALESCE(location_type, ''), '_', '')) LIKE '%minearea%'
          OR LOWER(COALESCE(location_type, '')) LIKE '%quarry%'
          OR COALESCE(location_type, '') LIKE '%矿区%'
          THEN 'mine_area'
        WHEN LOWER(COALESCE(location_type, '')) LIKE '%mine%'
          OR LOWER(COALESCE(location_type, '')) LIKE '%mining%'
          OR COALESCE(location_type, '') LIKE '%矿山%'
          THEN 'mine'
        ELSE COALESCE(LOWER(TRIM(location_type)), 'other')
    END"""


def _sampling_sql_group_clause(
    location_group: str | None,
    *,
    indexed: bool = False,
) -> str | None:
    if location_group == "port":
        if indexed:
            return "location_type = 'port'"
        return f"({_sampling_sql_type_expression()}) = 'port'"
    if location_group == "mineral":
        if indexed:
            # Imported production rows are normalized to these two values.
            # Keeping this branch equality-based lets MySQL use the existing
            # (is_mappable, location_type, ...) sampling index instead of
            # evaluating the CASE expression across the whole table.
            return "location_type IN ('mine', 'mine_area')"
        return f"({_sampling_sql_type_expression()}) IN ('mine', 'mine_area')"
    return None


def _industry_location_group_filter(location_group: str | None):
    clause = _sampling_sql_group_clause(location_group)
    return text(clause) if clause else None


def _sampling_sql_country_expression() -> str:
    return "LOWER(TRIM(COALESCE(country, '')))"


def _sampling_sql_grid_expression(
    *,
    bounds: tuple[float, float, float, float] | None,
    columns: int,
    rows: int,
) -> tuple[str, str, dict[str, float]]:
    if bounds is None:
        return (
            f"LEAST({columns - 1}, GREATEST(0, FLOOR((longitude + 180) / 360 * {columns})))",
            f"LEAST({rows - 1}, GREATEST(0, FLOOR((latitude + 90) / 180 * {rows})))",
            {},
        )
    west, south, east, north = bounds
    width = max(float(east) - float(west), 1e-9)
    height = max(float(north) - float(south), 1e-9)
    return (
        f"LEAST({columns - 1}, GREATEST(0, FLOOR((longitude - :sampling_west) / :sampling_width * {columns})))",
        f"LEAST({rows - 1}, GREATEST(0, FLOOR((latitude - :sampling_south) / :sampling_height * {rows})))",
        {
            "sampling_west": float(west),
            "sampling_south": float(south),
            "sampling_width": width,
            "sampling_height": height,
        },
    )


def _sampling_sql_where(
    *,
    commodity: str | None,
    country: str | None,
    location_type: str | None,
    location_group: str | None,
    include_unmappable: bool,
    bounds: tuple[float, float, float, float] | None = None,
    require_coordinates: bool = False,
    indexed_location_group: bool = False,
) -> tuple[str, dict[str, Any]]:
    clauses = []
    params: dict[str, Any] = {}
    if not include_unmappable:
        clauses.append("is_mappable = 1")
    if commodity:
        clauses.append("LOWER(commodity) LIKE :sampling_commodity")
        params["sampling_commodity"] = f"%{str(commodity).strip().casefold()}%"
    if country:
        clauses.append("LOWER(country) = :sampling_country")
        params["sampling_country"] = str(country).strip().casefold()
    if location_type:
        clauses.append("LOWER(location_type) = :sampling_location_type")
        params["sampling_location_type"] = str(location_type).strip().casefold()
    group_clause = _sampling_sql_group_clause(location_group, indexed=indexed_location_group)
    if group_clause:
        clauses.append(group_clause)
    if bounds is not None:
        west, south, east, north = bounds
        clauses.extend([
            "longitude >= :sampling_bbox_west",
            "longitude <= :sampling_bbox_east",
            "latitude >= :sampling_bbox_south",
            "latitude <= :sampling_bbox_north",
        ])
        params.update({
            "sampling_bbox_west": float(west),
            "sampling_bbox_east": float(east),
            "sampling_bbox_south": float(south),
            "sampling_bbox_north": float(north),
        })
    if require_coordinates:
        clauses.extend([
            "latitude IS NOT NULL",
            "longitude IS NOT NULL",
            "latitude BETWEEN -90 AND 90",
            "longitude BETWEEN -180 AND 180",
        ])
    return " AND ".join(clauses) or "1 = 1", params


def _mysql_sampling_cache_key(
    *,
    session_factory: Callable[[], Session],
    commodity: str | None,
    country: str | None,
    location_type: str | None,
    location_group: str | None,
    include_unmappable: bool,
    sampling: str,
    bounds: tuple[float, float, float, float] | None,
    zoom: float | None,
) -> tuple[Any, ...]:
    normalized_bounds = tuple(round(float(value), 6) for value in bounds) if bounds else None
    return (
        "mysql",
        id(session_factory),
        str(commodity or "").strip().casefold(),
        str(country or "").strip().casefold(),
        str(location_type or "").strip().casefold(),
        str(location_group or "").strip().casefold(),
        bool(include_unmappable),
        sampling,
        normalized_bounds,
        round(float(zoom), 2) if zoom is not None else None,
    )


def _sampling_records_by_ids(session: Session, ids: list[int]) -> dict[int, _IndustrySamplingRecord]:
    if not ids:
        return {}
    fields = (
        "id",
        "location_id",
        "location_name",
        "location_type",
        "commodity",
        "country",
        "latitude",
        "longitude",
        "source",
        "source_detail",
        "raw_id",
        "coordinate_status",
        "is_mappable",
        "source_file",
        "updated_at",
    )
    params = {f"sampling_id_{index}": int(value) for index, value in enumerate(ids)}
    placeholders = ", ".join(f":sampling_id_{index}" for index in range(len(ids)))
    rows = session.connection().execute(
        text(
            f"SELECT {', '.join(fields)} FROM industry_locations "
            f"WHERE id IN ({placeholders})"
        ),
        params,
    ).tuples().all()
    return {
        int(record.id): record
        for record in (_sampling_record_from_row(row) for row in rows)
        if record.id is not None
    }


def _load_mysql_sampling_candidates(
    session: Session,
    *,
    session_factory: Callable[[], Session],
    commodity: str | None,
    country: str | None,
    location_type: str | None,
    location_group: str | None,
    include_unmappable: bool,
    sampling: str,
    bounds: tuple[float, float, float, float] | None,
    zoom: float | None,
) -> tuple[list[_IndustrySampleGroup], int]:
    """Use MySQL's indexed/grouped path for the large production table.

    The fallback sampler is intentionally kept for SQLite and small test
    stores.  On MySQL, downloading every coordinate on every first map load
    is unnecessary: one primary-key representative per type/country/grid
    stratum is enough to choose the visible points.  Duplicate counts are
    filled in with one indexed coordinate query after selection.
    """

    cache_key = _mysql_sampling_cache_key(
        session_factory=session_factory,
        commodity=commodity,
        country=country,
        location_type=location_type,
        location_group=location_group,
        include_unmappable=include_unmappable,
        sampling=sampling,
        bounds=bounds,
        zoom=zoom,
    )
    now = monotonic()
    with _INDUSTRY_SAMPLING_CACHE_LOCK:
        cached = _INDUSTRY_SQL_SAMPLING_CACHE.get(cache_key)
        if cached and now - cached.stored_at < INDUSTRY_SAMPLE_CACHE_TTL_SECONDS:
            candidates = cached.candidates
            total_count = cached.total_count
        else:
            _INDUSTRY_SQL_SAMPLING_CACHE.pop(cache_key, None)
            candidates = None
            total_count = None

    if candidates is None or total_count is None:
        if sampling == "viewport":
            zoom_delta = max(-1, min(1, (float(zoom or 4) - 4) * 0.08))
            zoom_factor = 1 + zoom_delta
            grid_columns = max(24, min(64, round(40 * zoom_factor)))
            grid_rows = max(16, min(40, round(24 * zoom_factor)))
        else:
            grid_columns, grid_rows = 24, 12
        grid_x, grid_y, grid_params = _sampling_sql_grid_expression(
            bounds=bounds,
            columns=grid_columns,
            rows=grid_rows,
        )
        type_expression = _sampling_sql_type_expression()
        country_expression = _sampling_sql_country_expression()
        where_sql, params = _sampling_sql_where(
            commodity=commodity,
            country=country,
            location_type=location_type,
            location_group=location_group,
            include_unmappable=include_unmappable,
            bounds=bounds,
            require_coordinates=True,
            indexed_location_group=True,
        )
        params.update(grid_params)
        # MySQL's optimizer can prefer the low-selectivity is_mappable index
        # for the large mineral group, even though the composite sampling
        # index narrows the range by location_type first.  The latter keeps
        # the cold overview query inside the map's timeout budget.
        sampling_table = "industry_locations FORCE INDEX (idx_industry_location_sampling)"
        if sampling == "viewport":
            select_country = f"MIN({country_expression}) AS country_key"
            group_sql = f"{type_expression}, {grid_x}, {grid_y}"
        else:
            select_country = f"{country_expression} AS country_key"
            group_sql = f"{type_expression}, {country_expression}, {grid_x}, {grid_y}"
        candidate_sql = f"""
            SELECT
                {type_expression} AS type_key,
                {select_country},
                {grid_x} AS grid_x,
                {grid_y} AS grid_y,
                MIN(id) AS representative_id
            FROM {sampling_table}
            WHERE {where_sql}
            GROUP BY {group_sql}
        """
        candidate_rows = session.connection().execute(
            text(candidate_sql),
            params,
        ).tuples().all()
        candidate_ids = [int(row[4]) for row in candidate_rows if row[4] is not None]
        record_by_id = _sampling_records_by_ids(session, candidate_ids)

        raw_candidates: list[_IndustrySamplingCandidate] = []
        for row in candidate_rows:
            if row[4] is None:
                continue
            record = record_by_id.get(int(row[4]))
            if record is None or not _valid_sampling_coordinate(record):
                continue
            raw_candidates.append(_IndustrySamplingCandidate(
                representative=record,
                type_key=_industry_sample_type_key(row[0] or record.location_type),
                country_key=_industry_country_key(record.country) or "unknown",
                grid_x=int(row[2] or 0),
                grid_y=int(row[3] or 0),
            ))

        # Alias/country spellings can produce more than one SQL group. Merge
        # those candidates before the Python quota pass so one normalized
        # country still consumes only one cell slot.
        deduplicated: dict[tuple[Any, ...], _IndustrySamplingCandidate] = {}
        for candidate in raw_candidates:
            identity = (
                candidate.type_key,
                candidate.grid_x,
                candidate.grid_y,
                candidate.country_key if sampling == "overview" else "viewport",
            )
            previous = deduplicated.get(identity)
            if previous is None or (candidate.representative.id or 0) < (previous.representative.id or 0):
                deduplicated[identity] = candidate
        candidates = tuple(deduplicated.values())

        count_where, count_params = _sampling_sql_where(
            commodity=commodity,
            country=country,
            location_type=location_type,
            location_group=location_group,
            include_unmappable=include_unmappable,
            bounds=bounds,
            require_coordinates=False,
            indexed_location_group=True,
        )
        total_count = int(session.connection().execute(
            text(f"SELECT COUNT(*) FROM {sampling_table} WHERE {count_where}"),
            count_params,
        ).scalar() or 0)
        with _INDUSTRY_SAMPLING_CACHE_LOCK:
            _INDUSTRY_SQL_SAMPLING_CACHE[cache_key] = _IndustrySqlSamplingCacheEntry(
                monotonic(),
                candidates,
                total_count,
            )

    groups = [
        _IndustrySampleGroup(
            representative=candidate.representative,
            type_key=candidate.type_key,
            country_key=candidate.country_key,
            longitude=round(float(candidate.representative.longitude), 6),
            latitude=round(float(candidate.representative.latitude), 6),
            represented_count=1,
            source_record_ids=[candidate.representative.location_id],
            type_keys={candidate.type_key},
        )
        for candidate in candidates
    ]
    return groups, total_count


def _refresh_mysql_group_counts(
    session: Session,
    groups: list[_IndustrySampleGroup],
    *,
    commodity: str | None,
    country: str | None,
    location_type: str | None,
    location_group: str | None,
    include_unmappable: bool,
) -> None:
    """Count source rows for the selected coordinates using the bbox index."""

    coordinate_pairs = []
    seen_pairs = set()
    for group in groups:
        latitude = float(group.representative.latitude)
        longitude = float(group.representative.longitude)
        pair = (latitude, longitude)
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            coordinate_pairs.append(pair)
    if not coordinate_pairs:
        return
    params: dict[str, Any] = {}
    terms = []
    for index, (latitude, longitude) in enumerate(coordinate_pairs):
        lat_key = f"sampling_selected_lat_{index}"
        lon_key = f"sampling_selected_lon_{index}"
        params[lat_key] = latitude
        params[lon_key] = longitude
        terms.append(f"(:{lat_key}, :{lon_key})")
    where_sql, where_params = _sampling_sql_where(
        commodity=commodity,
        country=country,
        location_type=location_type,
        location_group=location_group,
        include_unmappable=include_unmappable,
        require_coordinates=True,
        indexed_location_group=True,
    )
    params.update(where_params)
    rows = session.connection().execute(
        text(
            "SELECT id, location_id, location_type, latitude, longitude "
            f"FROM industry_locations FORCE INDEX (idx_industry_location_bbox) WHERE {where_sql} "
            f"AND (latitude, longitude) IN ({', '.join(terms)})"
        ),
        params,
    ).tuples().all()
    by_coordinate: dict[tuple[float, float], list[tuple[Any, ...]]] = {}
    for row in rows:
        if row[3] is None or row[4] is None:
            continue
        key = (round(float(row[3]), 6), round(float(row[4]), 6))
        by_coordinate.setdefault(key, []).append(row)
    for group in groups:
        key = (round(float(group.representative.latitude), 6), round(float(group.representative.longitude), 6))
        matching = by_coordinate.get(key, [])
        group.represented_count = max(1, len(matching))
        group.source_record_ids = [str(row[1]) for row in matching if row[1]] or [group.representative.location_id]
        group.type_keys = {
            _industry_sample_type_key(row[2])
            for row in matching
            if row[2]
        } or {group.type_key}


def _valid_sampling_coordinate(record: _IndustrySamplingRecord) -> bool:
    return (
        record.latitude is not None
        and record.longitude is not None
        and math.isfinite(float(record.latitude))
        and math.isfinite(float(record.longitude))
        and -90 <= float(record.latitude) <= 90
        and -180 <= float(record.longitude) <= 180
    )


def _record_in_bounds(record: _IndustrySamplingRecord, bounds: tuple[float, float, float, float]) -> bool:
    if not _valid_sampling_coordinate(record):
        return False
    west, south, east, north = bounds
    return west <= float(record.longitude) <= east and south <= float(record.latitude) <= north


def _sampling_grid_key(
    longitude: float,
    latitude: float,
    *,
    bounds: tuple[float, float, float, float] | None,
    columns: int,
    rows: int,
) -> tuple[int, int]:
    if bounds:
        west, south, east, north = bounds
        width = max(east - west, 1e-9)
        height = max(north - south, 1e-9)
        column = int((longitude - west) / width * columns)
        row = int((latitude - south) / height * rows)
    else:
        column = int((longitude + 180) / 360 * columns)
        row = int((latitude + 90) / 180 * rows)
    return (
        max(0, min(columns - 1, column)),
        max(0, min(rows - 1, row)),
    )


def _aggregate_sampling_groups(
    records: tuple[_IndustrySamplingRecord, ...] | list[_IndustrySamplingRecord],
    bounds: tuple[float, float, float, float] | None,
) -> list[_IndustrySampleGroup]:
    """Collapse exact coordinate duplicates before spatial stratification."""

    groups: dict[tuple[float, float, str], _IndustrySampleGroup] = {}
    for record in records:
        if not _valid_sampling_coordinate(record):
            continue
        if bounds and not _record_in_bounds(record, bounds):
            continue
        longitude = round(float(record.longitude), 6)
        latitude = round(float(record.latitude), 6)
        type_key = _industry_sample_type_key(record.location_type)
        key = (longitude, latitude, type_key)
        group = groups.get(key)
        if group is None:
            group = _IndustrySampleGroup(
                representative=record,
                type_key=type_key,
                country_key=_industry_country_key(record.country) or "unknown",
                longitude=longitude,
                latitude=latitude,
            )
            groups[key] = group
        group.represented_count += 1
        if record.location_id and record.location_id not in group.source_record_ids:
            group.source_record_ids.append(record.location_id)
        group.type_keys.add(type_key)
        # The query is ordered by id. Keep the first source row as the
        # representative so the same payload is stable across cache misses.
    return list(groups.values())


def _group_identity(group: _IndustrySampleGroup) -> tuple[Any, ...]:
    return (group.longitude, group.latitude, group.type_key, group.country_key)


def _group_priority(group: _IndustrySampleGroup) -> tuple[int, int, str]:
    return (
        -int(group.represented_count),
        int(group.representative.id or 0),
        str(group.representative.location_id),
    )


def _evenly_spaced(values: list[Any], count: int) -> list[Any]:
    if count <= 0 or not values:
        return []
    if count >= len(values):
        return list(values)
    return [values[min(len(values) - 1, int(index * len(values) / count))] for index in range(count)]


def _select_stratified_type_groups(
    groups: list[_IndustrySampleGroup],
    quota: int,
    *,
    bounds: tuple[float, float, float, float] | None,
    columns: int,
    rows: int,
) -> list[_IndustrySampleGroup]:
    if quota <= 0 or not groups:
        return []
    quota = min(int(quota), len(groups))
    by_country: dict[str, list[_IndustrySampleGroup]] = {}
    group_cells: dict[tuple[Any, ...], tuple[int, int]] = {}
    for group in groups:
        country = group.country_key or "unknown"
        by_country.setdefault(country, []).append(group)
        group_cells[_group_identity(group)] = _sampling_grid_key(
            group.longitude,
            group.latitude,
            bounds=bounds,
            columns=columns,
            rows=rows,
        )

    # First pass: spread the sample over canonical country keys. Within one
    # country, use one candidate per coarse cell before revisiting a cell.
    country_queues: dict[str, list[_IndustrySampleGroup]] = {}
    for country, country_groups in by_country.items():
        cell_best: dict[tuple[int, int], _IndustrySampleGroup] = {}
        for group in country_groups:
            cell = group_cells[_group_identity(group)]
            current = cell_best.get(cell)
            if current is None or _group_priority(group) < _group_priority(current):
                cell_best[cell] = group
        country_queues[country] = sorted(
            cell_best.values(),
            key=lambda group: (group_cells[_group_identity(group)], _group_priority(group)),
        )

    selected: list[_IndustrySampleGroup] = []
    selected_keys: set[tuple[Any, ...]] = set()
    countries = sorted(country_queues)
    first_countries = _evenly_spaced(countries, min(quota, len(countries)))
    for country in first_countries:
        queue = country_queues[country]
        if not queue:
            continue
        group = queue[0]
        selected.append(group)
        selected_keys.add(_group_identity(group))
        if len(selected) >= quota:
            return selected

    # Second pass: cover the global/viewport grid cells that the country pass
    # did not reach. This is what prevents a dense country from becoming a
    # solid block of adjacent first-page records.
    remaining = [group for group in groups if _group_identity(group) not in selected_keys]
    by_cell: dict[tuple[int, int], list[_IndustrySampleGroup]] = {}
    for group in remaining:
        by_cell.setdefault(group_cells[_group_identity(group)], []).append(group)
    cells = sorted(by_cell)
    for cell in _evenly_spaced(cells, min(quota - len(selected), len(cells))):
        candidates = sorted(by_cell[cell], key=_group_priority)
        if not candidates:
            continue
        group = next((item for item in candidates if _group_identity(item) not in selected_keys), None)
        if group is None:
            continue
        selected.append(group)
        selected_keys.add(_group_identity(group))
        if len(selected) >= quota:
            return selected

    # Final pass: fill the remaining quota with the densest exact-coordinate
    # groups, keeping the selection deterministic by primary key.
    for group in sorted(remaining, key=_group_priority):
        key = _group_identity(group)
        if key in selected_keys:
            continue
        selected.append(group)
        selected_keys.add(key)
        if len(selected) >= quota:
            break
    return selected


def _allocate_sampling_quotas(
    groups_by_type: dict[str, list[_IndustrySampleGroup]],
    limit: int,
) -> dict[str, int]:
    available = {key: len(value) for key, value in groups_by_type.items() if value}
    if not available:
        return {}
    limit = min(max(1, int(limit)), sum(available.values()))
    quotas = {key: 0 for key in available}
    minimum = max(1, math.ceil(limit * 0.06))
    for type_key in INDUSTRY_SAMPLE_TYPE_ORDER:
        if type_key in available:
            quotas[type_key] = min(available[type_key], minimum)

    reserved = sum(quotas.values())
    remaining_limit = max(0, limit - reserved)
    remaining_available = {
        key: max(0, count - quotas[key])
        for key, count in available.items()
    }
    remaining_total = sum(remaining_available.values())
    if remaining_limit and remaining_total:
        exact = {
            key: remaining_limit * count / remaining_total
            for key, count in remaining_available.items()
        }
        for key, value in exact.items():
            quotas[key] += min(remaining_available[key], math.floor(value))
        left = limit - sum(quotas.values())
        for key in sorted(
            remaining_available,
            key=lambda item: (-(exact[item] - math.floor(exact[item])), item),
        ):
            if left <= 0:
                break
            if quotas[key] < available[key]:
                quotas[key] += 1
                left -= 1
    return quotas


def _merge_sample_groups(groups: list[_IndustrySampleGroup]) -> list[_IndustrySampleGroup]:
    """Merge selected cross-type records that share one map coordinate."""

    merged: dict[tuple[float, float], _IndustrySampleGroup] = {}
    for group in groups:
        key = (group.longitude, group.latitude)
        current = merged.get(key)
        if current is None:
            group.type_keys = set(group.type_keys)
            merged[key] = group
            continue
        current.represented_count += group.represented_count
        current.source_record_ids.extend(
            item for item in group.source_record_ids
            if item not in current.source_record_ids
        )
        current.type_keys.update(group.type_keys)
    return list(merged.values())


def _select_industry_sample_groups(
    groups: list[_IndustrySampleGroup],
    *,
    sampling: str,
    bounds: tuple[float, float, float, float] | None,
    offset: int,
    limit: int,
    zoom: float | None,
) -> tuple[list[_IndustrySampleGroup], int, int]:
    if sampling == "viewport":
        zoom_delta = max(-1, min(1, (float(zoom or 4) - 4) * 0.08))
        zoom_factor = 1 + zoom_delta
        grid_columns = max(24, min(64, round(40 * zoom_factor)))
        grid_rows = max(16, min(40, round(24 * zoom_factor)))
    else:
        grid_columns, grid_rows = 24, 12
    groups_by_type: dict[str, list[_IndustrySampleGroup]] = {}
    for group in groups:
        groups_by_type.setdefault(group.type_key, []).append(group)
    quotas = _allocate_sampling_quotas(groups_by_type, offset + limit)
    selected: list[_IndustrySampleGroup] = []
    for type_key in sorted(
        quotas,
        key=lambda item: (INDUSTRY_SAMPLE_TYPE_ORDER.index(item) if item in INDUSTRY_SAMPLE_TYPE_ORDER else len(INDUSTRY_SAMPLE_TYPE_ORDER), item),
    ):
        selected.extend(_select_stratified_type_groups(
            groups_by_type[type_key],
            quotas[type_key],
            bounds=bounds,
            columns=grid_columns,
            rows=grid_rows,
        ))
    selected = _merge_sample_groups(selected)
    selected.sort(key=lambda group: (
        _sampling_grid_key(
            group.longitude,
            group.latitude,
            bounds=bounds,
            columns=grid_columns,
            rows=grid_rows,
        ),
        group.longitude,
        group.latitude,
        str(group.representative.location_id),
    ))
    selected_count = len(selected)
    sampled_represented_count = sum(group.represented_count for group in selected)
    return selected, selected_count, sampled_represented_count


def _sample_industry_groups(
    groups: list[_IndustrySampleGroup],
    *,
    sampling: str,
    bounds: tuple[float, float, float, float] | None,
    offset: int,
    limit: int,
    zoom: float | None,
) -> tuple[list[dict[str, Any]], int, int]:
    selected, selected_count, sampled_represented_count = _select_industry_sample_groups(
        groups,
        sampling=sampling,
        bounds=bounds,
        offset=offset,
        limit=limit,
        zoom=zoom,
    )
    page = selected[max(0, offset):max(0, offset) + limit]
    items = []
    for group in page:
        item = _payload(
            group.representative,
            include_raw_properties=False,
            represented_count=group.represented_count,
            source_record_ids=list(group.source_record_ids),
        )
        item["locationTypes"] = sorted(group.type_keys)
        item["sampled"] = True
        items.append(item)
    return items, selected_count, sampled_represented_count


def _sample_industry_locations(
    records: tuple[_IndustrySamplingRecord, ...],
    *,
    sampling: str,
    bounds: tuple[float, float, float, float] | None,
    offset: int,
    limit: int,
    zoom: float | None,
) -> tuple[list[dict[str, Any]], int, int]:
    groups = _aggregate_sampling_groups(records, bounds)
    return _sample_industry_groups(
        groups,
        sampling=sampling,
        bounds=bounds,
        offset=offset,
        limit=limit,
        zoom=zoom,
    )


class IndustryLocationDataService:
    """Read-only projection with safe geographic filters and pagination."""

    def __init__(self, session_factory: Callable[[], Session] = get_session):
        self.session_factory = session_factory

    def catalog(self) -> dict[str, Any]:
        with self.session_factory() as session:
            total = int(_scalar(session.exec(select(func.count(IndustryLocation.id))).one()) or 0)
            mappable = int(_scalar(
                session.exec(
                    select(func.count(IndustryLocation.id)).where(IndustryLocation.is_mappable.is_(True))
                ).one()
            ) or 0)
            type_rows = session.exec(
                select(IndustryLocation.location_type, func.count(IndustryLocation.id))
                .group_by(IndustryLocation.location_type)
                .order_by(func.count(IndustryLocation.id).desc())
            ).all()
            source_rows = session.exec(
                select(IndustryLocation.source, func.count(IndustryLocation.id))
                .group_by(IndustryLocation.source)
                .order_by(func.count(IndustryLocation.id).desc())
            ).all()
            country_rows = session.exec(
                select(IndustryLocation.country, func.count(IndustryLocation.id))
                .where(IndustryLocation.country.is_not(None))
                .group_by(IndustryLocation.country)
                .order_by(func.count(IndustryLocation.id).desc())
                .limit(250)
            ).all()
        return {
            "status": "available" if total else "empty",
            "version": "industry-locations-v1",
            "totalCount": total,
            "mappableCount": mappable,
            "unmappableCount": max(0, total - mappable),
            "locationTypes": [
                {"id": str(name), "recordCount": int(count or 0)}
                for name, count in type_rows
            ],
            "sources": [
                {"name": str(name), "recordCount": int(count or 0)}
                for name, count in source_rows
            ],
            "countries": [
                {"name": str(name), "recordCount": int(count or 0)}
                for name, count in country_rows
                if name
            ],
        }

    def locations(
        self,
        *,
        commodity: str | None = None,
        country: str | None = None,
        location_type: str | None = None,
        location_group: str | None = None,
        bbox: str | None = None,
        include_unmappable: bool = False,
        offset: int = 0,
        limit: int = 1000,
        top_percent: float | None = None,
        sampling: str | None = None,
        zoom: float | None = None,
    ) -> dict[str, Any]:
        offset = max(0, int(offset))
        requested_top_percent = None
        if top_percent is not None:
            requested_top_percent = max(0.0, min(1.0, float(top_percent)))
        location_group = _normalize_location_group(location_group)
        sampling_mode = str(sampling or "").strip().casefold() or None
        if sampling_mode and sampling_mode not in INDUSTRY_SAMPLE_MODES:
            raise ValueError("sampling must be overview or viewport")
        if sampling_mode and requested_top_percent is not None:
            raise ValueError("sampling cannot be combined with topPercent")
        if sampling_mode == "viewport" and not bbox:
            raise ValueError("viewport sampling requires bbox")
        if sampling_mode:
            limit = max(
                1,
                min(
                    INDUSTRY_VIEWPORT_LIMIT if sampling_mode == "viewport" else INDUSTRY_OVERVIEW_LIMIT,
                    int(limit),
                ),
            )
        else:
            limit = max(1, min(50000 if requested_top_percent is not None else 5000, int(limit)))
        filters = []
        if not include_unmappable:
            filters.append(IndustryLocation.is_mappable.is_(True))
        if commodity:
            filters.append(func.lower(IndustryLocation.commodity).contains(str(commodity).strip().casefold()))
        if country:
            filters.append(func.lower(IndustryLocation.country) == str(country).strip().casefold())
        if location_type:
            filters.append(func.lower(IndustryLocation.location_type) == str(location_type).strip().casefold())
        group_filter = _industry_location_group_filter(location_group)
        if group_filter is not None:
            filters.append(group_filter)
        bounds = _parse_bbox(bbox)

        if sampling_mode:
            is_mysql = False
            total_count = 0
            items: list[dict[str, Any]] = []
            selected_count = 0
            sampled_represented_count = 0
            if self.session_factory is not None:
                # MySQL is the production-sized store.  Use its grouped
                # scalar path so the first overview does not download every
                # source row. SQLite keeps the in-memory fallback used by the
                # unit tests and small offline fixtures.
                with self.session_factory() as session:
                    is_mysql = str(session.get_bind().dialect.name).casefold() in {"mysql", "mariadb"}
                    if is_mysql:
                        groups, total_count = _load_mysql_sampling_candidates(
                            session,
                            session_factory=self.session_factory,
                            commodity=commodity,
                            country=country,
                            location_type=location_type,
                            location_group=location_group,
                            include_unmappable=include_unmappable,
                            sampling=sampling_mode,
                            bounds=bounds,
                            zoom=zoom,
                        )
                        selected, selected_count, _ = _select_industry_sample_groups(
                            groups,
                            sampling=sampling_mode,
                            bounds=bounds,
                            offset=offset,
                            limit=limit,
                            zoom=zoom,
                        )
                        _refresh_mysql_group_counts(
                            session,
                            selected,
                            commodity=commodity,
                            country=country,
                            location_type=location_type,
                            location_group=location_group,
                            include_unmappable=include_unmappable,
                        )
                        sampled_represented_count = sum(
                            group.represented_count for group in selected
                        )
                        page = selected[offset:offset + limit]
                        items = []
                        for group in page:
                            item = _payload(
                                group.representative,
                                include_raw_properties=False,
                                represented_count=group.represented_count,
                                source_record_ids=list(group.source_record_ids),
                            )
                            item["locationTypes"] = sorted(group.type_keys)
                            item["sampled"] = True
                            items.append(item)
            if not is_mysql:
                records = _load_sampling_records(
                    self.session_factory,
                    commodity=commodity,
                    country=country,
                    location_type=location_type,
                    location_group=location_group,
                    include_unmappable=include_unmappable,
                )
                matching_records = [
                    record for record in records
                    if bounds is None or _record_in_bounds(record, bounds)
                ]
                items, selected_count, sampled_represented_count = _sample_industry_locations(
                    tuple(matching_records),
                    sampling=sampling_mode,
                    bounds=bounds,
                    offset=offset,
                    limit=limit,
                    zoom=zoom,
                )
                total_count = len(matching_records)
            warnings = []
            if not include_unmappable:
                warnings.append("结果默认排除坐标质量可疑的地点；使用 includeUnmappable=true 可查看原始记录。")
            warnings.append(
                f"地图采用{('全球概览' if sampling_mode == 'overview' else '当前视口')}分层空间采样；代表点的源记录数见 representedCount。"
            )
            return {
                "status": "available" if items else "empty",
                "version": "industry-locations-v2",
                "layerId": _industry_layer_id_for_group(location_group),
                "coordinateSystem": "EPSG:4326",
                "totalCount": total_count,
                "selectedCount": selected_count,
                "sampledCount": selected_count,
                "representedCount": sum(int(item.get("representedCount") or 0) for item in items),
                "sampledRepresentedCount": sampled_represented_count,
                "offset": offset,
                "limit": limit,
                "locatedCount": len(items),
                "unlocatedCount": 0,
                "items": items,
                "filters": {
                    "commodity": commodity,
                    "country": country,
                    "locationType": location_type,
                    "locationGroup": location_group,
                    "bbox": bbox,
                    "includeUnmappable": bool(include_unmappable),
                    "topPercent": None,
                    "sampling": sampling_mode,
                    "zoom": zoom,
                },
                "warnings": warnings,
            }
        if bounds:
            west, south, east, north = bounds
            filters.extend([
                IndustryLocation.longitude >= west,
                IndustryLocation.longitude <= east,
                IndustryLocation.latitude >= south,
                IndustryLocation.latitude <= north,
            ])

        with self.session_factory() as session:
            total = int(_scalar(
                session.exec(select(func.count(IndustryLocation.id)).where(*filters)).one()
            ) or 0)
            apply_top_percent = requested_top_percent is not None and (
                (not location_type and location_group != "port") or _is_mining_type(location_type)
            )
            if apply_top_percent:
                mining_rows = _top_mining_rows(session, filters, requested_top_percent)
                rows = mining_rows
                if not location_type:
                    mining_filter = func.lower(IndustryLocation.location_type).in_(MINING_LOCATION_TYPES)
                    non_mining_rows = session.exec(
                        select(IndustryLocation)
                        .where(*filters, ~mining_filter)
                        .order_by(IndustryLocation.id)
                    ).all()
                    rows = [*mining_rows, *non_mining_rows]
                    rows.sort(key=lambda row: row.id if row.id is not None else 0)
                selected_count = len(rows)
                rows = rows[offset:offset + limit]
            else:
                rows = session.exec(
                    select(IndustryLocation)
                    .where(*filters)
                    .order_by(IndustryLocation.id)
                    .offset(offset)
                    .limit(limit)
                ).all()
                selected_count = total
        items = [_payload(row, include_raw_properties=not apply_top_percent) for row in rows]
        warnings = []
        if not include_unmappable:
            warnings.append("结果默认排除坐标质量可疑的地点；使用 includeUnmappable=true 可查看原始记录。")
        if apply_top_percent:
            warnings.append(
                f"矿区按国家容量/生产证据保留前 {requested_top_percent * 100:g}%；无统一容量字段时按来源生产规模和活动状态排序。"
            )
        return {
            "status": "available" if items else "empty",
            "version": "industry-locations-v1",
            "layerId": _industry_layer_id_for_group(location_group),
            "coordinateSystem": "EPSG:4326",
            "totalCount": total,
            "selectedCount": selected_count,
            "offset": offset,
            "limit": limit,
            "locatedCount": sum(item["lon"] is not None and item["lat"] is not None for item in items),
            "unlocatedCount": sum(item["lon"] is None or item["lat"] is None for item in items),
            "items": items,
            "filters": {
                "commodity": commodity,
                "country": country,
                "locationType": location_type,
                "locationGroup": location_group,
                "bbox": bbox,
                "includeUnmappable": bool(include_unmappable),
                "topPercent": requested_top_percent if apply_top_percent else None,
            },
            "warnings": warnings,
        }


def _parse_bbox(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    try:
        west, south, east, north = (float(item.strip()) for item in str(value).split(","))
    except (TypeError, ValueError) as exc:
        raise ValueError("bbox must be west,south,east,north") from exc
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise ValueError("bbox is outside EPSG:4326 bounds")
    return west, south, east, north


__all__ = ["INDUSTRY_LOCATION_GROUPS", "IndustryLocation", "IndustryLocationDataService", "ensure_industry_schema"]
