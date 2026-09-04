import unittest
from datetime import datetime

from sqlmodel import SQLModel, Session, create_engine, select

from server.material_store import MaterialRecord, TradeWarehouseAllocation, WarehouseLocation
from server.warehouse_import import import_warehouse_rows, normalize_allocations, normalize_warehouses


class WarehouseImportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(MaterialRecord(
                record_id="trade-1", sub_category="corn", metric_type="trade_flow",
                value=100, unit="kt", region="840", period=datetime(2024, 1, 1),
                raw_metadata={"originCode": "840", "destinationCode": "156"},
            ))
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    def _import(self, warehouses, allocations, **kwargs):
        return import_warehouse_rows(
            warehouses,
            allocations,
            session_factory=lambda: Session(self.engine),
            **kwargs,
        )

    def test_import_is_idempotent_and_replaces_allocation_snapshot(self):
        warehouse = {
            "warehouse_id": "WH-SH", "name": "上海仓", "longitude": 121.47, "latitude": 31.23,
            "country_code": "156", "province": "上海市", "category": "省级库",
        }
        allocation = {"source_record_id": "trade-1", "warehouse_id": "WH-SH", "allocated_quantity": 100, "unit": "kt"}
        first = self._import([warehouse], [allocation])
        self.assertEqual(first.warehouse_inserted, 1)
        self.assertEqual(first.allocation_inserted, 1)
        second = self._import([warehouse], [allocation])
        self.assertEqual(second.warehouse_unchanged, 1)
        self.assertEqual(second.allocation_unchanged, 1)
        # A second warehouse allocation replaces the source-record snapshot.
        warehouse_gd = dict(warehouse, warehouse_id="WH-GD", name="广州仓", longitude=113.26, latitude=23.13)
        replaced = self._import([warehouse, warehouse_gd], [{"source_record_id": "trade-1", "warehouse_id": "WH-GD", "allocated_quantity": 80, "unit": "kt"}])
        self.assertEqual(replaced.allocation_deleted, 1)
        with Session(self.engine) as session:
            rows = session.exec(select(TradeWarehouseAllocation)).all()
            self.assertEqual([(row.warehouse_id, row.allocated_quantity) for row in rows], [("WH-GD", 80.0)])

    def test_dry_run_does_not_write_rows(self):
        warehouse = {
            "warehouse_id": "WH-SH", "name": "上海仓", "longitude": 121.47, "latitude": 31.23,
            "country_code": "156", "category": "省级库",
        }
        stats = self._import(
            [warehouse],
            [{"source_record_id": "trade-1", "warehouse_id": "WH-SH", "allocated_quantity": 20, "unit": "kt"}],
            dry_run=True,
        )
        self.assertEqual(stats.warehouse_inserted, 1)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(WarehouseLocation)).all(), [])
            self.assertEqual(session.exec(select(TradeWarehouseAllocation)).all(), [])

    def test_invalid_reference_unit_and_over_allocation_are_rejected(self):
        warehouse = {
            "warehouse_id": "WH-SH", "name": "上海仓", "longitude": 121.47, "latitude": 31.23,
            "country_code": "156", "category": "省级库",
        }
        with self.assertRaisesRegex(ValueError, "未知仓库"):
            self._import([warehouse], [{"source_record_id": "trade-1", "warehouse_id": "WH-UNKNOWN", "allocated_quantity": 10, "unit": "kt"}])
        with self.assertRaisesRegex(ValueError, "单位不一致"):
            self._import([warehouse], [{"source_record_id": "trade-1", "warehouse_id": "WH-SH", "allocated_quantity": 10, "unit": "ton"}])
        with self.assertRaisesRegex(ValueError, "超过贸易记录数量"):
            self._import([warehouse], [{"source_record_id": "trade-1", "warehouse_id": "WH-SH", "allocated_quantity": 101, "unit": "kt"}])

        with Session(self.engine) as session:
            session.add(WarehouseLocation(
                warehouse_id="WH-BAD", name="坏坐标仓", longitude=181, latitude=31,
                country_code="156", category="省级库",
            ))
            session.commit()
        with self.assertRaisesRegex(ValueError, "坐标无效"):
            self._import([], [{"source_record_id": "trade-1", "warehouse_id": "WH-BAD", "allocated_quantity": 10, "unit": "kt"}])

    def test_normalizers_validate_coordinates_and_duplicates(self):
        with self.assertRaisesRegex(ValueError, "经纬度"):
            normalize_warehouses([{
                "warehouse_id": "WH", "name": "坏点", "longitude": 181, "latitude": 31,
                "country_code": "156", "category": "省级库",
            }])
        with self.assertRaisesRegex(ValueError, "重复"):
            normalize_allocations([
                {"source_record_id": "trade-1", "warehouse_id": "WH", "allocated_quantity": 1, "unit": "kt"},
                {"source_record_id": "trade-1", "warehouse_id": "WH", "allocated_quantity": 1, "unit": "kt"},
            ])

        with self.assertRaisesRegex(ValueError, "坐标系"):
            normalize_warehouses([{
                "warehouse_id": "WH-GCJ", "name": "偏移坐标仓", "longitude": 121.47,
                "latitude": 31.23, "coordinate_system": "GCJ-02",
                "country_code": "156", "category": "省级库",
            }])

    def test_unmapped_worklist_rows_can_remain_blank_until_confirmed(self):
        self.assertEqual(normalize_allocations([
            {
                "source_record_id": "trade-1",
                "amount": 100,
                "unit": "kt",
                "warehouse_id": "",
                "allocated_quantity": "",
                "allocation_unit": "kt",
            },
        ]), [])


if __name__ == "__main__":
    unittest.main()
