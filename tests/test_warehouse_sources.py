import unittest
from datetime import datetime

from sqlmodel import SQLModel, Session, create_engine, select

from server.material_store import TradeLogisticsEvent, WarehouseLocation, WarehouseSourceRecord
from server.warehouse_sources import (
    WarehouseSourceError,
    normalize_logistics_events,
    normalize_source_warehouses,
    material_logistics_evidence_rows,
    promote_confirmed_source_warehouses,
    review_source_warehouses,
    stage_source_records,
)


class WarehouseSourceStagingTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_gcj02_is_preserved_and_normalized_to_wgs84(self):
        rows = normalize_source_warehouses([{
            "external_id": "amap-1",
            "warehouse_id": "WH-SH",
            "name": "上海仓",
            "longitude": 121.4805,
            "latitude": 31.2355,
            "coordinate_system": "GCJ-02",
            "address": "上海市浦东新区",
        }], source_id="amap")
        self.assertEqual(rows[0]["coordinate_system"], "GCJ-02")
        self.assertNotEqual(rows[0]["normalized_longitude"], rows[0]["longitude"])
        self.assertNotEqual(rows[0]["normalized_latitude"], rows[0]["latitude"])
        self.assertEqual(rows[0]["warehouse_id"], "WH-SH")

    def test_staging_is_idempotent_and_keeps_raw_evidence(self):
        warehouse = [{
            "external_id": "wms-1", "warehouse_id": "WH-SH", "name": "上海仓",
            "longitude": 121.47, "latitude": 31.23, "coordinate_system": "EPSG:4326",
        }]
        event = [{
            "external_id": "receipt-1", "source_record_id": "trade-1",
            "warehouse_id": "WH-SH", "amount": 20, "unit": "metric_ton",
            "measure_type": "quantity", "flow": "imports", "commodity": "corn",
            "event_time": "2024-03-01", "declaration_no": "D-1",
        }]
        first = stage_source_records(warehouse, event, source_id="wms", session_factory=lambda: Session(self.engine))
        second = stage_source_records(warehouse, event, source_id="wms", session_factory=lambda: Session(self.engine))
        self.assertEqual(first.warehouse_inserted, 1)
        self.assertEqual(first.event_inserted, 1)
        self.assertEqual(second.warehouse_unchanged, 1)
        self.assertEqual(second.event_unchanged, 1)
        with Session(self.engine) as session:
            source = session.exec(select(WarehouseSourceRecord)).one()
            logistics = session.exec(select(TradeLogisticsEvent)).one()
            self.assertEqual(source.raw_payload["external_id"], "wms-1")
            self.assertEqual(logistics.document_id, "D-1")
            self.assertEqual(logistics.measure_type, "quantity")
            self.assertEqual(logistics.event_time, datetime(2024, 3, 1))

    def test_refresh_does_not_demote_confirmed_source_without_review_field(self):
        warehouse = [{
            "external_id": "wms-1", "warehouse_id": "WH-SH", "name": "上海仓",
            "longitude": 121.47, "latitude": 31.23, "status": "confirmed",
        }]
        stage_source_records(warehouse, [], source_id="wms", session_factory=lambda: Session(self.engine))
        review_source_warehouses(
            ["wms-1"], source_id="wms", status="confirmed", reviewer="alice",
            session_factory=lambda: Session(self.engine),
        )
        stage_source_records([dict(warehouse[0], status="")], [], source_id="wms", session_factory=lambda: Session(self.engine))
        with Session(self.engine) as session:
            row = session.exec(select(WarehouseSourceRecord)).one()
            self.assertEqual(row.status, "confirmed")
            self.assertEqual(row.reviewed_by, "alice")

    def test_dry_run_does_not_write_and_invalid_amount_is_rejected(self):
        stats = stage_source_records(
            [],
            [{"external_id": "e1", "amount": 1, "unit": "metric_ton"}],
            source_id="tms",
            session_factory=lambda: Session(self.engine),
            dry_run=True,
        )
        self.assertTrue(stats.dry_run)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(TradeLogisticsEvent)).all(), [])
        with self.assertRaisesRegex(WarehouseSourceError, "必须大于 0"):
            normalize_logistics_events([{"external_id": "e2", "amount": 0, "unit": "metric_ton"}], source_id="tms")

    def test_generic_amount_uses_currency_unit_to_select_value_measure(self):
        rows = normalize_logistics_events([{"external_id": "e-value", "amount": 12, "unit": "USD"}], source_id="tms")
        self.assertEqual(rows[0]["measure_type"], "value")

    def test_customs_evidence_helper_accepts_normalized_dict_records(self):
        rows = material_logistics_evidence_rows([{
            "record_id": "trade-1", "sub_category": "corn", "unit": "metric_ton",
            "source_url": "https://customs.gov.cn", "raw_metadata": {
                "flow": "imports", "partnerCode": "840", "partner": "美国",
                "hsCodes": ["100590"], "logisticsEvidence": [{"declarationNo": "D-1", "warehouseId": "WH-SH"}],
            },
        }])
        self.assertEqual(rows[0]["source_record_id"], "trade-1")
        self.assertEqual(rows[0]["external_id"], "D-1")
        self.assertEqual(rows[0]["warehouse_id"], "WH-SH")
        self.assertIsNone(rows[0]["amount"])

    def test_customs_evidence_helper_promotes_only_declaration_amount_and_period(self):
        rows = material_logistics_evidence_rows([{
            "record_id": "trade-2", "sub_category": "corn", "unit": "metric_ton",
            "period": datetime(2021, 1, 1), "raw_metadata": {
                "flow": "imports", "partnerCode": "840", "partner": "美国",
                "hsCodes": ["100590"], "logisticsEvidence": [{
                    "declarationNo": "D-2", "portCode": "CNSHA",
                    "declaredQuantity": "12.5", "declaredUnit": "metric_ton",
                }],
            },
        }])
        self.assertEqual(rows[0]["external_id"], "D-2")
        self.assertEqual(rows[0]["amount"], 12.5)
        self.assertEqual(rows[0]["unit"], "metric_ton")
        self.assertEqual(rows[0]["measure_type"], "quantity")
        self.assertEqual(rows[0]["event_time"], datetime(2021, 1, 1))
        self.assertEqual(rows[0]["port_code"], "CNSHA")

    def test_unknown_flow_is_rejected_instead_of_being_treated_as_import(self):
        with self.assertRaisesRegex(WarehouseSourceError, "flow 无法识别"):
            normalize_logistics_events([{"external_id": "e-flow", "flow": "transit"}], source_id="tms")

    def test_measure_and_unit_conflict_is_rejected(self):
        with self.assertRaisesRegex(WarehouseSourceError, "measure_type 与 unit 冲突"):
            normalize_logistics_events([{
                "external_id": "e-conflict", "amount": 1, "unit": "USD", "measure_type": "quantity",
            }], source_id="tms")

    def test_unknown_coordinate_system_is_not_silently_treated_as_wgs84(self):
        rows = normalize_source_warehouses([{
            "external_id": "erp-1", "longitude": 121.4, "latitude": 31.2,
            "coordinate_system": "EPSG:4490",
        }], source_id="erp")
        self.assertIsNone(rows[0]["normalized_longitude"])
        self.assertEqual(rows[0]["coordinate_system"], "EPSG:4490")

    def test_only_confirmed_wgs84_source_rows_promote_to_master(self):
        stage_source_records(
            [{
                "external_id": "erp-sh", "warehouse_id": "WH-SH", "name": "上海仓",
                "longitude": 121.47, "latitude": 31.23, "coordinate_system": "EPSG:4326",
                "status": "confirmed", "active": True,
            }, {
                "external_id": "erp-bad", "warehouse_id": "WH-BAD", "name": "待补坐标",
                "longitude": 121.47, "latitude": 31.23, "coordinate_system": "EPSG:4490",
                "status": "confirmed",
            }],
            [], source_id="erp", session_factory=lambda: Session(self.engine),
        )
        result = promote_confirmed_source_warehouses(source_id="erp", session_factory=lambda: Session(self.engine))
        self.assertEqual(result["promotedCount"], 1)
        self.assertEqual(result["skipped"][0]["reason"], "wgs84_coordinates_missing")
        with Session(self.engine) as session:
            master = session.exec(select(WarehouseLocation)).one()
            self.assertEqual(master.warehouse_id, "WH-SH")
            statuses = {row.external_id: row.status for row in session.exec(select(WarehouseSourceRecord)).all()}
            self.assertEqual(statuses, {"erp-sh": "applied", "erp-bad": "confirmed"})

    def test_source_review_requires_existing_id_and_records_reviewer(self):
        stage_source_records([{
            "external_id": "erp-sh", "warehouse_id": "WH-SH", "longitude": 121.47,
            "latitude": 31.23,
        }], [], source_id="erp", session_factory=lambda: Session(self.engine))
        result = review_source_warehouses(
            ["erp-sh"], source_id="erp", status="confirmed", reviewer="alice",
            session_factory=lambda: Session(self.engine),
        )
        self.assertEqual(result["updated"], 1)
        with Session(self.engine) as session:
            row = session.exec(select(WarehouseSourceRecord)).one()
            self.assertEqual(row.status, "confirmed")
            self.assertEqual(row.reviewed_by, "alice")
        with self.assertRaisesRegex(WarehouseSourceError, "未知来源仓库"):
            review_source_warehouses(
                ["missing"], source_id="erp", status="confirmed", reviewer="alice",
                session_factory=lambda: Session(self.engine),
            )


if __name__ == "__main__":
    unittest.main()
