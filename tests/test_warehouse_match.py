import unittest
from datetime import datetime

from sqlmodel import SQLModel, Session, create_engine, select

from server.material_store import (
    MaterialRecord,
    TradeLogisticsEvent,
    TradeWarehouseAllocation,
    TradeWarehouseMatchCandidate,
    WarehouseLocation,
    WarehouseSourceRecord,
)
from server.warehouse_match import (
    generate_match_candidates,
    promote_approved_candidates,
    review_candidates,
)


class WarehouseMatchTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add_all([
                MaterialRecord(
                    record_id="trade-direct", sub_category="corn", metric_type="trade_flow",
                    value=100, unit="metric_ton", region="840", period=datetime(2024, 1, 1),
                    raw_metadata={"originCode": "840", "destinationCode": "156", "partnerCode": "840", "flow": "imports"},
                ),
                MaterialRecord(
                    record_id="trade-bridge", sub_category="corn", metric_type="trade_flow",
                    value=80, unit="metric_ton", region="840", period=datetime(2024, 2, 1),
                    raw_metadata={"originCode": "840", "destinationCode": "156", "partnerCode": "840", "flow": "imports"},
                ),
                WarehouseLocation(
                    warehouse_id="WH-SH", name="上海仓", longitude=121.47, latitude=31.23,
                    country_code="156", category="省级库", active=True,
                ),
                WarehouseLocation(
                    warehouse_id="WH-OFF", name="停用仓", longitude=121.4, latitude=31.2,
                    country_code="156", category="省级库", active=False,
                ),
                WarehouseSourceRecord(
                    source="wms", external_id="wms-sh", warehouse_id="WH-SH",
                    name="上海仓来源", status="confirmed",
                ),
                TradeLogisticsEvent(
                    source="wms", external_id="receipt-1", source_record_id="trade-direct",
                    warehouse_id="WH-SH", amount=60, unit="metric_ton", measure_type="quantity",
                    flow="imports", commodity="corn", event_time=datetime(2024, 1, 5),
                ),
                TradeLogisticsEvent(
                    source="wms", external_id="receipt-2", source_record_id="trade-direct",
                    external_warehouse_ref="wms-sh", amount=40, unit="metric_ton", measure_type="quantity",
                    flow="imports", commodity="corn", event_time=datetime(2024, 1, 8),
                ),
                TradeLogisticsEvent(
                    source="customs_detail", external_id="declaration-1",
                    warehouse_id="WH-SH", amount=80, unit="metric_ton", measure_type="quantity",
                    flow="imports", commodity="corn", foreign_country_code="840", event_time=datetime(2024, 2, 3),
                ),
            ])
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    def _session(self):
        return Session(self.engine)

    def test_direct_and_unique_bridge_candidates_are_pending_and_idempotent(self):
        result = generate_match_candidates(
            commodity="corn", year=2024, measure="quantity",
            session_factory=self._session, write_candidates=True,
        )
        self.assertEqual(result["sourceRecordCount"], 2)
        self.assertEqual(result["candidateCount"], 3)
        self.assertEqual(result["amountByUnit"], {"metric_ton": 180.0})
        self.assertEqual(result["autoReviewCount"], 3)
        self.assertTrue(all(row.get("candidate_id") for row in result["candidates"]))
        second = generate_match_candidates(
            commodity="corn", year=2024, measure="quantity",
            session_factory=self._session, write_candidates=True,
        )
        self.assertEqual(second["candidateCount"], 3)
        with Session(self.engine) as session:
            rows = session.exec(select(TradeWarehouseMatchCandidate)).all()
            self.assertEqual({row.match_method for row in rows}, {"exact_record_warehouse", "external_warehouse_reference", "document_bridge"})
            self.assertTrue(all(row.review_status == "pending" for row in rows))

    def test_review_then_promote_uses_validated_allocation_import(self):
        generate_match_candidates(
            commodity="corn", year=2024, measure="quantity",
            session_factory=self._session, write_candidates=True,
        )
        with Session(self.engine) as session:
            ids = [int(row.id) for row in session.exec(select(TradeWarehouseMatchCandidate)).all()]
        review_candidates(ids, status="approved", reviewer="tester", session_factory=self._session)
        result = promote_approved_candidates(session_factory=self._session)
        self.assertEqual(result["candidateCount"], 3)
        with Session(self.engine) as session:
            allocations = session.exec(select(TradeWarehouseAllocation)).all()
            self.assertEqual({row.source_record_id for row in allocations}, {"trade-direct", "trade-bridge"})
            direct = next(row for row in allocations if row.source_record_id == "trade-direct")
            self.assertEqual(direct.allocated_quantity, 100.0)
            self.assertEqual(direct.review_status, "approved")
            self.assertIn("wms:receipt-1", direct.evidence_ids)
            candidates = session.exec(select(TradeWarehouseMatchCandidate)).all()
            self.assertTrue(all(row.review_status == "applied" for row in candidates))

    def test_inactive_warehouse_is_not_a_candidate(self):
        with Session(self.engine) as session:
            session.add(TradeLogisticsEvent(
                source="wms", external_id="receipt-off", source_record_id="trade-direct",
                warehouse_id="WH-OFF", amount=10, unit="metric_ton", measure_type="quantity",
            ))
            session.commit()
        result = generate_match_candidates(
            commodity="corn", year=2024, measure="quantity", session_factory=self._session,
        )
        self.assertEqual(result["candidateCount"], 3)
        self.assertTrue(any("warehouse_not_usable" in warning for warning in result["warnings"]))

    def test_partial_event_keeps_record_unresolved_for_remaining_worklist(self):
        with Session(self.engine) as session:
            session.add(MaterialRecord(
                record_id="trade-partial", sub_category="corn", metric_type="trade_flow",
                value=50, unit="metric_ton", region="840", period=datetime(2024, 3, 1),
                raw_metadata={"originCode": "840", "destinationCode": "156", "partnerCode": "840", "flow": "imports"},
            ))
            session.add(TradeLogisticsEvent(
                source="wms", external_id="receipt-partial", source_record_id="trade-partial",
                warehouse_id="WH-SH", amount=30, unit="metric_ton", measure_type="quantity",
            ))
            session.commit()
        result = generate_match_candidates(
            commodity="corn", year=2024, measure="quantity", session_factory=self._session,
        )
        self.assertEqual(result["amountByUnit"], {"metric_ton": 210.0})
        self.assertEqual(result["unresolvedRecordCount"], 1)

    def test_removed_source_event_supersedes_old_pending_candidate(self):
        generate_match_candidates(
            commodity="corn", year=2024, measure="quantity",
            session_factory=self._session, write_candidates=True,
        )
        with Session(self.engine) as session:
            bridge = session.exec(select(TradeLogisticsEvent).where(TradeLogisticsEvent.external_id == "declaration-1")).one()
            session.delete(bridge)
            session.commit()
        generate_match_candidates(
            commodity="corn", year=2024, measure="quantity",
            session_factory=self._session, write_candidates=True,
        )
        with Session(self.engine) as session:
            statuses = {row.match_method: row.review_status for row in session.exec(select(TradeWarehouseMatchCandidate)).all()}
            self.assertEqual(statuses["document_bridge"], "superseded")


if __name__ == "__main__":
    unittest.main()
