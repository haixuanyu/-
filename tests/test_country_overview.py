import unittest

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from server.country_overview import (
    CountryOverviewService,
    aggregate_trade_payload,
    filter_news_for_country,
    resolve_country_identity,
)
from server.mineral_data import MineralDataService, MineralFact, ensure_mineral_schema


class FakeMapService:
    def get_layer(self, _layer_id, *, measure, **_kwargs):
        if measure == "value":
            raise RuntimeError("value store offline")
        return {
            "status": "available",
            "items": [
                {
                    "name": "Chile → China",
                    "amount": 12,
                    "unit": "metric tons",
                    "flows": ["imports"],
                    "source": "fixture",
                },
                {
                    "name": "Chile → China (USD)",
                    "amount": 8,
                    "unit": "USD",
                    "flows": ["exports"],
                    "source": "fixture",
                },
            ],
            "warnings": [],
        }


class FakeMineralService:
    def catalog(self):
        return {
            "status": "available",
            "commodities": [{"id": "COPPER", "label": "COPPER", "yearStart": 2023, "yearEnd": 2024}],
        }

    def summary(self, *, commodity, year, metric, country_code, limit):
        del commodity, limit
        if metric == "reserves":
            raise RuntimeError("reserve source offline")
        return {
            "status": "available",
            "query": {"year": year or 2024},
            "groups": [{"unit": "metric tons", "recordCount": 1, "items": [{"country": "Chile", "value": 100}]}],
            "items": [],
            "warnings": [],
        }


def fake_news_reader(**_kwargs):
    return {
        "status": "available",
        "lastSuccessAt": "2026-09-03T00:00:00+00:00",
        "items": [
            {
                "id": "located-chile",
                "title": "Chile copper supply update",
                "countryCode": "152",
                "lon": -71.5,
                "lat": -35.6,
                "members": [
                    {"id": "located-chile", "title": "Chile copper supply update", "countryCode": "152"},
                ],
            },
            {"id": "broad-news", "title": "Global commodity outlook", "regionName": "欧洲"},
        ],
    }


class CountryOverviewTests(unittest.TestCase):
    def test_aliases_resolve_to_m49(self):
        self.assertEqual(resolve_country_identity("USA")["code"], "840")
        self.assertEqual(resolve_country_identity("中国")["code"], "156")
        self.assertEqual(resolve_country_identity("CHL")["code"], "152")

    def test_trade_units_are_not_combined(self):
        result = aggregate_trade_payload({
            "status": "available",
            "items": [
                {"amount": 5, "unit": "USD", "flows": ["imports"]},
                {"amount": 7, "unit": "metric tons", "flows": ["imports"]},
            ],
        }, "value")
        self.assertEqual({group["unit"] for group in result["groups"]}, {"USD", "metric tons"})
        self.assertEqual(sum(group["imports"] for group in result["groups"]), 12)

    def test_news_filter_keeps_only_country_located_members(self):
        result = filter_news_for_country(fake_news_reader()["items"], "152", limit=8)
        self.assertEqual([item["id"] for item in result], ["located-chile"])
        self.assertEqual(result[0]["countryCode"], "152")

    def test_mineral_country_code_matches_source_name_alias(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        ensure_mineral_schema(engine)
        with Session(engine) as session:
            session.add(MineralFact(
                record_key="d" * 64,
                source_record_id="d",
                year=2025,
                commodity="COPPER",
                country="Chile",
                production=100,
                production_unit="metric tons",
                source="fixture",
            ))
            session.commit()
        payload = MineralDataService(lambda: Session(engine)).summary(
            commodity="COPPER",
            country_code="152",
            metric="production",
        )
        self.assertEqual(payload["status"], "available")
        self.assertEqual(payload["query"]["year"], 2025)
        self.assertEqual(payload["items"][0]["country"], "Chile")

    def test_service_keeps_modules_independent_when_one_source_fails(self):
        service = CountryOverviewService(
            map_service=FakeMapService(),
            mineral_service=FakeMineralService(),
            news_reader=fake_news_reader,
        )
        result = service.overview("CHL", commodity="corn", year=2026, mineral_commodity="COPPER")
        self.assertEqual(set(result), {"country", "overview", "trade", "mineral", "news", "status", "warnings"})
        self.assertEqual(result["country"]["code"], "152")
        self.assertEqual(result["trade"]["status"], "available")
        self.assertEqual(result["mineral"]["status"], "available")
        self.assertEqual(result["mineral"]["reserves"]["status"], "unavailable")
        self.assertEqual(result["news"]["matchedCount"], 1)
        self.assertTrue(any("覆盖可能不完整" in warning for warning in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
