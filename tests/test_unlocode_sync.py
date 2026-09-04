import unittest
from datetime import datetime

from sqlmodel import SQLModel, Session, create_engine, select

from server.material_store import UNLocodeLocation
from server.unlocode_sync import (
    location_category,
    parse_unlocode_coordinate,
    parse_unlocode_csv,
    upsert_unlocode_rows,
)


class UNLocodeSyncTests(unittest.TestCase):
    def test_coordinate_parser_and_category(self):
        self.assertEqual(parse_unlocode_coordinate("3114N 12130E"), (121.5, 31.23333333))
        self.assertEqual(parse_unlocode_coordinate("5048N 00154W"), (-1.9, 50.8))
        self.assertEqual(parse_unlocode_coordinate("bad"), (None, None))
        self.assertEqual(location_category("1-3--6--"), "port")
        self.assertEqual(location_category("---4----"), "airport")
        self.assertEqual(location_category("--3-----"), "road")

    def test_parse_official_country_csv(self):
        csv_text = (
            ",CN,,.CHINA,,,,,,,,\n"
            ",CN,SHA,Shanghai Pt,Shanghai Pt,SH,1-------,RL,2501,,3114N 12130E,\n"
            ",CN,NO1,No Coordinate,No Coordinate,SH,1-------,RQ,2501,,,\n"
        )
        rows = parse_unlocode_csv(
            csv_text,
            country_code="CN",
            release="2025-1",
            source_url="https://example.test/CN.csv",
            fetched_at=datetime(2026, 1, 1),
        )
        self.assertEqual([row["locode"] for row in rows], ["CNSHA", "CNNO1"])
        self.assertEqual(rows[0]["longitude"], 121.5)
        self.assertTrue(rows[0]["is_usable"])
        self.assertFalse(rows[1]["is_usable"])
        self.assertEqual(rows[0]["raw_payload"]["provinceName"], "上海市")

    def test_upsert_is_idempotent(self):
        engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(engine, tables=[UNLocodeLocation.__table__])
        rows = parse_unlocode_csv(
            ",CN,SHA,Shanghai Pt,Shanghai Pt,SH,1-------,RL,2501,,3114N 12130E,\n",
            country_code="CN",
            release="2025-1",
            source_url="source",
        )
        self.assertEqual(upsert_unlocode_rows(rows, session_factory=lambda: Session(engine))["inserted"], 1)
        second = upsert_unlocode_rows(rows, session_factory=lambda: Session(engine))
        self.assertEqual(second["unchanged"], 1)
        with Session(engine) as session:
            row = session.exec(select(UNLocodeLocation)).one()
            self.assertEqual(row.locode, "CNSHA")
            self.assertEqual(row.coordinate_system, "EPSG:4326")


if __name__ == "__main__":
    unittest.main()
