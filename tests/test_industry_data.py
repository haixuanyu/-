import unittest

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from server.industry_data import IndustryLocation, IndustryLocationDataService, _industry_location_color, ensure_industry_schema
from server.industry_import import import_industry_file, normalize_industry_row


class IndustryDataTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        ensure_industry_schema(self.engine)
        with Session(self.engine) as session:
            session.add_all([
                IndustryLocation(
                    location_id="mine-1",
                    location_name="Copper Mine",
                    location_type="mine",
                    commodity="Copper",
                    country="Chile",
                    latitude=-23.0,
                    longitude=-69.0,
                    source="fixture",
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="mine-2",
                    location_name="About",
                    location_type="mine",
                    source="fixture",
                    latitude=1.0,
                    longitude=1.0,
                    coordinate_status="suspicious_placeholder",
                    is_mappable=False,
                ),
            ])
            session.commit()
        self.service = IndustryLocationDataService(lambda: Session(self.engine))

    def test_catalog_counts_mappable_rows(self):
        payload = self.service.catalog()
        self.assertEqual(payload["totalCount"], 2)
        self.assertEqual(payload["mappableCount"], 1)
        self.assertEqual(payload["unmappableCount"], 1)

    def test_industry_colors_are_distinct_from_disaster_palette(self):
        disaster_colors = {"#ff5252", "#ffab40", "#ffe066", "#69f0ae"}
        colors = {
            _industry_location_color("mine"),
            _industry_location_color("mine_area"),
            _industry_location_color("mining_area"),
            _industry_location_color("port"),
        }
        self.assertEqual(colors & disaster_colors, set())
        self.assertEqual(_industry_location_color("mine"), "#b388ff")
        self.assertEqual(_industry_location_color("mine_area"), "#9c6ade")
        self.assertEqual(_industry_location_color("port"), "#5cc8ff")

    def test_location_query_filters_suspicious_coordinates_by_default(self):
        payload = self.service.locations(commodity="copper")
        self.assertEqual(payload["totalCount"], 1)
        self.assertEqual(payload["items"][0]["locationId"], "mine-1")
        all_rows = self.service.locations(include_unmappable=True)
        self.assertEqual(all_rows["totalCount"], 2)

    def test_top_percent_is_selected_from_all_country_rows_before_pagination(self):
        with Session(self.engine) as session:
            session.add_all([
                IndustryLocation(
                    location_id="mine-3",
                    location_name="Larger Chile Mine",
                    location_type="mine",
                    country="Chile",
                    latitude=-22.0,
                    longitude=-68.0,
                    source="fixture",
                    raw_properties={"capacity": 300},
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="mine-4",
                    location_name="Smaller Chile Mine",
                    location_type="mine",
                    country="Chile",
                    latitude=-21.0,
                    longitude=-67.0,
                    source="fixture",
                    raw_properties={"capacity": 100},
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="mine-5",
                    location_name="Peru Mine",
                    location_type="mine",
                    country="Peru",
                    latitude=-12.0,
                    longitude=-75.0,
                    source="fixture",
                    raw_properties={"capacity": 200},
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="port-1",
                    location_name="Peru Port",
                    location_type="port",
                    country="Peru",
                    latitude=-13.0,
                    longitude=-76.0,
                    source="fixture",
                    is_mappable=True,
                ),
            ])
            session.commit()

        payload = self.service.locations(top_percent=0.1, limit=20)
        ids = {item["locationId"] for item in payload["items"]}
        self.assertEqual(payload["totalCount"], 5)
        self.assertEqual(payload["selectedCount"], 3)
        self.assertEqual(ids, {"mine-3", "mine-5", "port-1"})
        self.assertEqual(payload["filters"]["topPercent"], 0.1)

    def test_top_percent_merges_country_codes_and_names_before_rounding(self):
        with Session(self.engine) as session:
            session.add_all([
                IndustryLocation(
                    location_id="us-large",
                    location_name="Large US Mine",
                    location_type="mine",
                    country="United States",
                    latitude=38.0,
                    longitude=-99.0,
                    source="fixture",
                    raw_properties={"capacity": 200},
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="us-small",
                    location_name="Small US Mine",
                    location_type="mine",
                    country="US",
                    latitude=37.0,
                    longitude=-98.0,
                    source="fixture",
                    raw_properties={"capacity": 100},
                    is_mappable=True,
                ),
            ])
            session.commit()

        payload = self.service.locations(top_percent=0.1, limit=20)
        items_by_id = {item["locationId"]: item for item in payload["items"]}
        self.assertEqual(payload["selectedCount"], 2)
        self.assertIn("us-large", items_by_id)
        self.assertNotIn("us-small", items_by_id)
        self.assertEqual(items_by_id["us-large"]["countryKey"], "840")

    def test_placeholder_is_preserved_but_not_mappable(self):
        normalized = normalize_industry_row({
            "location_id": "x",
            "location_name": "About",
            "location_type": "mine",
            "latitude": 1,
            "longitude": 1,
            "source": "fixture",
            "raw_properties": '{"sheet": "About"}',
        })
        self.assertFalse(normalized["is_mappable"])
        self.assertEqual(normalized["coordinate_status"], "suspicious_placeholder")
        self.assertEqual(normalized["raw_properties"]["sheet"], "About")

    def test_sampling_overview_spreads_types_and_merges_exact_coordinate_duplicates(self):
        with Session(self.engine) as session:
            session.add_all([
                IndustryLocation(
                    location_id="mine-duplicate",
                    location_name="Copper Mine Duplicate",
                    location_type="mine",
                    country="Chile",
                    latitude=-23.0,
                    longitude=-69.0,
                    source="fixture",
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="area-1",
                    location_name="Mining Area",
                    location_type="mine_area",
                    country="Peru",
                    latitude=-12.0,
                    longitude=-75.0,
                    source="fixture",
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="port-1",
                    location_name="Pacific Port",
                    location_type="port",
                    country="China",
                    latitude=30.0,
                    longitude=110.0,
                    source="fixture",
                    is_mappable=True,
                ),
            ])
            session.commit()

        payload = self.service.locations(sampling="overview", limit=9999)
        self.assertEqual(payload["filters"]["sampling"], "overview")
        self.assertLessEqual(len(payload["items"]), 600)
        self.assertEqual(
            {item["locationType"] for item in payload["items"]},
            {"mine", "mine_area", "port"},
        )
        self.assertGreaterEqual(
            len({item["country"] for item in payload["items"] if item.get("country")}),
            3,
        )
        duplicate = next(item for item in payload["items"] if item["locationId"] == "mine-1")
        self.assertEqual(duplicate["representedCount"], 2)
        self.assertEqual(set(duplicate["sourceRecordIds"]), {"mine-1", "mine-duplicate"})
        self.assertEqual(payload["representedCount"], sum(item["representedCount"] for item in payload["items"]))

    def test_location_groups_split_mineral_and_port_records(self):
        with Session(self.engine) as session:
            session.add_all([
                IndustryLocation(
                    location_id="area-grouped",
                    location_name="Grouped Mining Area",
                    location_type="mining_area",
                    country="Peru",
                    latitude=-12.2,
                    longitude=-75.2,
                    source="fixture",
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="port-grouped",
                    location_name="Grouped Port",
                    location_type="harbor_terminal",
                    country="China",
                    latitude=30.2,
                    longitude=110.2,
                    source="fixture",
                    is_mappable=True,
                ),
            ])
            session.commit()

        mineral = self.service.locations(location_group="mineral", sampling="overview", limit=600)
        port = self.service.locations(location_group="port", sampling="overview", limit=600)
        self.assertEqual(mineral["layerId"], "mineral-location")
        self.assertEqual(port["layerId"], "port-location")
        self.assertGreaterEqual(mineral["totalCount"], 2)
        self.assertGreaterEqual(port["totalCount"], 1)
        self.assertTrue(all(item["locationType"] not in {"port", "harbor_terminal"} for item in mineral["items"]))
        self.assertTrue(all("port" in item["locationType"].lower() or "harbor" in item["locationType"].lower() for item in port["items"]))
        with self.assertRaises(ValueError):
            self.service.locations(location_group="unknown")

    def test_sampling_viewport_only_returns_points_inside_bbox(self):
        with Session(self.engine) as session:
            session.add_all([
                IndustryLocation(
                    location_id="inside-port",
                    location_name="Inside Port",
                    location_type="port",
                    country="Chile",
                    latitude=-20.0,
                    longitude=-70.0,
                    source="fixture",
                    is_mappable=True,
                ),
                IndustryLocation(
                    location_id="outside-port",
                    location_name="Outside Port",
                    location_type="port",
                    country="China",
                    latitude=30.0,
                    longitude=110.0,
                    source="fixture",
                    is_mappable=True,
                ),
            ])
            session.commit()

        payload = self.service.locations(
            sampling="viewport",
            bbox="-80,-40,-60,0",
            zoom=5,
            limit=9999,
        )
        self.assertEqual(payload["filters"]["sampling"], "viewport")
        self.assertEqual(payload["filters"]["zoom"], 5)
        self.assertGreaterEqual(payload["totalCount"], 2)
        self.assertTrue(payload["items"])
        self.assertTrue(all(-80 <= item["lon"] <= -60 for item in payload["items"]))
        self.assertTrue(all(-40 <= item["lat"] <= 0 for item in payload["items"]))
        with self.assertRaises(ValueError):
            self.service.locations(sampling="viewport", limit=10)

    def test_sampling_schema_contains_coordinate_composite_indexes(self):
        index_names = {index.name for index in IndustryLocation.__table__.indexes}
        self.assertIn("idx_industry_location_sampling", index_names)
        self.assertIn("idx_industry_location_bbox", index_names)

    def test_import_is_idempotent_and_keeps_placeholder_out_of_map(self):
        sql = """
        DROP TABLE IF EXISTS fact_industry_locations;
        INSERT INTO fact_industry_locations
          (`location_id`, `location_name`, `location_type`, `commodity`, `country`,
           `latitude`, `longitude`, `source`, `raw_properties`)
        VALUES
          ('mine-1', 'Copper Mine', 'mine', 'Copper', 'Chile', -23.0, -69.0, 'fixture', '{""x"": 1}'),
          ('about-1', 'About', 'mine', NULL, NULL, 1.0, 1.0, 'fixture', '{""sheet"": ""About""}');
        """
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "locations.sql"
            path.write_text(sql, encoding="utf-8")
            first = import_industry_file(
                path,
                commit=True,
                session_factory=lambda: Session(self.engine),
            )
            second = import_industry_file(
                path,
                commit=True,
                session_factory=lambda: Session(self.engine),
            )
        self.assertEqual(first["insertedCount"], 1)
        self.assertEqual(first["updatedCount"], 1)
        self.assertEqual(second["insertedCount"], 0)
        self.assertEqual(second["unchangedCount"], 2)


if __name__ == "__main__":
    unittest.main()
