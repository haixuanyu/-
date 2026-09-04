import unittest
from datetime import datetime

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from server.customs_port_import import CustomsPortImportError, approve_route_batch, import_customs_port_rows
from server.map_data import MapDataService, ensure_map_schema
from server.material_store import MaterialRecord, TradeLocationAlias, TradeRouteFact, UNLocodeLocation


class CustomsPortImportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)
        ensure_map_schema(self.engine)
        with Session(self.engine) as session:
            session.add(MaterialRecord(
                record_id="baseline-1", sub_category="corn", metric_type="trade_flow", value=100,
                unit="metric_ton", region="M49 840", period=datetime(2021, 10, 1), source="comtrade",
                raw_metadata={"flow": "imports", "originCode": "840", "destinationCode": "156", "partnerCode": "840", "reporterCode": "156"},
                geo_ref={"country_code": "840"},
            ))
            session.add(UNLocodeLocation(
                locode="CNNHN", country_code="CN", location_code="NHN", name="Wuhan",
                longitude=114.283, latitude=30.5833, is_usable=True, category="port",
            ))
            session.commit()

    def session_factory(self):
        return Session(self.engine)

    def test_import_is_pending_then_approved_and_renders_port(self):
        result = import_customs_port_rows([
            {"period": "2021-10", "flow": "imports", "hs_code": "1005", "partner": "840",
             "port_code": "CNNHN", "quantity": 50, "quantity_unit": "metric_ton", "source_row_id": "row-1"}
        ], session_factory=self.session_factory, file_hash="customs-file-1", source_url="https://customs.example/export")
        self.assertEqual(result["factCount"], 1)
        self.assertEqual(result["rowCount"], 1)
        self.assertEqual(result["status"], "pending")
        pending_payload = MapDataService(self.session_factory).get_layer("trade-route", commodity="corn", year=2021, measure="quantity")
        self.assertEqual(pending_payload["items"], [])
        self.assertEqual(pending_payload["mappingStats"]["pendingReviewCount"], 1)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(TradeRouteFact)).all()[0].review_status, "pending")
        approve_route_batch(result["batchId"], reviewer="reviewer", session_factory=self.session_factory)
        payload = MapDataService(self.session_factory).get_layer("trade-route", commodity="corn", year=2021, measure="quantity")
        self.assertEqual(len(payload["items"]), 1)
        route = payload["items"][0]
        self.assertEqual(route["sourceTable"], "trade_route_facts")
        self.assertEqual(route["routeSource"], "customs_port")
        self.assertEqual(route["destination"]["locationCode"], "CNNHN")
        self.assertEqual(route["destination"]["nodeType"], "port")
        self.assertEqual(route["quantity"], 50.0)
        self.assertAlmostEqual(payload["mappingStats"]["coverageRatio"], 0.5)

    def test_quantity_and_value_are_separate_and_file_retry_is_idempotent(self):
        rows = [{
            "period": "2021-10", "flow": "imports", "hs_code": "1005", "partner": "840", "port_code": "CNNHN",
            "quantity": 50, "quantity_unit": "metric_ton", "trade_value": 1000, "value_unit": "USD", "source_row_id": "row-2", "source_url": "https://customs.example/export",
        }]
        first = import_customs_port_rows(rows, session_factory=self.session_factory, file_hash="customs-file-2")
        retry = import_customs_port_rows(rows, session_factory=self.session_factory, file_hash="customs-file-2")
        self.assertEqual(first["factCount"], 2)
        self.assertEqual(first["rowCount"], 1)
        self.assertTrue(retry["duplicate"])
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(TradeRouteFact)).all()), 2)

    def test_unknown_port_is_rejected_without_writing_facts(self):
        with self.assertRaises(CustomsPortImportError):
            import_customs_port_rows([
                {"period": "2021-10", "flow": "imports", "hs_code": "1005", "partner": "840",
                 "port_code": "CNXXX", "quantity": 50, "quantity_unit": "metric_ton", "source_row_id": "row-3", "source_url": "https://customs.example/export"}
            ], session_factory=self.session_factory, file_hash="customs-file-3")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(TradeRouteFact)).all(), [])

    def test_export_route_starts_at_port(self):
        with Session(self.engine) as session:
            session.add(MaterialRecord(
                record_id="baseline-export", sub_category="corn", metric_type="trade_flow", value=80,
                unit="metric_ton", region="M49 156", period=datetime(2021, 10, 1), source="comtrade",
                raw_metadata={"flow": "exports", "originCode": "156", "destinationCode": "840", "partnerCode": "840", "reporterCode": "156"},
                geo_ref={"country_code": "156"},
            ))
            session.commit()
        result = import_customs_port_rows([
            {"period": "2021-10", "flow": "exports", "hs_code": "1005", "partner": "840", "port_code": "CNNHN",
             "quantity": 20, "quantity_unit": "metric_ton", "source_row_id": "row-export", "source_url": "https://customs.example/export"}
        ], session_factory=self.session_factory, file_hash="customs-export-1")
        approve_route_batch(result["batchId"], reviewer="reviewer", session_factory=self.session_factory)
        payload = MapDataService(self.session_factory).get_layer("trade-route", commodity="corn", year=2021, measure="quantity")
        route = next(item for item in payload["items"] if item["flows"] == ["exports"])
        self.assertEqual(route["origin"]["locationCode"], "CNNHN")
        self.assertEqual(route["destination"]["code"], "840")

    def test_unique_port_name_creates_pending_alias(self):
        result = import_customs_port_rows([
            {"period": "2021-10", "flow": "imports", "hs_code": "1005", "partner": "840", "port_name": "Wuhan",
             "quantity": 1, "quantity_unit": "metric_ton", "source_row_id": "row-name", "source_url": "https://customs.example/export"}
        ], session_factory=self.session_factory, file_hash="customs-name-1")
        self.assertEqual(result["pendingAliasCount"], 1)
        with Session(self.engine) as session:
            alias = session.exec(select(TradeLocationAlias)).all()[0]
            self.assertEqual(alias.review_status, "pending")
            self.assertEqual(alias.locode, "CNNHN")

    def test_approved_registered_province_fact_renders_province_endpoint(self):
        with Session(self.engine) as session:
            session.add(TradeRouteFact(
                route_fact_id="province-fact-1",
                batch_id="province-batch-1",
                source="customs_cn_csv",
                source_row="2",
                period=datetime(2020, 1, 1),
                commodity="corn",
                hs_code="10059000",
                flow="imports",
                foreign_country_code="840",
                foreign_country_name="美国",
                locode=None,
                location_type="registered_province",
                domestic_region_code="110000",
                domestic_region_name="北京市",
                domestic_longitude=116.405285,
                domestic_latitude=39.904989,
                amount=50,
                unit="metric_ton",
                measure_type="quantity",
                evidence_id="province-evidence-1",
                review_status="approved",
            ))
            session.commit()
        payload = MapDataService(self.session_factory).get_layer("trade-route", commodity="corn", year=2021, measure="quantity")
        route = next(item for item in payload["items"] if item["routeSource"] == "customs_province")
        self.assertEqual(route["destination"]["nodeType"], "province")
        self.assertEqual(route["destination"]["provinceCode"], "110000")
        self.assertEqual(route["locationType"], "province")
        self.assertEqual(route["routeSource"], "customs_province")
        self.assertEqual(route["quantity"], 50.0)
        self.assertEqual(route["periodScope"], "all")
        self.assertTrue(route["availableForAllPeriods"])
        self.assertEqual(route["sourcePeriods"], ["2020-01"])
        self.assertEqual(payload["mappingStats"]["sourcePeriodScope"], "all")
        self.assertEqual(payload["mappingStats"]["customsProvinceSourcePeriods"], ["2020-01"])


if __name__ == "__main__":
    unittest.main()
