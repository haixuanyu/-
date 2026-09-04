import tempfile
import unittest
from pathlib import Path

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from server.mineral_data import MineralFact
from server.mineral_import import import_mineral_file, parse_insert_statement


class MineralImportTests(unittest.TestCase):
    def test_parser_accepts_canonical_and_legacy_numeric_forms(self):
        canonical = (
            "INSERT INTO `fact_mineral` (`record_id`, `year`, `commodity`, `country`, "
            "`metric_type`, `production`, `production_unit`, `reserves`, `reserves_unit`, "
            "`source`) VALUES ('r1', 2024, 'COPPER', 'Cote d''Ivoire', 'value', "
            "12.5, 'metric tons', NULL, 'metric tons', 'USGS');"
        )
        row = next(parse_insert_statement(canonical))
        self.assertEqual(row["record_id"], "r1")
        self.assertEqual(row["country"], "Cote d'Ivoire")
        self.assertEqual(row["production"], 12.5)
        self.assertIsNone(row["reserves"])

        legacy = (
            "INSERT INTO fact_mineral (`year`, `commodity`, `country`, `production`, "
            "`production_unit`, `source`, `data_year`) VALUES "
            "(2024, 'COPPER', 'Chile', 1.0e0, 'metric tons', 'legacy', 2024), "
            "(2024, 'COPPER', 'Peru', NULL, 'metric tons', 'legacy', 2024);"
        )
        self.assertEqual(len(list(parse_insert_statement(legacy))), 2)

    def test_import_is_idempotent_and_does_not_execute_ddl(self):
        sql = """
        DROP TABLE IF EXISTS fact_mineral;
        CREATE TABLE fact_mineral (not_used integer);
        INSERT INTO fact_mineral (`record_id`, `year`, `commodity`, `country`,
          `production`, `production_unit`, `source`)
        VALUES ('r1', 2024, 'COPPER', 'Chile', 12.5, 'metric tons', 'USGS');
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "export.sql"
            path.write_text(sql, encoding="utf-8")
            engine = create_engine(
                "sqlite://",
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
            factory = lambda: Session(engine)
            first = import_mineral_file(path, commit=True, session_factory=factory)
            second = import_mineral_file(path, commit=True, session_factory=factory)

            self.assertEqual(first["insertedCount"], 1)
            self.assertEqual(second["insertedCount"], 0)
            self.assertEqual(second["unchangedCount"], 1)
            with Session(engine) as session:
                rows = session.exec(select(MineralFact)).all()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].production, 12.5)


if __name__ == "__main__":
    unittest.main()
