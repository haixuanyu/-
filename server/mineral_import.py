"""Safely import mineral rows from SQL exports without executing their SQL.

Both known attachment schemas are supported:

* the canonical export with ``record_id`` and ``metric_type``;
* the older data-module export with quality/provenance columns.

Validation is the command-line default.  Database writes require ``--commit``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, TextIO
from zipfile import ZipFile

from sqlmodel import Session, select

try:
    from server.material_store import get_session
    from server.mineral_data import MineralFact
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import get_session
    from mineral_data import MineralFact


INSERT_RE = re.compile(
    r"^\s*INSERT\s+INTO\s+`?fact_mineral`?\s*"
    r"\((?P<columns>[^)]*)\)\s*VALUES\s*(?P<values>.*)\s*;\s*$",
    re.IGNORECASE | re.DOTALL,
)
UNKNOWN_UNITS = {"", "unknown", "n/a", "na", "none", "null", "-"}
MODEL_FIELDS = (
    "source_record_id",
    "year",
    "report_year",
    "commodity",
    "country",
    "metric_type",
    "production",
    "production_unit",
    "reserves",
    "reserves_unit",
    "source",
    "source_type",
    "source_detail",
    "extraction_method",
    "confidence",
    "issue_note",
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
            if not re.match(r"^\s*INSERT\s+INTO\s+`?fact_mineral`?", line, re.IGNORECASE):
                continue
        buffer.append(line)
        candidate = "".join(buffer)
        if _statement_complete(candidate):
            yield candidate
            buffer.clear()
    if buffer:
        raise ValueError("incomplete INSERT statement at end of SQL input")


def _split_sql_tuples(values_text: str) -> Iterator[list[str]]:
    index = 0
    length = len(values_text)
    while index < length:
        while index < length and (values_text[index].isspace() or values_text[index] == ","):
            index += 1
        if index >= length:
            return
        if values_text[index] != "(":
            raise ValueError(f"expected '(' near character {index}")
        index += 1
        fields: list[str] = []
        token: list[str] = []
        quote = False
        escaped = False
        while index < length:
            character = values_text[index]
            index += 1
            if quote:
                token.append(character)
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == "'":
                    # MySQL also accepts doubled single quotes.
                    if index < length and values_text[index] == "'":
                        token.append(values_text[index])
                        index += 1
                    else:
                        quote = False
                continue
            if character == "'":
                quote = True
                token.append(character)
            elif character == ",":
                fields.append("".join(token).strip())
                token.clear()
            elif character == ")":
                fields.append("".join(token).strip())
                yield fields
                break
            else:
                token.append(character)
        else:
            raise ValueError("unterminated value tuple")


def _unescape_mysql_string(value: str) -> str:
    body = value[1:-1].replace("''", "'")
    replacements = {
        "0": "\0",
        "b": "\b",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "Z": "\x1a",
        "\\": "\\",
        "'": "'",
        '"': '"',
    }
    output: list[str] = []
    index = 0
    while index < len(body):
        if body[index] == "\\" and index + 1 < len(body):
            index += 1
            output.append(replacements.get(body[index], body[index]))
        else:
            output.append(body[index])
        index += 1
    return "".join(output)


def _parse_sql_value(token: str):
    token = token.strip()
    if token.upper() == "NULL":
        return None
    if len(token) >= 2 and token[0] == token[-1] == "'":
        return _unescape_mysql_string(token)
    try:
        if re.fullmatch(r"[+-]?\d+", token):
            return int(token)
        return float(token)
    except ValueError as exc:
        raise ValueError(f"unsupported SQL value: {token[:80]}") from exc


def parse_insert_statement(statement: str) -> Iterator[dict]:
    """Parse one ``fact_mineral`` INSERT statement into dictionaries."""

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
def _open_sql_source(path: str | Path, entry: str | None = None) -> Iterator[tuple[TextIO, str]]:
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
                if Path(name).name.casefold() == "fact_mineral.sql"
            ]
            if len(candidates) != 1:
                raise ValueError(
                    "zip must contain exactly one fact_mineral.sql, or specify --entry"
                )
            selected = candidates[0]
        with archive.open(selected) as binary:
            import io

            with io.TextIOWrapper(binary, encoding="utf-8-sig", errors="strict") as stream:
                yield stream, f"{source_path.name}!{selected}"


def iter_sql_rows(path: str | Path, *, entry: str | None = None) -> Iterator[tuple[dict, str]]:
    """Yield raw rows and a source label from a SQL file or ZIP member."""

    with _open_sql_source(path, entry) as (stream, source_label):
        for statement in _iter_insert_statements(stream):
            for row in parse_insert_statement(statement):
                yield row, source_label


def _clean_text(value, *, name: str, maximum: int, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"{name} is required")
        return None
    cleaned = str(value).strip()
    if not cleaned:
        if required:
            raise ValueError(f"{name} is required")
        return None
    if len(cleaned) > maximum:
        raise ValueError(f"{name} exceeds {maximum} characters")
    return cleaned


def _integer(value, *, name: str, required: bool = False) -> int | None:
    if value is None or value == "":
        if required:
            raise ValueError(f"{name} is required")
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    return parsed


def _number(value, *, name: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be finite")
    return parsed


def _timestamp(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {value}") from exc


def normalize_mineral_row(row: dict, *, source_file: str | None = None) -> dict:
    """Normalize either known export schema into the serving-table contract."""

    year_value = row.get("data_year") if row.get("data_year") is not None else row.get("year")
    year = _integer(year_value, name="year", required=True)
    if year is None or year < 1800 or year > 2200:
        raise ValueError("year must be between 1800 and 2200")
    commodity = _clean_text(row.get("commodity"), name="commodity", maximum=160, required=True)
    country = _clean_text(row.get("country"), name="country", maximum=160, required=True)
    source = _clean_text(row.get("source"), name="source", maximum=255, required=True)
    metric_type = _clean_text(
        row.get("metric_type") or "value", name="metric_type", maximum=20, required=True
    )
    assert commodity is not None and country is not None and source is not None and metric_type is not None
    commodity = commodity.upper()
    natural = "\x1f".join((str(year), commodity.casefold(), country.casefold(), metric_type.casefold()))
    record_key = hashlib.sha256(natural.encode("utf-8")).hexdigest()
    source_record_id = row.get("record_id")
    if not source_record_id:
        source_record_id = f"legacy_{record_key[:24]}"

    return {
        "record_key": record_key,
        "source_record_id": _clean_text(
            source_record_id, name="source_record_id", maximum=96, required=True
        ),
        "year": year,
        "report_year": _integer(row.get("report_year"), name="report_year"),
        "commodity": commodity,
        "country": country,
        "metric_type": metric_type.casefold(),
        "production": _number(row.get("production"), name="production"),
        "production_unit": _clean_text(
            row.get("production_unit"), name="production_unit", maximum=160
        ),
        "reserves": _number(row.get("reserves"), name="reserves"),
        "reserves_unit": _clean_text(
            row.get("reserves_unit"), name="reserves_unit", maximum=160
        ),
        "source": source,
        "source_type": _clean_text(row.get("source_type"), name="source_type", maximum=60),
        "source_detail": _clean_text(
            row.get("source_detail"), name="source_detail", maximum=500
        ),
        "extraction_method": _clean_text(
            row.get("extraction_method"), name="extraction_method", maximum=60
        ),
        "confidence": _clean_text(row.get("confidence"), name="confidence", maximum=20),
        "issue_note": _clean_text(row.get("issue_note"), name="issue_note", maximum=500),
        "source_file": _clean_text(source_file, name="source_file", maximum=512),
        "source_created_at": _timestamp(row.get("created_at")),
        "source_updated_at": _timestamp(row.get("updated_at")),
    }


def _is_unknown_unit(value: str | None) -> bool:
    return str(value or "").strip().casefold() in UNKNOWN_UNITS


def _merge_fact(existing: MineralFact, incoming: dict) -> bool:
    changed = False
    for field in MODEL_FIELDS:
        value = incoming.get(field)
        current = getattr(existing, field)
        if field in {"production_unit", "reserves_unit"}:
            if _is_unknown_unit(value) and not _is_unknown_unit(current):
                continue
        if field == "source_detail" and current and str(current).startswith("http"):
            if not value or not str(value).startswith("http"):
                continue
        if value is not None and current != value:
            setattr(existing, field, value)
            changed = True
    if changed:
        existing.updated_at = datetime.utcnow()
    return changed


def import_mineral_file(
    path: str | Path,
    *,
    entry: str | None = None,
    commit: bool = False,
    session_factory=get_session,
) -> dict:
    """Validate a mineral SQL export and optionally upsert normalized rows."""

    rows_by_key: dict[str, dict] = {}
    errors: list[dict] = []
    parsed = 0
    duplicates = 0
    for raw_row, source_label in iter_sql_rows(path, entry=entry):
        parsed += 1
        try:
            normalized = normalize_mineral_row(raw_row, source_file=source_label)
        except ValueError as exc:
            if len(errors) < 25:
                errors.append({"row": parsed, "error": str(exc)})
            continue
        if normalized["record_key"] in rows_by_key:
            duplicates += 1
        rows_by_key[normalized["record_key"]] = normalized

    result = {
        "status": "invalid" if errors else ("committed" if commit else "validated"),
        "mode": "commit" if commit else "validate-only",
        "source": str(Path(path)),
        "parsedCount": parsed,
        "validCount": len(rows_by_key),
        "invalidCount": parsed - len(rows_by_key) - duplicates,
        "duplicateCount": duplicates,
        "insertedCount": 0,
        "updatedCount": 0,
        "unchangedCount": 0,
        "errors": errors,
    }
    if errors or not commit:
        return result

    with session_factory() as session:
        MineralFact.__table__.create(bind=session.get_bind(), checkfirst=True)
        existing_by_key: dict[str, MineralFact] = {}
        keys = list(rows_by_key)
        # Stay below SQLite's default bind-parameter limit while also keeping
        # MySQL packets modest.
        for start in range(0, len(keys), 400):
            chunk = keys[start:start + 400]
            for fact in session.exec(
                select(MineralFact).where(MineralFact.record_key.in_(chunk))
            ).all():
                existing_by_key[fact.record_key] = fact

        for record_key, payload in rows_by_key.items():
            existing = existing_by_key.get(record_key)
            if existing is None:
                session.add(MineralFact(**payload))
                result["insertedCount"] += 1
            elif _merge_fact(existing, payload):
                session.add(existing)
                result["updatedCount"] += 1
            else:
                result["unchangedCount"] += 1
        session.commit()
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate or import fact_mineral SQL rows without executing attachment DDL."
    )
    parser.add_argument("path", help="Path to a .sql file or ZIP containing fact_mineral.sql")
    parser.add_argument("--entry", help="Explicit SQL member path when importing a ZIP")
    parser.add_argument(
        "--commit",
        action="store_true",
        help="Write normalized rows to DATABASE_URL; without this flag validation is read-only",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        result = import_mineral_file(
            arguments.path,
            entry=arguments.entry,
            commit=arguments.commit,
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
    "import_mineral_file",
    "iter_sql_rows",
    "normalize_mineral_row",
    "parse_insert_statement",
]
