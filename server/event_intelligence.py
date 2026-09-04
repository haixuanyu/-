"""Authoritative event ingestion and evidence-oriented anomaly attribution."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import socket
import statistics
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, urljoin, urlsplit
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree

import httpx
from dotenv import load_dotenv

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

load_dotenv(resource_root() / ".env")

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    BeautifulSoup = None

try:
    from server.event_store import EventStore, get_event_store
except ImportError:  # pragma: no cover
    from event_store import EventStore, get_event_store


logger = logging.getLogger(__name__)
HISTORY_START = date(2021, 1, 1)
UCDP_GED_CSV_URL = "https://ucdp.uu.se/downloads/ged/ged251-csv.zip"
UCDP_GED_SOURCE_URL = "https://ucdp.uu.se/downloads/ged/ged251.pdf"


SOURCE_CATALOG: dict[str, dict[str, Any]] = {
    "gdacs": {"label": "GDACS", "quality": 1.0, "group": "disaster", "route": "direct", "timeout": 25, "version": "api-v1-static-2026"},
    "usgs_earthquake": {"label": "USGS 地震目录", "quality": 1.0, "group": "disaster", "route": "direct", "version": "fdsn-geojson-v1"},
    "nws_alerts": {"label": "NOAA/NWS 预警", "quality": 1.0, "group": "disaster", "route": "direct", "version": "alerts-v1"},
    "marad": {"label": "MARAD 海事安全公告", "quality": 0.85, "group": "policy", "route": "auto"},
    "nga_navwarnings": {"label": "NGA 海事警告", "quality": 1.0, "group": "policy", "route": "auto", "version": "broadcast-warn-v1"},
    "ofac": {"label": "OFAC 制裁行动", "quality": 0.85, "group": "policy", "route": "auto"},
    "reliefweb": {"label": "ReliefWeb", "quality": 0.85, "group": "news", "route": "auto", "optionalEnv": "RELIEFWEB_APPNAME"},
    "ucdp": {"label": "UCDP", "quality": 1.0, "group": "policy", "route": "auto", "optionalEnv": ("UCDP_API_TOKEN", "UCDP_CSV_URL")},
    "firms": {"label": "NASA FIRMS", "quality": 1.0, "group": "disaster", "route": "direct", "optionalEnv": "NASA_FIRMS_MAP_KEY"},
}

COMMODITY_TERMS = {
    "crude_oil": ("oil", "crude", "petroleum", "原油", "石油", "opec", "tanker", "lng", "energy"),
    "natural_gas": ("natural gas", "lng", "天然气", "pipeline", "管道", "energy"),
    "corn": ("corn", "maize", "玉米", "grain", "粮食", "crop"),
    "soybean": ("soy", "soybean", "大豆", "oilseed", "crop"),
    "iron_ore": ("iron ore", "steel", "铁矿", "铁矿石", "钢铁", "bulk carrier"),
}
ROUTE_TERMS = {
    "suez": ("suez", "苏伊士", "egypt"), "panama": ("panama canal", "巴拿马运河"),
    "hormuz": ("hormuz", "霍尔木兹", "persian gulf"), "bab_el_mandeb": ("bab el-mandeb", "曼德海峡", "red sea", "红海"),
    "black_sea": ("black sea", "黑海", "ukraine", "乌克兰"), "malacca": ("malacca", "马六甲"),
}
ROUTE_BOUNDS = {
    # Conservative boxes around the named maritime chokepoints. Coordinates
    # add only a route hint; the evidence gate still requires an official
    # precise hit or independent corroboration.
    "suez": (31.5, 33.0, 29.5, 31.8),
    "panama": (-80.5, -79.3, 8.4, 9.6),
    "hormuz": (54.5, 59.5, 24.0, 28.5),
    "bab_el_mandeb": (41.5, 45.5, 11.0, 15.5),
    "black_sea": (27.0, 42.5, 40.0, 47.5),
    "malacca": (98.0, 105.5, -1.0, 8.5),
}
MECHANISM_TERMS = {
    "supply_disruption": ("closure", "closed", "blocked", "attack", "war", "sanction", "strike", "停运", "封锁", "袭击", "战争", "制裁"),
    "weather_damage": ("drought", "flood", "storm", "earthquake", "wildfire", "干旱", "洪水", "风暴", "地震", "山火"),
    "trade_restriction": ("export ban", "tariff", "restriction", "embargo", "出口禁令", "关税", "限制", "禁运"),
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value) / (1000 if float(value) > 10_000_000_000 else 1), timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        result = datetime.fromisoformat(text)
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except ValueError:
        return None


def _event(source_id: str, external_id: Any, *, event_type: str, title: Any, published_at: Any, source_url: str | None, raw: Any, summary: Any = "", severity: Any = "unknown", country: Any = None, iso3: Any = None, longitude: Any = None, latitude: Any = None, starts_at: Any = None, ends_at: Any = None) -> dict[str, Any]:
    spec = SOURCE_CATALOG[source_id]
    if isinstance(source_url, dict):
        source_url = source_url.get("report") or source_url.get("details") or source_url.get("url")
    return {
        "sourceId": source_id, "externalId": str(external_id), "eventType": event_type,
        "sourceVersion": str(spec.get("version") or "v1"),
        "title": str(title or spec["label"]).strip(), "summary": str(summary or "").strip()[:4000],
        "publishedAt": (_parse_time(published_at) or _parse_time(starts_at) or _utc_now()).isoformat(),
        "startsAt": _parse_time(starts_at).isoformat() if _parse_time(starts_at) else None,
        "endsAt": _parse_time(ends_at).isoformat() if _parse_time(ends_at) else None,
        "severity": str(severity or "unknown"), "sourceQuality": spec["quality"], "country": country,
        "iso3": iso3, "longitude": float(longitude) if longitude not in (None, "") else None,
        "latitude": float(latitude) if latitude not in (None, "") else None,
        "sourceUrl": source_url, "rawPayload": raw, "fetchedAt": _utc_now().isoformat(),
    }


def parse_gdacs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    for feature in payload.get("features") or []:
        props, geometry = feature.get("properties") or {}, feature.get("geometry") or {}
        coords = geometry.get("coordinates") or [None, None]
        if coords and isinstance(coords[0], list):
            coords = coords[0][0] if coords[0] and isinstance(coords[0][0], list) else coords[0]
        event_id = props.get("eventid") or feature.get("id") or props.get("episodeid")
        if not event_id:
            continue
        results.append(_event("gdacs", event_id, event_type=f"disaster:{str(props.get('eventtype') or 'unknown').lower()}", title=props.get("name") or props.get("eventname"), summary=props.get("description") or props.get("htmldescription"), published_at=props.get("fromdate"), starts_at=props.get("fromdate"), ends_at=props.get("todate"), severity=props.get("alertlevel") or props.get("alertscore"), country=props.get("country"), iso3=props.get("iso3"), longitude=coords[0] if len(coords) > 1 else None, latitude=coords[1] if len(coords) > 1 else None, source_url=props.get("url") or props.get("urlreport"), raw=feature))
    return results


def parse_usgs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    for feature in payload.get("features") or []:
        props, coords = feature.get("properties") or {}, (feature.get("geometry") or {}).get("coordinates") or [None, None]
        event_id = feature.get("id") or props.get("code")
        if not event_id:
            continue
        results.append(_event("usgs_earthquake", event_id, event_type="disaster:earthquake", title=props.get("title") or props.get("place"), summary=f"Magnitude {props.get('mag')} · {props.get('place') or ''}", published_at=props.get("time"), severity=props.get("alert") or props.get("sig") or props.get("mag"), longitude=coords[0], latitude=coords[1], source_url=props.get("url") or props.get("detail"), raw=feature))
    return results


def parse_nws(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    for feature in payload.get("features") or []:
        props = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        lon = lat = None
        try:
            first = coords[0][0] if geometry.get("type") == "Polygon" else coords[0][0][0]
            lon, lat = first[0], first[1]
        except (IndexError, TypeError):
            pass
        event_id = feature.get("id") or props.get("id")
        if not event_id:
            continue
        results.append(_event("nws_alerts", event_id, event_type="weather_alert", title=props.get("headline") or props.get("event"), summary=props.get("description"), published_at=props.get("sent") or props.get("effective"), starts_at=props.get("onset") or props.get("effective"), ends_at=props.get("ends") or props.get("expires"), severity=props.get("severity"), country="United States", iso3="USA", longitude=lon, latitude=lat, source_url=props.get("@id") or feature.get("id"), raw=feature))
    return results


def parse_official_actions(source_id: str, html: str, base_url: str, event_type: str) -> list[dict[str, Any]]:
    if BeautifulSoup is None:
        return []
    soup, results, seen = BeautifulSoup(html, "html.parser"), [], set()
    for link in soup.select("main a[href], article a[href], .view-content a[href]"):
        title = " ".join(link.get_text(" ", strip=True).split())
        href = urljoin(base_url, link.get("href") or "")
        if source_id == "marad" and not re.search(r"/msci/20\d{2}-", href):
            continue
        if source_id == "ofac" and not re.search(r"/recent-actions/20\d{2}", href):
            continue
        if len(title) < 8 or href in seen:
            continue
        context = link.parent.get_text(" ", strip=True) if link.parent else title
        match = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})|([A-Z][a-z]+\s+\d{1,2},\s+20\d{2})", context)
        published = match.group(0) if match else _utc_now().date().isoformat()
        try:
            if match and match.group(4):
                published = datetime.strptime(match.group(4), "%B %d, %Y").replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            pass
        seen.add(href)
        external = hashlib.sha256(href.encode()).hexdigest()[:24]
        results.append(_event(source_id, external, event_type=event_type, title=title, summary=context, published_at=published, source_url=href, raw={"title": title, "url": href, "context": context}))
    return results[:250]


def parse_marad_feed(content: bytes) -> list[dict[str, Any]]:
    root, results = ElementTree.fromstring(content), []
    for item in root.findall(".//item"):
        value = lambda name: "".join(item.findtext(name, default="")).strip()
        title, link = value("title"), value("link")
        if not title or not link:
            continue
        published = value("pubDate")
        try:
            published = parsedate_to_datetime(published).astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            pass
        results.append(_event("marad", hashlib.sha256(link.encode()).hexdigest()[:24], event_type="maritime_security", title=title, summary=value("description"), published_at=published, source_url=link, raw={"title": title, "link": link, "published": published, "description": value("description")}))
    return results


def parse_marad_search_feed(content: bytes) -> list[dict[str, Any]]:
    root, results = ElementTree.fromstring(content), []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        query = dict(parse_qsl(urlsplit(link).query, keep_blank_values=True))
        target = str(query.get("url") or link)
        if not re.search(r"maritime\.dot\.gov/(msci|taxonomy/term/441)", target, re.I):
            continue
        published = (item.findtext("pubDate") or "").strip()
        try:
            published = parsedate_to_datetime(published).astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            pass
        results.append(_event("marad", hashlib.sha256(target.encode()).hexdigest()[:24], event_type="maritime_security", title=title, summary=item.findtext("description") or "", published_at=published, source_url=target, raw={"title": title, "indexedUrl": link, "sourceUrl": target, "published": published}))
    return results


def parse_nga_warnings(payload: list[Any]) -> list[dict[str, Any]]:
    results = []
    for row in payload or []:
        if not isinstance(row, list) or len(row) < 5:
            continue
        area, number, year, kind, text, issued = row[:6]
        body = str(text or "").strip()
        if not body:
            continue
        published = str(issued or "").strip()
        try:
            published = datetime.strptime(published, "%d%H%MZ %b %Y").replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            published = _utc_now().isoformat()
        coordinates = re.search(r"(\d{1,2})-(\d{2}\.\d+)([NS])\s+(\d{1,3})-(\d{2}\.\d+)([EW])", body)
        lat = lon = None
        if coordinates:
            lat = (float(coordinates.group(1)) + float(coordinates.group(2)) / 60) * (-1 if coordinates.group(3) == "S" else 1)
            lon = (float(coordinates.group(4)) + float(coordinates.group(5)) / 60) * (-1 if coordinates.group(6) == "W" else 1)
        title = body.splitlines()[0][:180]
        external = f"{area}-{year}-{number}-{kind}"
        results.append(_event("nga_navwarnings", external, event_type="maritime_security", title=f"NGA {area} {year}-{number} · {title}", summary=body, published_at=published, source_url="https://msi.nga.mil/NavWarnings", severity="active", longitude=lon, latitude=lat, raw={"area": area, "number": number, "year": year, "type": kind, "text": body, "issued": issued}))
    return results


def parse_ucdp_rows(rows: Iterable[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """Normalize a versioned UCDP GED table without trusting row order."""
    results = []
    for row in rows:
        event_id = row.get("id") or row.get("id_event") or row.get("event_id")
        if event_id is None:
            continue
        event_date = row.get("date_start") or row.get("date_prec") or row.get("date")
        parsed_date = _parse_time(event_date)
        if not parsed_date or not start <= parsed_date.date() <= end:
            continue
        country = row.get("country") or row.get("country_name")
        title = f"{country or 'Conflict event'} · {row.get('type_of_violence') or row.get('violence_type') or ''}".strip(" ·")
        results.append(_event(
            "ucdp", event_id, event_type="armed_conflict", title=title,
            summary=row.get("source_article") or row.get("where_description") or row.get("adm_1") or "",
            published_at=event_date, starts_at=row.get("date_start") or event_date,
            ends_at=row.get("date_end"), severity=row.get("best") or row.get("deaths_civilians"),
            country=country, iso3=row.get("country_id") or row.get("iso3"),
            longitude=row.get("longitude"), latitude=row.get("latitude"),
            source_url=row.get("source_article") or UCDP_GED_SOURCE_URL, raw=row,
        ))
    return results


@dataclass(frozen=True)
class Adapter:
    source_id: str
    fetch: Callable[[httpx.Client, date, date], list[dict[str, Any]]]


def _gdacs(client: httpx.Client, start: date, end: date) -> list[dict[str, Any]]:
    base = os.getenv("GDACS_API_URL", "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH")
    try:
        events: list[dict[str, Any]] = []
        for page_number in range(1, 51):
            try:
                response = client.get(base, params={
                    "eventlist": "EQ;TC;FL;VO;WF;DR",
                    "fromDate": f"{start.isoformat()}T00:00:00Z", "toDate": f"{end.isoformat()}T23:59:59Z",
                    "alertlevel": "red;orange;green", "pageSize": 100, "pageNumber": page_number,
                }, timeout=8)
                response.raise_for_status()
                page = parse_gdacs(response.json())
            except Exception:
                # A later page timing out must not discard the pages already
                # received from this source/window.
                if events:
                    return events
                raise
            events.extend(page)
            if len(page) < 100:
                break
        return events
    except Exception as api_error:
        # GDACS publishes the same GeoJSON family on its static data host.
        # It is served by a different edge and is often reachable when the
        # search API is slow or blocked on a regional network.
        results, static_errors = [], []

        def fetch_static(kind: str) -> list[dict[str, Any]]:
            response = client.get(f"https://data.gdacs.org/contentdata/xml/gdacs{kind}.geojson", timeout=15)
            response.raise_for_status()
            return parse_gdacs(response.json())

        # The six official GeoJSON families are independent.  Fetch them in
        # parallel so one slow event type does not consume six sequential
        # timeout windows during historical backfill.
        executor = ThreadPoolExecutor(max_workers=6)
        futures = {executor.submit(fetch_static, kind): kind for kind in ("EQ", "TC", "FL", "VO", "WF", "DR")}
        try:
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception as exc:
                    static_errors.append(exc)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        filtered = []
        for event in results:
            timestamp = _parse_time(event.get("publishedAt") or event.get("startsAt"))
            if timestamp and start <= timestamp.date() <= end:
                filtered.append(event)
        if filtered or results:
            return filtered
        raise api_error if not static_errors else static_errors[-1]


def _usgs(client: httpx.Client, start: date, end: date) -> list[dict[str, Any]]:
    response = client.get("https://earthquake.usgs.gov/fdsnws/event/1/query", params={"format": "geojson", "starttime": start.isoformat(), "endtime": end.isoformat(), "minmagnitude": os.getenv("USGS_MIN_MAGNITUDE", "4.5"), "orderby": "time", "limit": 20000})
    response.raise_for_status()
    return parse_usgs(response.json())


def _nws(client: httpx.Client, _start: date, _end: date) -> list[dict[str, Any]]:
    response = client.get("https://api.weather.gov/alerts/active", headers={"User-Agent": os.getenv("NWS_USER_AGENT", "wuziditu/1.0 contact@example.invalid")})
    response.raise_for_status()
    return parse_nws(response.json())


def _marad(client: httpx.Client, start: date, end: date) -> list[dict[str, Any]]:
    # The table page intermittently returns 403 to non-browser clients. The
    # official Drupal taxonomy listing contains the same advisory records and
    # paginates historical entries, so use it as an independent fallback.
    page_count = 12 if (end - start).days > 90 else 2
    try:
        feed = client.get("https://www.maritime.dot.gov/taxonomy/term/441/feed")
        feed.raise_for_status()
        feed_results = parse_marad_feed(feed.content)
        if feed_results and (end - start).days <= 90:
            return feed_results
    except Exception:
        feed_results = []
    urls = ["https://www.maritime.dot.gov/msci-advisories"] + [
        f"https://www.maritime.dot.gov/taxonomy/term/441?page={page}" for page in range(0, page_count)
    ]
    results, seen = list(feed_results), {item["sourceUrl"] for item in feed_results}
    last_error: Exception | None = None
    for url in urls:
        try:
            response = client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; WuzidituEvidenceBot/1.0)"})
            response.raise_for_status()
            for item in parse_official_actions("marad", response.text, url, "maritime_security"):
                if item["sourceUrl"] not in seen:
                    seen.add(item["sourceUrl"]); results.append(item)
        except Exception as exc:
            last_error = exc
    if not results and last_error:
        for endpoint in ("https://www.bing.com/news/search", "https://www.bing.com/search"):
            try:
                response = client.get(endpoint, params={"q": "site:maritime.dot.gov/msci Maritime Advisory Red Sea Black Sea Hormuz piracy", "format": "rss"})
                response.raise_for_status()
                results.extend(parse_marad_search_feed(response.content))
            except Exception:
                continue
        if not results:
            raise last_error
    return results


def _nga_navwarnings(client: httpx.Client, _start: date, _end: date) -> list[dict[str, Any]]:
    url = "https://msi.nga.mil/api/publications/broadcast-warn/current-warnings"
    response = client.get(url); response.raise_for_status()
    return parse_nga_warnings(response.json())


def _ofac(client: httpx.Client, _start: date, _end: date) -> list[dict[str, Any]]:
    url = "https://ofac.treasury.gov/recent-actions/sanctions-list-updates"
    response = client.get(url); response.raise_for_status()
    return parse_official_actions("ofac", response.text, url, "sanctions")


def _reliefweb(client: httpx.Client, start: date, end: date) -> list[dict[str, Any]]:
    appname = os.getenv("RELIEFWEB_APPNAME", "").strip()
    if not appname:
        return []
    body = {"appname": appname, "limit": 500, "filter": {"field": "date.created", "value": {"from": f"{start.isoformat()}T00:00:00+00:00", "to": f"{end.isoformat()}T23:59:59+00:00"}}, "fields": {"include": ["id", "title", "date", "url", "body", "country", "disaster_type"]}}
    response = client.post("https://api.reliefweb.int/v2/reports", json=body); response.raise_for_status()
    results = []
    for row in response.json().get("data") or []:
        fields = row.get("fields") or {}
        countries = fields.get("country") or []
        results.append(_event("reliefweb", row.get("id"), event_type="humanitarian_report", title=fields.get("title"), summary=fields.get("body"), published_at=(fields.get("date") or {}).get("created"), country=countries[0].get("name") if countries else None, iso3=countries[0].get("iso3") if countries else None, source_url=fields.get("url"), raw=row))
    return results


def _ucdp(client: httpx.Client, start: date, end: date) -> list[dict[str, Any]]:
    token = os.getenv("UCDP_API_TOKEN", "").strip()
    csv_url = os.getenv("UCDP_CSV_URL", "").strip()
    if token:
        url = os.getenv("UCDP_API_URL", "https://ucdpapi.pcr.uu.se/api/gedevents/24.1")
        response = client.get(url, params={"StartDate": start.isoformat(), "EndDate": end.isoformat(), "pagesize": 1000}, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("Result") or payload.get("result") or payload.get("data") or []
    else:
        csv_url = csv_url or UCDP_GED_CSV_URL
        response = client.get(csv_url); response.raise_for_status()
        content = response.content
        if content[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv") and not name.endswith("/")]
                if not csv_names:
                    raise ValueError("UCDP GED 压缩包中没有 CSV")
                content = archive.read(csv_names[0])
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        rows = csv.DictReader(io.StringIO(text))
    return parse_ucdp_rows(rows, start, end)


def _firms(client: httpx.Client, _start: date, _end: date) -> list[dict[str, Any]]:
    key = os.getenv("NASA_FIRMS_MAP_KEY", "").strip()
    if not key:
        return []
    url = f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/VIIRS_SNPP_NRT/world/1"
    response = client.get(url); response.raise_for_status()
    results = []
    for index, row in enumerate(csv.DictReader(io.StringIO(response.text))):
        acquired = f"{row.get('acq_date', '')}T{str(row.get('acq_time') or '0000').zfill(4)[:2]}:{str(row.get('acq_time') or '0000').zfill(4)[2:]}:00+00:00"
        external = f"{row.get('latitude')}:{row.get('longitude')}:{row.get('acq_date')}:{row.get('acq_time')}:{row.get('satellite')}"
        results.append(_event("firms", external, event_type="disaster:wildfire_hotspot", title=f"NASA FIRMS fire hotspot · {row.get('country_id') or 'global'}", summary=f"FRP {row.get('frp')} · confidence {row.get('confidence')}", published_at=acquired, severity=row.get("frp") or row.get("confidence"), country=row.get("country_id"), longitude=row.get("longitude"), latitude=row.get("latitude"), source_url="https://firms.modaps.eosdis.nasa.gov/map/", raw=row))
        if index >= 19999:
            break
    return results


ADAPTERS = {item.source_id: item for item in (
    Adapter("gdacs", _gdacs), Adapter("usgs_earthquake", _usgs), Adapter("nws_alerts", _nws),
    Adapter("marad", _marad), Adapter("nga_navwarnings", _nga_navwarnings), Adapter("ofac", _ofac), Adapter("reliefweb", _reliefweb),
    Adapter("ucdp", _ucdp), Adapter("firms", _firms),
)}


class EventIngestionService:
    def __init__(self, store: EventStore | None = None, client_factory: Callable[..., httpx.Client] = httpx.Client) -> None:
        self.store = store or get_event_store()
        self.client_factory = client_factory
        self.proxy = os.getenv("NEWS_PROXY", "").strip() or None
        self.timeout = max(3, min(30, int(os.getenv("EVENT_SOURCE_TIMEOUT", "12"))))

    def _client(self, route: str, *, fallback_proxy: bool = False, timeout_seconds: int | None = None) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(timeout_seconds or self.timeout), "follow_redirects": True, "trust_env": False, "headers": {"Accept": "application/geo+json, application/json, text/html;q=0.9"}}
        # `auto` genuinely probes direct first, then the configured SOCKS/HTTP
        # route.  Treating it as proxy-only made a proxy-side 403 look like a
        # source outage and prevented official portals reachable directly
        # from being ingested.
        use_proxy = route == "proxy" or (route in {"direct", "auto"} and fallback_proxy)
        if use_proxy and self.proxy:
            kwargs["proxy"] = self.proxy
        return self.client_factory(**kwargs)

    def collect_source(self, source_id: str, *, start: date | None = None, end: date | None = None, force: bool = False) -> dict[str, Any]:
        spec, adapter = SOURCE_CATALOG[source_id], ADAPTERS.get(source_id)
        if adapter is None:
            return {"sourceId": source_id, "status": "optional_not_implemented", "candidateCount": 0, "acceptedCount": 0}
        optional_env = spec.get("optionalEnv")
        optional_names = optional_env if isinstance(optional_env, tuple) else (optional_env,) if optional_env else ()
        # The public, versioned UCDP GED archive is available for an explicit
        # manual backfill without credentials. Keep scheduled collection
        # opt-in, because repeatedly downloading the full archive is wasteful.
        ucdp_manual_backfill = source_id == "ucdp" and force
        if optional_names and not any(os.getenv(name, "").strip() for name in optional_names) and not ucdp_manual_backfill:
            return {"sourceId": source_id, "status": "not_configured", "candidateCount": 0, "acceptedCount": 0}
        if self.store.circuit_open(source_id) and not force:
            return {**self.store.get_source_health(source_id), "servedFromCache": True}
        start, end = start or max(HISTORY_START, date.today() - timedelta(days=7)), end or date.today()
        route = str(spec.get("route") or "auto")
        started = time.monotonic()
        last_error: Exception | None = None
        last_route = "direct"
        for attempt in range(2):
            try:
                use_proxy = route == "proxy" or (route in {"direct", "auto"} and attempt > 0)
                last_route = "proxy" if self.proxy and use_proxy else "direct"
                with self._client(route, fallback_proxy=attempt > 0, timeout_seconds=int(spec.get("timeout") or self.timeout)) as client:
                    events = adapter.fetch(client, start, end)
                result = self.store.upsert_events(events)
                latency = int((time.monotonic() - started) * 1000)
                self.store.record_source_success(source_id, latency_ms=latency, candidate_count=len(events), accepted_count=result["accepted"], route=last_route)
                return {"sourceId": source_id, "status": "normal", "candidateCount": len(events), "acceptedCount": result["accepted"], **result, "latencyMs": latency}
            except Exception as exc:  # source isolation is intentional
                last_error = exc
                if attempt == 0:
                    time.sleep(0.2)
        latency = int((time.monotonic() - started) * 1000)
        self.store.record_source_failure(source_id, latency_ms=latency, route=last_route, error=last_error or "unknown")
        return {**self.store.get_source_health(source_id), "servedFromCache": True}

    def collect_group(self, group: str, *, start: date | None = None, end: date | None = None, force: bool = False) -> list[dict[str, Any]]:
        owner = f"{socket.gethostname()}:{os.getpid()}"
        lock_name = f"events:{group}"
        if not self.store.acquire_lock(lock_name, owner, ttl_seconds=900):
            return [{"sourceId": group, "status": "locked"}]
        try:
            source_ids = [source_id for source_id, spec in SOURCE_CATALOG.items() if spec.get("group") == group]
            # Fetch sources concurrently but keep their writes idempotent in
            # EventStore.  A slow MARAD page must not postpone the independent
            # NGA or OFAC result for the same cadence group.
            if len(source_ids) <= 1:
                return [self.collect_source(source_ids[0], start=start, end=end, force=force)] if source_ids else []
            results: dict[str, dict[str, Any]] = {}
            executor = ThreadPoolExecutor(max_workers=min(6, len(source_ids)))
            futures = {
                executor.submit(self.collect_source, source_id, start=start, end=end, force=force): source_id
                for source_id in source_ids
            }
            try:
                for future in as_completed(futures):
                    source_id = futures[future]
                    try:
                        results[source_id] = future.result()
                    except Exception as exc:  # one adapter never cancels its peers
                        logger.warning("event source %s failed outside adapter boundary: %s", source_id, type(exc).__name__)
                        self.store.record_source_failure(source_id, latency_ms=0, route="auto", error=exc)
                        results[source_id] = {**self.store.get_source_health(source_id), "servedFromCache": True}
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            return [results[source_id] for source_id in source_ids if source_id in results]
        finally:
            self.store.release_lock(lock_name, owner)

    def backfill(self, *, start: date = HISTORY_START, end: date | None = None, source_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        end = end or date.today()
        selected = list(source_ids or ("gdacs", "usgs_earthquake", "marad", "ofac", "reliefweb", "ucdp"))
        results = []
        for source_id in selected:
            # Chunk large structured catalog requests to preserve successful pages.
            if source_id in {"gdacs", "usgs_earthquake"}:
                cursor = start
                while cursor <= end:
                    chunk_end = min(end, cursor + timedelta(days=89))
                    results.append(self.collect_source(source_id, start=cursor, end=chunk_end, force=True))
                    cursor = chunk_end + timedelta(days=1)
            else:
                results.append(self.collect_source(source_id, start=start, end=end, force=True))
        return results


def robust_anomalies(records: list[dict[str, Any]], *, z_threshold: float = 2.0, mad_threshold: float = 3.5) -> list[dict[str, Any]]:
    values = [float(row["value"]) for row in records if row.get("value") is not None and math.isfinite(float(row["value"]))]
    if len(values) < 3:
        return []
    mean, std = statistics.mean(values), statistics.stdev(values)
    median = statistics.median(values)
    mad = statistics.median(abs(value - median) for value in values)
    output = []
    for row in records:
        try:
            value = float(row["value"])
        except (KeyError, TypeError, ValueError):
            continue
        z = (value - mean) / std if std else 0.0
        robust_z = 0.6745 * (value - median) / mad if len(values) >= 24 and mad else 0.0
        if abs(z) >= z_threshold or (len(values) >= 24 and abs(robust_z) >= mad_threshold):
            output.append({**row, "zScore": round(z, 3), "madScore": round(robust_z, 3), "direction": "up" if value >= median else "down"})
    return output


def infer_event_impacts(event: dict[str, Any]) -> list[dict[str, Any]]:
    text = f"{event.get('title','')} {event.get('summary','')} {event.get('country','')} {event.get('eventType','')} {event.get('severity','')}".lower()
    routes = [key for key, terms in ROUTE_TERMS.items() if any(term in text for term in terms)]
    try:
        longitude, latitude = float(event.get("longitude")), float(event.get("latitude"))
    except (TypeError, ValueError):
        longitude = latitude = None
    if longitude is not None and latitude is not None:
        for route, (min_lon, max_lon, min_lat, max_lat) in ROUTE_BOUNDS.items():
            if route not in routes and min_lon <= longitude <= max_lon and min_lat <= latitude <= max_lat:
                routes.append(route)
    mechanisms = [key for key, terms in MECHANISM_TERMS.items() if any(term in text for term in terms)]
    impacts = []
    for commodity, terms in COMMODITY_TERMS.items():
        matched = [term for term in terms if term in text]
        if matched or (routes and commodity in {"crude_oil", "natural_gas", "corn", "soybean", "iron_ore"}):
            confidence = min(0.95, 0.55 + 0.08 * len(matched) + 0.06 * len(routes) + 0.05 * len(mechanisms))
            impacts.append({"commodity": commodity, "confidence": round(confidence, 2), "routes": routes, "mechanisms": mechanisms or ["supply_disruption"], "expectedDirection": "up"})
    return sorted(impacts, key=lambda item: item["confidence"], reverse=True)


def event_search_terms(commodity: str) -> tuple[str, ...]:
    """Terms used only to narrow attribution candidates, never raw news."""
    values: list[str] = list(COMMODITY_TERMS.get(commodity, ()))
    for terms in ROUTE_TERMS.values():
        values.extend(terms)
    return tuple(dict.fromkeys(value for value in values if len(str(value)) >= 2))


def merge_anomaly_windows(anomalies: Iterable[dict[str, Any]], *, span_days: int = 90) -> list[tuple[str, str]]:
    """Merge overlapping ±span windows before querying the event warehouse."""
    windows: list[tuple[datetime, datetime]] = []
    history_floor = datetime.combine(HISTORY_START, datetime.min.time(), tzinfo=timezone.utc)
    for anomaly in anomalies:
        timestamp = _parse_time(anomaly.get("period") or anomaly.get("date"))
        if not timestamp:
            continue
        windows.append((max(history_floor, timestamp - timedelta(days=span_days)), timestamp + timedelta(days=span_days)))
    windows.sort()
    merged: list[list[datetime]] = []
    for window_start, window_end in windows:
        if not merged or window_start > merged[-1][1] + timedelta(days=1):
            merged.append([window_start, window_end])
        else:
            merged[-1][1] = max(merged[-1][1], window_end)
    return [(window_start.isoformat(), window_end.isoformat()) for window_start, window_end in merged]


def score_event(event: dict[str, Any], anomaly: dict[str, Any], *, commodity: str, independent_sources: int = 1, _impact: dict[str, Any] | None = None) -> dict[str, Any] | None:
    impacts = {item["commodity"]: item for item in infer_event_impacts(event)} if _impact is None else {commodity: _impact}
    impact = impacts.get(commodity)
    if not impact:
        return None
    event_dt, anomaly_dt = _parse_time(event.get("publishedAt") or event.get("startsAt")), _parse_time(anomaly.get("period") or anomaly.get("date"))
    if not event_dt or not anomaly_dt:
        return None
    delta_days = abs((event_dt - anomaly_dt).days)
    temporal = max(0.0, 1.0 - delta_days / 90.0)
    source_quality = float(event.get("sourceQuality") or 0.65)
    geo = 1.0 if impact.get("routes") else 0.55 if event.get("country") else 0.25
    mechanism = min(1.0, 0.55 + 0.15 * len(impact.get("mechanisms") or []))
    corroboration = min(1.0, max(0, independent_sources - 1))
    score = 0.30 * source_quality + 0.25 * temporal + 0.20 * geo + 0.15 * mechanism + 0.10 * corroboration
    precise_official = source_quality >= 1.0 and (bool(impact.get("routes")) or impact["confidence"] >= 0.75)
    if score < 0.72 or not (independent_sources >= 2 or precise_official):
        return None
    return {"event": event, "score": round(score, 3), "components": {"sourceQuality": round(source_quality, 3), "temporal": round(temporal, 3), "geographyRoute": round(geo, 3), "mechanism": round(mechanism, 3), "corroboration": round(corroboration, 3)}, "mechanisms": impact["mechanisms"], "routes": impact["routes"], "expectedDirection": impact["expectedDirection"], "timeDistanceDays": delta_days}


def explain_anomalies(events: list[dict[str, Any]], anomalies: list[dict[str, Any]], commodity: str) -> list[dict[str, Any]]:
    # Build corroboration once per event set.  The previous implementation
    # rebuilt the full event-by-event similarity matrix for every anomaly;
    # with 1,000+ retained events and a long price history that turned a
    # local read into an accidental O(anomalies * events²) request.
    event_context: list[tuple[dict[str, Any], set[str], dict[str, dict[str, Any]]]] = []
    for event in events:
        tokens = set(re.findall(r"[\w\u4e00-\u9fff]{3,}", str(event.get("title") or "").lower()))
        impacts = {item["commodity"]: item for item in infer_event_impacts(event)}
        event_context.append((event, tokens, impacts))
    source_ids = [str(event.get("sourceId") or "unknown") for event, _tokens, _impacts in event_context]
    corroborating_sources: list[set[str]] = [{source_id} for source_id in source_ids]
    # Use an inverted token index to enumerate only title pairs sharing at
    # least one token.  Same-source pairs cannot increase the independent
    # source count and are skipped without changing the evidence gate.
    postings: dict[str, list[int]] = defaultdict(list)
    for index, (_event, tokens, _impacts) in enumerate(event_context):
        for token in tokens:
            postings[token].append(index)
    overlap_counts: dict[tuple[int, int], int] = defaultdict(int)
    for indexes in postings.values():
        for left_position, left_index in enumerate(indexes):
            for right_index in indexes[left_position + 1:]:
                if source_ids[left_index] != source_ids[right_index]:
                    overlap_counts[(left_index, right_index)] += 1
    for (left_index, right_index), overlap_count in overlap_counts.items():
        left_tokens, right_tokens = event_context[left_index][1], event_context[right_index][1]
        overlap = overlap_count / max(1, min(len(left_tokens), len(right_tokens)))
        if overlap >= 0.5:
            corroborating_sources[left_index].add(source_ids[right_index])
            corroborating_sources[right_index].add(source_ids[left_index])

    output = []
    for anomaly in anomalies:
        candidates = []
        for index, (event, _tokens, impacts) in enumerate(event_context):
            # Distinct sources with highly similar titles count as corroboration.
            sources = corroborating_sources[index]
            scored = score_event(event, anomaly, commodity=commodity, independent_sources=len(sources), _impact=impacts.get(commodity)) if commodity in impacts else None
            if scored:
                candidates.append(scored)
        candidates.sort(key=lambda item: item["score"], reverse=True)
        selected: list[dict[str, Any]] = []
        source_counts: defaultdict[str, int] = defaultdict(int)
        fingerprints: set[tuple[Any, ...]] = set()
        for candidate in candidates:
            event = candidate["event"]
            source_id = str(event.get("sourceId") or "unknown")
            fingerprint = (
                source_id, event.get("title"), event.get("publishedAt"),
                event.get("country"), event.get("longitude"), event.get("latitude"),
            )
            if fingerprint in fingerprints or source_counts[source_id] >= 2:
                continue
            fingerprints.add(fingerprint)
            source_counts[source_id] += 1
            selected.append(candidate)
            if len(selected) >= 5:
                break
        output.append({"anomaly": anomaly, "candidateDrivers": selected, "explanationStatus": "evidence_found" if selected else "insufficient_evidence"})
    return output


_SERVICE: EventIngestionService | None = None


def get_event_ingestion_service() -> EventIngestionService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = EventIngestionService()
    return _SERVICE


def main() -> int:
    parser = argparse.ArgumentParser(description="Event intelligence ingestion")
    sub = parser.add_subparsers(dest="command", required=True)
    backfill = sub.add_parser("backfill")
    backfill.add_argument("--start", default=HISTORY_START.isoformat())
    backfill.add_argument("--end", default=date.today().isoformat())
    backfill.add_argument("--sources", default="gdacs,usgs_earthquake,marad,ofac,reliefweb,ucdp")
    args = parser.parse_args()
    if args.command == "backfill":
        result = get_event_ingestion_service().backfill(start=date.fromisoformat(args.start), end=date.fromisoformat(args.end), source_ids=[item.strip() for item in args.sources.split(",") if item.strip()])
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
