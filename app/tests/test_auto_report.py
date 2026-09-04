import asyncio
import json
from datetime import date
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from urllib.error import URLError

from app.reporting.generation import (
    GenerationResult,
    generate_report_if_needed,
    has_new_source_data,
)
from app.reporting.source import PreparedReport
from pydantic import BaseModel
from datasources.auto_report import count_persisted_changes, trigger_report_if_updated


class FakeResponse:
    def __init__(self, payload: dict):
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self) -> bytes:
        return self.body


class AutoReportTriggerTests(TestCase):
    def test_counts_eia_and_openmeteo_changes_and_ignores_failures(self) -> None:
        self.assertEqual(
            count_persisted_changes(
                [{"inserted": 2}, {"inserted": 0}, {"inserted": -1}],
                count_fields=("inserted",),
            ),
            2,
        )
        self.assertEqual(
            count_persisted_changes(
                [{"obs_inserted": 3, "fcst_inserted": 4}, {"obs_inserted": -1, "fcst_inserted": 0}],
                count_fields=("obs_inserted", "fcst_inserted"),
            ),
            7,
        )

    def test_no_change_skips_without_calling_report_app(self) -> None:
        def unexpected_call(*args, **kwargs):
            self.fail("report app should not be called for a no-op update")

        result = trigger_report_if_updated(
            source="eia",
            results=[{"inserted": 0}],
            count_fields=("inserted",),
            environ={},
            opener=unexpected_call,
        )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "no_changes")

    def test_changed_rows_call_existing_idempotent_generate_endpoint(self) -> None:
        captured = {}

        def fake_open(request, *, timeout):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["timeout"] = timeout
            return FakeResponse({
                "source": "openmeteo",
                "status": "generated",
                "message": "简报生成成功",
                "report_id": 19,
            })

        result = trigger_report_if_updated(
            source="openmeteo",
            results=[{"obs_inserted": 2, "fcst_inserted": 1}],
            count_fields=("obs_inserted", "fcst_inserted"),
            environ={
                "REPORT_APP_BASE_URL": "http://reports.local:8765/",
                "REPORT_TRIGGER_TIMEOUT_SECONDS": "30",
            },
            opener=fake_open,
        )

        self.assertEqual(captured, {
            "url": "http://reports.local:8765/api/reports/openmeteo/generate",
            "method": "POST",
            "timeout": 30.0,
        })
        self.assertEqual(result["status"], "generated")
        self.assertEqual(result["changed_rows"], 3)
        self.assertEqual(result["report_id"], 19)

    def test_disabled_or_failed_callback_does_not_raise(self) -> None:
        disabled = trigger_report_if_updated(
            source="eia",
            results=[{"inserted": 1}],
            count_fields=("inserted",),
            environ={"AUTO_REPORT_ENABLED": "false"},
        )
        with patch("datasources.auto_report.logger.exception") as log_exception:
            failed = trigger_report_if_updated(
                source="eia",
                results=[{"inserted": 1}],
                count_fields=("inserted",),
                environ={},
                opener=lambda *args, **kwargs: (_ for _ in ()).throw(URLError("offline")),
            )

        self.assertEqual(disabled["status"], "disabled")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["reason"], "report_callback_failed")
        log_exception.assert_called_once()


class ReportGenerationConcurrencyTests(IsolatedAsyncioTestCase):
    async def test_same_source_generation_is_serialized(self) -> None:
        active = 0
        max_active = 0

        async def fake_generate(*, source, session, force):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            return GenerationResult(
                source=source,
                status="skipped",
                message="test",
            )

        with patch(
            "app.reporting.generation._generate_report_if_needed_unlocked",
            side_effect=fake_generate,
        ):
            await asyncio.gather(
                generate_report_if_needed(source="eia", session=None),
                generate_report_if_needed(source="eia", session=None),
            )

        self.assertEqual(max_active, 1)


class ReportVersionDecisionTests(TestCase):
    def test_same_day_revision_triggers_and_same_revision_skips(self) -> None:
        current = "a" * 64
        self.assertTrue(
            has_new_source_data(
                current_data_as_of=date(2026, 8, 28),
                previous_data_as_of=date(2026, 8, 28),
                current_source_revision="b" * 64,
                previous_source_revision=current,
            )
        )
        self.assertFalse(
            has_new_source_data(
                current_data_as_of=date(2026, 8, 28),
                previous_data_as_of=date(2026, 8, 28),
                current_source_revision=current,
                previous_source_revision=current,
            )
        )

    def test_legacy_report_without_revision_refreshes_once(self) -> None:
        self.assertTrue(
            has_new_source_data(
                current_data_as_of=date(2026, 8, 28),
                previous_data_as_of=date(2026, 8, 28),
                current_source_revision="a" * 64,
                previous_source_revision=None,
            )
        )

    def test_prepared_report_fingerprint_includes_pipeline_and_input(self) -> None:
        class Input(BaseModel):
            value: str

        first = PreparedReport.from_input(
            source="eia",
            report_input=Input(value="one"),
            data_as_of=date(2026, 8, 28),
        )
        same = PreparedReport.from_input(
            source="eia",
            report_input=Input(value="one"),
            data_as_of=date(2026, 8, 28),
        )
        changed = PreparedReport.from_input(
            source="eia",
            report_input=Input(value="two"),
            data_as_of=date(2026, 8, 28),
        )
        self.assertEqual(first.source_revision, same.source_revision)
        self.assertNotEqual(first.source_revision, changed.source_revision)
