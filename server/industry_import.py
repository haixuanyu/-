"""Safely import ``fact_industry_locations`` SQL exports.

The source file is parsed as text.  No SQL statement from the export is sent
to a database, so its database-selection and drop-table statements are inert.
"""

from __future__ import annotations

import argparse
import json
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, TextIO
from zipfile import ZipFile

from sqlmodel import Session, select

try:
    from server.industry_data import IndustryLocation
    from server.material_store import get_session
    from server.mineral_import import (
        _clean_text,
        _number,
        _parse_sql_value,
        _split_sql_tuples,
        _timestamp,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from industry_data import IndustryLocation
    from material_store import get_session
    from mineral_import import _clean_text, _number, _parse_sql_value, _split_sql_tuples, _timestamp


INSERT_RE = re.compile(
    r"^\s*INSERT\s+INTO\s+`?fact_industry_locations`?\s*"
    r"\((?P<columns>[^)]*)\)\s*VALUES\s*(?P<values>.*)\s*;\s*$",
    re.IGNORECASE | re.DOTALL,
)
MODEL_FIELDS = (
    "location_name",
    "location_type",
    "commodity",
    "country",
    "latitude",
    "longitude",
    "source",
    "source_detail",
    "raw_id",
    "raw_properties",
    "coordinate_status",
    "is_mappable",
    "source_file",
    "source_created_at",
    "source_updated_at",
)


def _statement_complete(text: str) -> bool:
    quote = False
    escaped = False
    for character in text:
        if quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == "'":
                quote = False
        elif character == "'":
            quote = True
        elif character == ";":
            return True
    return False


def _iter_insert_statements(lines: Iterable[str]) -> Iterator[str]:
    buffer: list[str] = []
    for line in lines:
        if not buffer:
            if not re.match(
                r"^\s*INSERT\s+INTO\s+`?fact_industry_locations`?",
                line,
                re.IGNORECASE,
            ):
                continue
        buffer.append(line)
        candidate = "".join(buffer)
        if _statement_complete(candidate):
            yield candidate
            buffer.clear()
    if buffer:
        raise ValueError("incomplete INSERT statement at end of SQL input")


def parse_insert_statement(statement: str) -> Iterator[dict]:
    match = INSERT_RE.match(statement)
    if not match:
        raise ValueError("unsupported INSERT statement")
    columns = [item.strip().strip("`") for item in match.group("columns").split(",")]
    for raw_values in _split_sql_tuples(match.group("values")):
        if len(raw_values) != len(columns):
            raise ValueError(
                f"column/value count mismatch: {len(columns)} columns, {len(raw_values)} values"
            )
        yield dict(zip(columns, (_parse_sql_value(item) for item in raw_values)))


@contextmanager
def _open_source(path: str | Path, entry: str | None = None) -> Iterator[tuple[TextIO, str]]:
    source_path = Path(path)
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    if source_path.suffix.casefold() != ".zip":
        with source_path.open("r", encoding="utf-8-sig", errors="strict") as stream:
            yield stream, source_path.name
        return
    with ZipFile(source_path) as archive:
        if entry:
            selected = entry
            if selected not in archive.namelist():
                raise ValueError(f"zip entry not found: {selected}")
        else:
            candidates = [
                name for name in archive.namelist()
                if Path(name).name.casefold() == "fact_industry_locations.sql"
            ]
            if len(candidates) != 1:
                raise ValueError(
                    "zip must contain exactly one fact_industry_locations.sql, or specify --entry"
                )
            selected = candidates[0]
        import io

        with archive.open(selected) as binary:
            with io.TextIOWrapper(binary, encoding="utf-8-sig", errors="strict") as stream:
                yield stream, f"{source_path.name}!{selected}"


def iter_sql_rows(path: str | Path, *, entry: str | None = None) -> Iterator[tuple[dict, str]]:
    with _open_source(path, entry) as (stream, source_label):
        for statement in _iter_insert_statements(stream):
            for row in parse_insert_statement(statement):
                yield row, source_label


def _json_object(value):
    if value in (None, ""):
        return None
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return {"_raw": str(value)}
    return parsed if isinstance(parsed, dict) else {"_value": parsed}


def normalize_industry_row(row: dict, *, source_file: str | None = None) -> dict:
    location_id = _clean_text(row.get("location_id"), name="location_id", maximum=80, required=True)
    name = _clean_text(row.get("location_name"), name="location_name", maximum=255, required=True)
    location_type = _clean_text(row.get("location_type"), name="location_type", maximum=40, required=True)
    source = _clean_text(row.get("source"), name="source", maximum=120, required=True)
    commodity = _clean_text(row.get("commodity"), name="commodity", maximum=2000)
    assert location_id is not None and name is not None and location_type is not None and source is not None
    latitude = _number(row.get("latitude"), name="latitude")
    longitude = _number(row.get("longitude"), name="longitude")
    if latitude is None or longitude is None:
        coordinate_status = "missing"
        is_mappable = False
    elif not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        coordinate_status = "invalid_bounds"
        is_mappable = False
    elif (
        name.casefold() in {"about", "readme"}
        and not str(row.get("country") or "").strip()
        and not str(row.get("commodity") or "").strip()
        and abs(latitude - 1.0) < 1e-9
        and abs(longitude - 1.0) < 1e-9
    ):
        coordinate_status = "suspicious_placeholder"
        is_mappable = False
    else:
        coordinate_status = "valid"
        is_mappable = True
    return {
        "location_id": location_id,
        "location_name": name,
        "location_type": location_type.casefold(),
        "commodity": commodity,
        "country": _clean_text(row.get("country"), name="country", maximum=120),
        "latitude": latitude,
        "longitude": longitude,
        "source": source,
        "source_detail": _clean_text(row.get("source_detail"), name="source_detail", maximum=500),
        "raw_id": _clean_text(row.get("raw_id"), name="raw_id", maximum=120),
        "raw_properties": _json_object(row.get("raw_properties")),
        "coordinate_status": coordinate_status,
        "is_mappable": is_mappable,
        "source_file": _clean_text(source_file, name="source_file", maximum=512),
        "source_created_at": _timestamp(row.get("created_at")),
        "source_updated_at": _timestamp(row.get("updated_at")),
    }


def _merge_location(existing: IndustryLocation, incoming: dict) -> bool:
    changed = False
    for field in MODEL_FIELDS:
        value = incoming.get(field)
        if value is not None and getattr(existing, field) != value:
            setattr(existing, field, value)
            changed = True
    if changed:
        existing.updated_at = datetime.utcnow()
    return changed


def _upsert_batch(session: Session, batch: list[dict], result: dict) -> None:
    if not batch:
        return
    by_id = {item["location_id"]: item for item in batch}
    existing = {
        row.location_id: row
        for row in session.exec(
            select(IndustryLocation).where(IndustryLocation.location_id.in_(list(by_id)))
        ).all()
    }
    for location_id, payload in by_id.items():
        row = existing.get(location_id)
        if row is None:
            session.add(IndustryLocation(**payload))
            result["insertedCount"] += 1
        elif _merge_location(row, payload):
            session.add(row)
            result["updatedCount"] += 1
        else:
            result["unchangedCount"] += 1
    session.flush()


def import_industry_file(
    path: str | Path,
    *,
    entry: str | None = None,
    commit: bool = False,
    max_rows: int | None = None,
    session_factory=get_session,
) -> dict:
    """Validate or transactionally upsert a large industry-location export."""

    result = {
        "status": "validated" if not commit else "committed",
        "mode": "commit" if commit else "validate-only",
        "source": str(Path(path)),
        "parsedCount": 0,
        "validCount": 0,
        "invalidCount": 0,
        "duplicateCount": 0,
        "insertedCount": 0,
        "updatedCount": 0,
        "unchangedCount": 0,
        "mappableCount": 0,
        "suspiciousCount": 0,
        "errors": [],
    }
    seen: set[str] = set()
    batch: list[dict] = []
    session = None
    try:
        if commit:
            session = session_factory()
            IndustryLocation.__table__.create(bind=session.get_bind(), checkfirst=True)
        for raw_row, source_label in iter_sql_rows(path, entry=entry):
            if max_rows is not None and result["parsedCount"] >= max(0, int(max_rows)):
                break
            result["parsedCount"] += 1
            try:
                payload = normalize_industry_row(raw_row, source_file=source_label)
            except ValueError as exc:
                result["invalidCount"] += 1
                if len(result["errors"]) < 25:
                    result["errors"].append({"row": result["parsedCount"], "error": str(exc)})
                continue
            result["validCount"] += 1
            location_id = payload["location_id"]
            if location_id in seen:
                result["duplicateCount"] += 1
            seen.add(location_id)
            if payload["is_mappable"]:
                result["mappableCount"] += 1
            else:
                result["suspiciousCount"] += 1
            if commit:
                batch.append(payload)
                if len(batch) >= 1000:
                    _upsert_batch(session, batch, result)
                    batch.clear()
        if commit:
            _upsert_batch(session, batch, result)
            if result["invalidCount"]:
                session.rollback()
                result["status"] = "invalid"
                result["insertedCount"] = 0
                result["updatedCount"] = 0
                result["unchangedCount"] = 0
            else:
                session.commit()
    except Exception:
        if session is not None:
            session.rollback()
        raise
    finally:
        if session is not None:
            session.close()
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate or import fact_industry_locations without executing attachment DDL."
    )
    parser.add_argument("path", help="Path to a .sql file or ZIP containing the export")
    parser.add_argument("--entry", help="Explicit SQL member path when importing a ZIP")
    parser.add_argument("--max-rows", type=int, help="Only inspect the first N rows (useful for a smoke test)")
    parser.add_argument(
        "--commit",
        action="store_true",
        help="Write normalized rows to DATABASE_URL; without this flag validation is read-only",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        result = import_industry_file(
            arguments.path,
            entry=arguments.entry,
            commit=arguments.commit,
            max_rows=arguments.max_rows,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(json.dumps({
            "status": "invalid",
            "mode": "commit" if arguments.commit else "validate-only",
            "source": arguments.path,
            "errors": [{"error": str(exc)}],
        }, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] != "invalid" else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "import_industry_file",
    "iter_sql_rows",
    "normalize_industry_row",
    "parse_insert_statement",
]
