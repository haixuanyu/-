import unittest
import csv
import tempfile
from datetime import datetime
from pathlib import Path

from sqlmodel import SQLModel, Session, create_engine, select

from server.map_data import MapDataService
from server.material_store import MaterialRecord, TradeLocationProvenance, TradeLogisticsEvent, UNLocodeLocation
from server.trade_location_import import (
    TradeLocationImportError,
    export_unmapped_location_worklist,
    import_trade_location_rows,
    provenance_rows_from_events,
    provenance_rows_from_material_records,
)


class _Result:
    def __init__(self, rows):
        self.rows = list(rows)

    def all(self):
        return self.rows


class _Session:
    def __init__(self, sequences):
        self.sequences = [list(rows) for rows in sequences]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def exec(self, _statement):
        return _Result(self.sequences.pop(0) if self.sequences else [])


def _record(record_id="trade-1", value=100, flow="imports"):
    return MaterialRecord(
        record_id=record_id,
        sub_category="corn",
        metric_type="trade_flow",
        value=value,
        unit="metric_ton",
        region="840",
        period=datetime(2024, 1, 1),
        raw_metadata={"flow": flow, "originCode": "840", "destinationCode": "156"},
    )


class TradeLocationImportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine, tables=[
            MaterialRecord.__table__,
            UNLocodeLocation.__table__,
            TradeLocationProvenance.__table__,
            TradeLogisticsEvent.__table__,
        ])
        with Session(self.engine) as session:
            session.add(_record())
            session.add(UNLocodeLocation(
                locode="CNSHG",
                country_code="CN",
                location_code="SHG",
                name="Shanghai Pt",
                subdivision="SH",
                function="1-------",
                status="RL",
                longitude=122.067,
                latitude=30.6333,
                is_usable=True,
                category="port",
                release="2025-1",
            ))
            session.commit()

    def test_import_valid_city_provenance_and_idempotency(self):
        rows = [{
            "source_record_id": "trade-1",
            "locode": "CNSHG",
            "role": "destination",
            "amount": 60,
            "unit": "metric_ton",
            "measure_type": "quantity",
            "source": "customs_city",
            "evidence_id": "customs-1",
            "review_status": "approved",
            "reviewed_by": "tester",
        }]
        first = import_trade_location_rows(rows, session_factory=lambda: Session(self.engine))
        self.assertEqual(first["inserted"], 1)
        second = import_trade_location_rows(rows, session_factory=lambda: Session(self.engine))
        self.assertEqual(second["unchanged"], 1)

    def test_import_rejects_wrong_direction_and_over_allocation(self):
        with self.assertRaises(TradeLocationImportError):
            import_trade_location_rows([{
                "source_record_id": "trade-1", "locode": "CNSHG", "role": "origin",
                "amount": 10, "unit": "metric_ton", "measure_type": "quantity",
            }], session_factory=lambda: Session(self.engine))
        with self.assertRaises(TradeLocationImportError):
            import_trade_location_rows([{
                "source_record_id": "trade-1", "locode": "CNSHG", "role": "destination",
                "amount": 101, "unit": "metric_ton", "measure_type": "quantity",
            }], session_factory=lambda: Session(self.engine))

    def test_map_service_renders_city_endpoint_without_country_fallback(self):
        record = _record()
        provenance = TradeLocationProvenance(
            source_record_id="trade-1",
            locode="CNSHG",
            role="destination",
            amount=60,
            unit="metric_ton",
            measure_type="quantity",
            source="customs_city",
            evidence_id="customs-1",
            review_status="approved",
        )
        location = UNLocodeLocation(
            locode="CNSHG", country_code="CN", location_code="SHG", name="Shanghai Pt",
            subdivision="SH", function="1-------", status="RL", longitude=122.067,
            latitude=30.6333, is_usable=True, category="port", release="2025-1",
        )
        service = MapDataService(lambda: _Session([[record], [], [provenance], [location]]))
        warnings = []
        items, _updated = service._trade(
            _Session([[record], [], [provenance], [location]]),
            "corn", 2024, None, None, warnings,
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["mappingStatus"], "city-provenance")
        self.assertEqual(items[0]["destination"]["locationCode"], "CNSHG")
        self.assertEqual(items[0]["destination"]["nodeType"], "port")
        self.assertEqual(items[0]["amount"], 60)
        self.assertEqual(service._trade_mapping_stats["cityMappedRecordCount"], 1)

    def test_map_service_rejects_unknown_city_review_or_measure_tokens(self):
        record = _record()
        location = UNLocodeLocation(
            locode="CNSHG", country_code="CN", location_code="SHG", name="Shanghai Pt",
            subdivision="SH", function="1-------", status="RL", longitude=122.067,
            latitude=30.6333, is_usable=True, category="port", release="2025-1",
        )
        rows = [
            TradeLocationProvenance(
                source_record_id="trade-1", locode="CNSHG", role="destination", amount=60,
                unit="metric_ton", measure_type="not-a-measure", source="customs_city",
                evidence_id="bad-measure", review_status="approved",
            ),
            TradeLocationProvenance(
                source_record_id="trade-1", locode="CNSHG", role="destination", amount=40,
                unit="metric_ton", measure_type="quantity", source="customs_city-2",
                evidence_id="bad-review", review_status="in_review",
            ),
        ]
        service = MapDataService(lambda: _Session())
        warnings = []
        items, _updated = service._trade(
            _Session([[record], [], rows, [location]]), "corn", 2024, None, None, warnings,
        )
        self.assertEqual(items, [])
        self.assertEqual(service._trade_mapping_stats["mappedRecordCount"], 0)
        self.assertTrue(any("口径无效" in warning for warning in warnings))
        self.assertTrue(any("尚未审核" in warning for warning in warnings))

    def test_export_unmapped_location_worklist_keeps_amount_blank_and_role_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "corn-2024-city-unmapped.csv"
            result = export_unmapped_location_worklist(
                output,
                commodity="corn",
                year=2024,
                measure="quantity",
                session_factory=lambda: Session(self.engine),
            )
            self.assertEqual(result["exportedRecords"], 1)
            with output.open("r", encoding="utf-8-sig", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["source_record_id"], "trade-1")
            self.assertEqual(row["foreign_country_code"], "840")
            self.assertEqual(row["role"], "destination")
            self.assertEqual(row["record_amount"], "100.0")
            self.assertEqual(row["remaining_amount"], "100.0")
            self.assertEqual(row["locode"], "")
            self.assertEqual(row["amount"], "")

    def test_export_worklist_excludes_fully_mapped_usable_city(self):
        with Session(self.engine) as session:
            session.add(TradeLocationProvenance(
                source_record_id="trade-1", locode="CNSHG", role="destination",
                amount=100, unit="metric_ton", measure_type="quantity",
                source="customs_city", evidence_id="complete", review_status="approved",
            ))
            session.commit()
        with tempfile.TemporaryDirectory() as directory:
            result = export_unmapped_location_worklist(
                Path(directory) / "mapped.csv",
                commodity="corn",
                year=2024,
                measure="quantity",
                session_factory=lambda: Session(self.engine),
            )
            self.assertEqual(result["exportedRecords"], 0)
            self.assertEqual(result["mappedRecords"], 1)

    def test_rejected_logistics_events_do_not_become_city_rows(self):
        with Session(self.engine) as session:
            session.add(TradeLogisticsEvent(
                source="customs_detail", external_id="rejected-event",
                source_record_id="trade-1", flow="imports", amount=10,
                unit="metric_ton", measure_type="quantity", event_time=datetime(2024, 1, 1),
                port_code="CNSHG", status="rejected",
            ))
            session.commit()
            self.assertEqual(provenance_rows_from_events(session, commodity="corn", year=2024), [])

    def test_event_without_record_id_bridges_only_a_unique_trade_row(self):
        with Session(self.engine) as session:
            session.add(TradeLogisticsEvent(
                source="customs_detail", external_id="bridge-event",
                flow="imports", commodity="corn", foreign_country_code="840",
                amount=10, unit="metric_ton", measure_type="quantity",
                event_time=datetime(2024, 1, 15), port_code="CNSHG",
                source_url="https://example.test/evidence/bridge",
            ))
            session.commit()
            rows = provenance_rows_from_events(session, commodity="corn", year=2024)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_record_id"], "trade-1")
        self.assertEqual(rows[0]["raw_payload"]["sourceRecordLink"], "deterministic_bridge")

    def test_event_bridge_is_suppressed_when_trade_snapshot_is_ambiguous(self):
        with Session(self.engine) as session:
            session.add(_record(record_id="trade-duplicate"))
            session.add(TradeLogisticsEvent(
                source="customs_detail", external_id="ambiguous-event",
                flow="imports", commodity="corn", foreign_country_code="840",
                amount=10, unit="metric_ton", measure_type="quantity",
                event_time=datetime(2024, 1, 15), port_code="CNSHG",
            ))
            session.commit()
            self.assertEqual(provenance_rows_from_events(session, commodity="corn", year=2024), [])

    def test_material_record_detail_evidence_becomes_pending_city_row(self):
        with Session(self.engine) as session:
            record = _record(record_id="trade-embedded", value=80)
            record.source_url = "https://example.test/customs/aggregate"
            record.raw_metadata = {
                **(record.raw_metadata or {}),
                "logisticsEvidence": [{
                    "declarationNo": "D-embedded-1",
                    "portCode": "CNSHG",
                    "declaredQuantity": "30",
                    "declaredUnit": "metric_ton",
                    "sourceUrl": "https://example.test/customs/D-embedded-1",
                }],
            }
            session.add(record)
            session.commit()
            rows = provenance_rows_from_material_records(
                session, commodity="corn", year=2024, measure="quantity",
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_record_id"], "trade-embedded")
        self.assertEqual(rows[0]["locode"], "CNSHG")
        self.assertEqual(rows[0]["role"], "destination")
        self.assertEqual(rows[0]["amount"], 30.0)
        self.assertEqual(rows[0]["review_status"], "pending")
        self.assertEqual(rows[0]["raw_payload"]["sourceRecordLink"], "embedded_logistics_evidence")

    def test_material_record_aggregate_port_label_does_not_copy_record_value(self):
        with Session(self.engine) as session:
            record = _record(record_id="trade-aggregate-port", value=800)
            record.raw_metadata = {
                **(record.raw_metadata or {}),
                "logisticsEvidence": [{"portCode": "CNSHG"}],
            }
            session.add(record)
            session.commit()
            rows = provenance_rows_from_material_records(session, commodity="corn", year=2024)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
