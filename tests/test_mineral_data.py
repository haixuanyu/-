import unittest

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from server.mineral_data import MineralDataService, MineralFact, ensure_mineral_schema


class MineralDataTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        ensure_mineral_schema(self.engine)
        with Session(self.engine) as session:
            session.add_all([
                MineralFact(
                    record_key="a" * 64,
                    source_record_id="a",
                    year=2025,
                    commodity="COPPER",
                    country="Chile",
                    production=100.0,
                    production_unit="metric tons",
                    reserves=500.0,
                    reserves_unit="metric tons",
                    source="fixture",
                ),
                MineralFact(
                    record_key="b" * 64,
                    source_record_id="b",
                    year=2025,
                    commodity="COPPER",
                    country="Peru",
                    production=2.0,
                    production_unit="thousand metric tons",
                    reserves=10.0,
                    reserves_unit="thousand metric tons",
                    source="fixture",
                ),
                MineralFact(
                    record_key="c" * 64,
                    source_record_id="c",
                    year=2024,
                    commodity="COPPER",
                    country="Chile",
                    production=90.0,
                    production_unit="metric tons",
                    source="fixture",
                ),
            ])
            session.commit()
        self.service = MineralDataService(lambda: Session(self.engine))

    def test_summary_uses_latest_year_and_separates_units(self):
        payload = self.service.summary(commodity="copper", limit=20)
        self.assertEqual(payload["query"]["year"], 2025)
        self.assertEqual(len(payload["groups"]), 2)
        self.assertEqual(payload["groups"][0]["unit"], "metric tons")
        self.assertIn("多种单位", payload["warnings"][0])
        self.assertEqual(payload["items"][0]["country"], "Chile")

    def test_catalog_and_paginated_records(self):
        catalog = self.service.catalog()
        self.assertEqual(catalog["totalCount"], 2)
        self.assertEqual(catalog["yearRange"], {"start": 2025, "end": 2026})
        self.assertEqual(catalog["availableYears"], [2025])
        self.assertEqual(catalog["readWindow"]["years"], [2025, 2026])
        page = self.service.records(commodity="COPPER", limit=2)
        self.assertEqual(page["totalCount"], 2)
        self.assertEqual(len(page["items"]), 2)

    def test_explicit_year_outside_read_window_is_empty(self):
        payload = self.service.summary(commodity="copper", year=2024)
        self.assertEqual(payload["status"], "empty")
        self.assertEqual(self.service.records(year=2024)["totalCount"], 0)


if __name__ == "__main__":
    unittest.main()
