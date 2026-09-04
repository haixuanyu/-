import unittest
from datetime import datetime
import json

from sqlmodel import Session, SQLModel, create_engine, select

from server.material_import_batches import (
    MaterialImportError,
    _canonical,
    _hash,
    _validated_payload,
    stage_validate_promote,
    validate_customs_window,
    rollback_material_import_batch,
)
from server.material_store import MaterialRecord, MaterialImportBatch, ensure_material_import_schema


def _record(value: float, *, record_id: str = "r-1", period: datetime | None = None):
    return {
        "record_id": record_id,
        "category": "agriculture",
        "sub_category": "corn",
        "region": "global",
        "metric_type": "price",
        "value": value,
        "unit": "USD/ton",
        "period": period or datetime(2025, 1, 1),
        "source": "test_source",
        "source_url": "https://example.test/source",
        "confidence": "test",
        "geo_scale": "global",
        "mom_change": None,
        "yoy_change": None,
        "fetched_at": datetime(2025, 1, 2),
        "raw_metadata": {"frequency": "monthly", "geoScope": "global"},
        "geo_ref": {},
    }


class MaterialImportBatchTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine)
        ensure_material_import_schema(self.engine)

    def session_factory(self):
        return Session(self.engine)

    def test_promotion_is_idempotent_and_rollback_restores_before_image(self):
        with Session(self.engine) as session:
            session.add(MaterialRecord(**_record(100)))
            session.commit()

        result = stage_validate_promote(
            [_record(125)],
            source="test_source",
            batch_id="batch-1",
            session_factory=self.session_factory,
        )
        self.assertEqual(result.updated, 1)
        self.assertFalse(result.idempotent)

        replay = stage_validate_promote(
            [_record(125)],
            source="test_source",
            batch_id="batch-1",
            session_factory=self.session_factory,
        )
        self.assertTrue(replay.idempotent)

        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(MaterialRecord)).one().value, 125)
        restored = rollback_material_import_batch("batch-1", session_factory=self.session_factory)
        self.assertEqual(restored["status"], "rolled_back")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(MaterialRecord)).one().value, 100)
            batch = session.exec(select(MaterialImportBatch)).one()
            self.assertEqual(batch.status, "rolled_back")

    def test_replacement_deletes_rows_and_rollback_puts_them_back(self):
        with Session(self.engine) as session:
            session.add_all([_material(_record(100, record_id="r-1")), _material(_record(200, record_id="r-2"))])
            session.commit()
        result = stage_validate_promote(
            [_record(110, record_id="r-1")],
            source="test_source",
            batch_id="batch-replace",
            coverage_start=datetime(2025, 1, 1),
            coverage_end=datetime(2025, 1, 1),
            replacement_scope={
                "replace": True,
                "source": "test_source",
                "commodities": ["corn"],
                "metrics": ["price"],
                "start": "2025-01-01T00:00:00",
                "end": "2025-01-01T00:00:00",
            },
            session_factory=self.session_factory,
        )
        self.assertEqual(result.deleted, 1)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(MaterialRecord)).all()), 1)
        rollback_material_import_batch("batch-replace", session_factory=self.session_factory)
        with Session(self.engine) as session:
            self.assertEqual({row.record_id for row in session.exec(select(MaterialRecord)).all()}, {"r-1", "r-2"})

    def test_customs_window_requires_both_directions_and_partner_rows(self):
        rows = []
        for metric, flow, value in (("imports", "imports", 100), ("exports", "exports", 80)):
            rows.append(_trade_record(metric, flow, "0", value, global_aggregate=True))
            rows.append(_trade_record("trade_flow", flow, "36", value, global_aggregate=False))
        report = validate_customs_window(
            rows,
            start=datetime(2025, 1, 1),
            end=datetime(2025, 1, 1),
            commodities=["corn"],
        )
        self.assertTrue(report["complete"])
        broken = [row for row in rows if row["raw_metadata"].get("flow") != "exports"]
        broken_report = validate_customs_window(
            broken,
            start=datetime(2025, 1, 1),
            end=datetime(2025, 1, 1),
            commodities=["corn"],
        )
        self.assertFalse(broken_report["complete"])
        self.assertTrue(broken_report["missingTotals"])

    def test_hash_is_stable_after_json_float_round_trip(self):
        payload = _record(429263.72785812395)
        validated = _validated_payload(payload)
        # Reproduce the precision change performed by a MySQL JSON round trip.
        round_tripped = json.loads(json.dumps(validated, ensure_ascii=False))
        round_tripped["value"] = 429263.7278581239
        self.assertEqual(_hash(validated), _hash(round_tripped))
        self.assertEqual(_canonical(validated), _canonical(round_tripped))

    def test_failed_file_hash_batch_can_be_replayed(self):
        first = stage_validate_promote(
            [_record(125, record_id="failed-replay")],
            source="test_source",
            batch_id="batch-failed-replay-1",
            file_hash="f" * 64,
            session_factory=self.session_factory,
        )
        self.assertEqual(first.status, "active")
        # Mark the batch failed and leave its stage rows in place, matching a
        # validation failure that happened before promotion.
        with Session(self.engine) as session:
            batch = session.exec(select(MaterialImportBatch).where(MaterialImportBatch.batch_id == first.batch_id)).one()
            batch.status = "failed"
            session.add(batch)
            session.commit()
        replay = stage_validate_promote(
            [_record(130, record_id="failed-replay")],
            source="test_source",
            batch_id="batch-failed-replay-2",
            file_hash="f" * 64,
            session_factory=self.session_factory,
        )
        self.assertEqual(replay.status, "active")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(MaterialRecord)).one().value, 130)


def _material(row):
    return MaterialRecord(**row)


def _trade_record(metric, flow, partner, value, *, global_aggregate):
    row = _record(value, record_id=f"{metric}-{flow}-{partner}")
    row.update({"metric_type": metric, "unit": "metric_ton", "raw_metadata": {
        "frequency": "monthly",
        "geoScope": "China",
        "flow": flow,
        "partnerCode": partner,
        "globalAggregate": global_aggregate,
    }})
    return row


if __name__ == "__main__":
    unittest.main()
