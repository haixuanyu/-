import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from sqlmodel import SQLModel, Session, create_engine, select

from server.material_store import MaterialRecord, TradeWarehouseAllocation, WarehouseLocation
from server.warehouse_mapping_export import export_unmapped_worklist
from server.warehouse_import import import_warehouse_rows


class WarehouseMappingExportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add_all([
                MaterialRecord(
                    record_id="trade-import", sub_category="corn", metric_type="trade_flow",
                    value=100, unit="metric_ton", region="840", period=datetime(2021, 1, 1),
                    raw_metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
                ),
                MaterialRecord(
                    record_id="trade-export-value", sub_category="corn", metric_type="trade_flow",
                    value=2500, unit="USD", region="156", period=datetime(2021, 1, 1),
                    raw_metadata={"originCode": "156", "destinationCode": "840", "flow": "exports"},
                ),
            ])
            session.add(WarehouseLocation(
                warehouse_id="WH-SH", name="上海仓", longitude=121.47, latitude=31.23,
                country_code="156", category="省级库",
            ))
            session.add(TradeWarehouseAllocation(
                source_record_id="trade-import", warehouse_id="WH-SH",
                allocated_quantity=60, unit="metric_ton",
            ))
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    def test_exports_remaining_quantity_as_excel_compatible_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "corn-2021-unmapped.csv"
            result = export_unmapped_worklist(
                output,
                commodity="corn",
                year=2021,
                measure="quantity",
                session_factory=lambda: Session(self.engine),
            )
            self.assertEqual(result["exportedRecords"], 1)
            self.assertEqual(result["unmappedAmount"], 40.0)
            with output.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["source_record_id"], "trade-import")
            self.assertEqual(rows[0]["flow"], "imports")
            self.assertEqual(rows[0]["foreign_country_code"], "840")
            self.assertEqual(rows[0]["remaining_amount"], "40.0")
            self.assertEqual(rows[0]["warehouse_id"], "")

    def test_value_measure_is_exported_separately(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "corn-2021-value.csv"
            result = export_unmapped_worklist(
                output,
                commodity="corn",
                year=2021,
                measure="value",
                session_factory=lambda: Session(self.engine),
            )
            self.assertEqual(result["exportedRecords"], 1)
            with output.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["source_record_id"], "trade-export-value")
            self.assertEqual(rows[0]["measure_type"], "value")
            self.assertEqual(rows[0]["unit"], "USD")
            self.assertEqual(rows[0]["flow"], "exports")
            self.assertEqual(rows[0]["foreign_country_code"], "840")

    def test_filling_a_partial_worklist_preserves_existing_allocations(self):
        with Session(self.engine) as session:
            session.add(WarehouseLocation(
                warehouse_id="WH-GD", name="广州仓", longitude=113.26, latitude=23.13,
                country_code="156", category="省级库",
            ))
            session.commit()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "corn-2021-unmapped.csv"
            export_unmapped_worklist(
                output,
                commodity="corn",
                year=2021,
                measure="quantity",
                session_factory=lambda: Session(self.engine),
            )
            with output.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            rows[0]["warehouse_id"] = "WH-GD"
            rows[0]["allocated_quantity"] = rows[0]["remaining_amount"]
            rows[0]["allocation_unit"] = rows[0]["unit"]
            stats = import_warehouse_rows(
                [],
                rows,
                session_factory=lambda: Session(self.engine),
            )
            self.assertEqual(stats.allocation_inserted, 1)
        with Session(self.engine) as session:
            allocations = session.exec(
                select(TradeWarehouseAllocation).where(
                    TradeWarehouseAllocation.source_record_id == "trade-import"
                )
            ).all()
            self.assertEqual(
                {(row.warehouse_id, row.allocated_quantity) for row in allocations},
                {("WH-SH", 60.0), ("WH-GD", 40.0)},
            )

    def test_worklist_remainder_to_existing_warehouse_is_added_even_when_amount_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "corn-2021-unmapped.csv"
            export_unmapped_worklist(
                output,
                commodity="corn",
                year=2021,
                measure="quantity",
                session_factory=lambda: Session(self.engine),
            )
            with output.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            rows[0]["warehouse_id"] = "WH-SH"
            rows[0]["allocated_quantity"] = rows[0]["remaining_amount"]
            rows[0]["allocation_unit"] = rows[0]["unit"]
            stats = import_warehouse_rows(
                [],
                rows,
                session_factory=lambda: Session(self.engine),
            )
            self.assertEqual(stats.allocation_updated, 1)
        with Session(self.engine) as session:
            allocation = session.exec(
                select(TradeWarehouseAllocation).where(
                    TradeWarehouseAllocation.source_record_id == "trade-import",
                    TradeWarehouseAllocation.warehouse_id == "WH-SH",
                )
            ).one()
            self.assertEqual(allocation.allocated_quantity, 100.0)


if __name__ == "__main__":
    unittest.main()
