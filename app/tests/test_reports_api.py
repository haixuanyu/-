import json
import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from pydantic_ai import Agent, AgentRunResultEvent, PartDeltaEvent, PartStartEvent
from pydantic_ai.messages import ToolCallPart, ToolCallPartDelta
from pydantic_ai.models.test import TestModel
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.api.reports import (
    _stream_report_generation,
    generate_report,
    get_report_history,
    render_historical_report,
    render_historical_report_markdown,
)
from app.reporting.agent_stream import run_agent_with_text_stream
from app.reporting.generation import GenerationResult, ReportGenerationTimeout
from app.reporting.models import GeneratedReport


class _FakeAgentEvents:
    def __init__(self, events: list[object]) -> None:
        self.events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for event in self.events:
            yield event


class _FakeStreamingAgent:
    def run_stream_events(self, prompt: str, *, deps: object):
        return _FakeAgentEvents([
            PartStartEvent(
                index=0,
                part=ToolCallPart(
                    "final_result",
                    '{"summary":"直',
                ),
            ),
            PartDeltaEvent(
                index=0,
                delta=ToolCallPartDelta(
                    args_delta='接","key_points":["每个字"]}',
                ),
            ),
            AgentRunResultEvent(
                result=SimpleNamespace(output="validated"),
            ),
        ])


class AgentStreamForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_structured_model_events_are_forwarded_without_json_envelope(self) -> None:
        received: list[str] = []
        result = await run_agent_with_text_stream(
            _FakeStreamingAgent(),
            "test prompt",
            deps=object(),
            on_text=received.append,
        )

        self.assertEqual(result.output, "validated")
        self.assertEqual("".join(received), "\n\n直接\n- 每个字")

    async def test_optional_provisional_deltas_are_emitted_before_validation(self) -> None:
        received: list[str] = []
        result = await run_agent_with_text_stream(
            _FakeStreamingAgent(),
            "test prompt",
            deps=object(),
            on_text=received.append,
            stream_deltas=True,
        )

        self.assertEqual(result.output, "validated")
        self.assertEqual("".join(received[:2]), "\n\n直")
        self.assertEqual("".join(received), "\n\n直接\n- 每个字")

    async def test_pydantic_ai_native_stream_events_are_consumed(self) -> None:
        agent = Agent(
            TestModel(
                custom_output_args={
                    "summary": "原生事件",
                    "key_points": ["无需等待落库"],
                },
            ),
            output_type=dict[str, object],
        )
        received: list[str] = []

        result = await run_agent_with_text_stream(
            agent,
            "test prompt",
            deps=object(),
            on_text=received.append,
        )

        self.assertEqual(result.output["summary"], "原生事件")
        self.assertIn("原生事件", "".join(received))
        self.assertIn("无需等待落库", "".join(received))


class GenerateReportApiTests(unittest.IsolatedAsyncioTestCase):
    async def assert_result_is_returned(self, status: str) -> None:
        expected = GenerationResult(
            source="eia",
            status=status,
            message="test result",
            report_id=8 if status != "no_data" else None,
        )

        with patch(
            "app.api.reports.generate_report_if_needed",
            new=AsyncMock(return_value=expected),
        ):
            result = await generate_report("eia", session=None)

        self.assertEqual(result, expected)

    async def test_generated_result_returns_normally(self) -> None:
        await self.assert_result_is_returned("generated")

    async def test_skipped_result_returns_normally(self) -> None:
        await self.assert_result_is_returned("skipped")

    async def test_no_data_result_returns_normally(self) -> None:
        await self.assert_result_is_returned("no_data")

    async def test_unknown_source_is_not_sent_to_the_ai(self) -> None:
        with self.assertRaises(HTTPException) as context:
            await generate_report("unknown", session=None)

        self.assertEqual(context.exception.status_code, 404)

    async def test_timeout_returns_safe_gateway_timeout(self) -> None:
        with patch(
            "app.api.reports.generate_report_if_needed",
            new=AsyncMock(side_effect=ReportGenerationTimeout("provider details")),
        ):
            with self.assertRaises(HTTPException) as context:
                await generate_report("eia", session=Mock())

        self.assertEqual(context.exception.status_code, 504)
        self.assertNotIn("provider details", str(context.exception.detail))


class StreamReportApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        GeneratedReport.__table__.create(self.engine)

    def tearDown(self) -> None:
        self.engine.dispose()

    async def test_stream_report_generation_emits_markdown_one_character_at_a_time(self) -> None:
        with Session(self.engine) as session:
            report = GeneratedReport(
                source="eia",
                data_as_of=date(2026, 8, 20),
                generated_at=datetime(2026, 8, 21, 9, 0),
                report_response={"analysis": {}, "search": {"calls": []}},
                report_ir={
                    "title": "流式测试",
                    "subtitle": None,
                    "blocks": [{"type": "paragraph", "text": "第一字"}],
                },
            )
            session.add(report)
            session.commit()
            session.refresh(report)

            expected = GenerationResult(
                source="eia",
                status="generated",
                message="简报生成成功",
                report_id=report.id,
            )
            with patch("app.api.reports.generate_report_if_needed", new=AsyncMock(return_value=expected)):
                chunks = [
                    chunk
                    async for chunk in _stream_report_generation(
                        source="eia",
                        session=session,
                        force=True,
                    )
                ]

        parsed = []
        for chunk in chunks:
            lines = chunk.strip().splitlines()
            parsed.append((lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))))

        tokens = [data["text"] for event, data in parsed if event == "token"]
        age_days = max((date.today() - date(2026, 8, 20)).days, 0)
        self.assertEqual("".join(tokens), f"# 流式测试\n\n\u003e 数据截至：2026-08-20\n\u003e 简报生成：2026-08-21 09:00\n\u003e 数据已滞后，距今 {age_days} 天\n\n第一字\n")
        self.assertTrue(all(len(token) == 1 for token in tokens))
        self.assertEqual(parsed[0][0], "status")
        self.assertEqual(parsed[-1][0], "complete")

    async def test_stream_report_generation_forwards_ai_text_before_final_report(self) -> None:
        with Session(self.engine) as session:
            report = GeneratedReport(
                source="eia",
                data_as_of=date(2026, 8, 20),
                generated_at=datetime(2026, 8, 21, 9, 0),
                report_response={"analysis": {}, "search": {"calls": []}},
                report_ir={
                    "title": "原生流测试",
                    "subtitle": None,
                    "blocks": [{"type": "paragraph", "text": "最终报告"}],
                },
            )
            session.add(report)
            session.commit()
            session.refresh(report)

            expected = GenerationResult(
                source="eia",
                status="generated",
                message="简报生成成功",
                report_id=report.id,
            )

            async def fake_generate(**kwargs):
                await kwargs["on_text"]("模型直接输出")
                return expected

            with patch(
                "app.api.reports.generate_report_if_needed",
                new=AsyncMock(side_effect=fake_generate),
            ):
                chunks = [
                    chunk
                    async for chunk in _stream_report_generation(
                        source="eia",
                        session=session,
                        force=True,
                    )
                ]

        parsed = []
        for chunk in chunks:
            lines = chunk.strip().splitlines()
            parsed.append((lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))))

        tokens = [data["text"] for event, data in parsed if event == "token"]
        self.assertEqual("".join(tokens), "## AI 实时分析\n\n模型直接输出")
        self.assertTrue(all(len(token) == 1 for token in tokens))
        self.assertIn("AI 正在实时输出", [data["message"] for event, data in parsed if event == "status"])
        self.assertEqual(parsed[-1][0], "complete")

    async def test_stream_report_generation_closes_session_when_client_disconnects_early(self) -> None:
        session = Mock()
        stream = _stream_report_generation(
            source="eia",
            session=session,
            force=True,
        )

        first_chunk = await anext(stream)
        await stream.aclose()

        self.assertIn("event: status", first_chunk)
        session.close.assert_called_once_with()


class HistoricalReportApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        GeneratedReport.__table__.create(self.engine)

    def tearDown(self) -> None:
        self.engine.dispose()

    def add_report(
        self,
        session: Session,
        *,
        source: str,
        title: str,
        generated_at: datetime,
    ) -> GeneratedReport:
        report = GeneratedReport(
            source=source,
            data_as_of=date(2026, 8, 20),
            generated_at=generated_at,
            report_response={
                "analysis": {"summary": f"{title} 摘要"},
                "search": {"calls": []},
            },
            report_ir={
                "title": title,
                "subtitle": "历史版本测试",
                "blocks": [],
            },
        )
        session.add(report)
        session.commit()
        session.refresh(report)
        return report

    def test_history_is_paginated_newest_first_and_source_scoped(self) -> None:
        with Session(self.engine) as session:
            older = self.add_report(
                session,
                source="eia",
                title="旧版能源简报",
                generated_at=datetime(2026, 8, 20, 9, 0),
            )
            newer = self.add_report(
                session,
                source="eia",
                title="新版能源简报",
                generated_at=datetime(2026, 8, 21, 9, 0),
            )
            self.add_report(
                session,
                source="gdacs",
                title="灾害简报",
                generated_at=datetime(2026, 8, 22, 9, 0),
            )

            first_page = get_report_history(
                "eia",
                session,
                offset=0,
                limit=1,
            )
            second_page = get_report_history(
                "eia",
                session,
                offset=1,
                limit=1,
            )

        self.assertEqual(first_page.total, 2)
        self.assertEqual([item.id for item in first_page.items], [newer.id])
        self.assertEqual([item.id for item in second_page.items], [older.id])
        self.assertEqual(first_page.items[0].report["analysis"]["summary"], "新版能源简报 摘要")

    def test_render_history_uses_exact_source_and_report_id(self) -> None:
        with Session(self.engine) as session:
            older = self.add_report(
                session,
                source="eia",
                title="指定历史版本",
                generated_at=datetime(2026, 8, 20, 9, 0),
            )
            self.add_report(
                session,
                source="eia",
                title="最新版本",
                generated_at=datetime(2026, 8, 21, 9, 0),
            )

            response = render_historical_report("eia", older.id, session)

            with self.assertRaises(HTTPException) as context:
                render_historical_report("gdacs", older.id, session)

        html = response.body.decode("utf-8")
        self.assertIn("指定历史版本", html)
        self.assertNotIn("最新版本", html)
        self.assertEqual(context.exception.status_code, 404)

    def test_render_history_markdown_uses_exact_source_and_report_id(self) -> None:
        with Session(self.engine) as session:
            older = self.add_report(
                session,
                source="eia",
                title="指定历史 Markdown 版本",
                generated_at=datetime(2026, 8, 20, 9, 0),
            )
            self.add_report(
                session,
                source="eia",
                title="最新版本",
                generated_at=datetime(2026, 8, 21, 9, 0),
            )

            response = render_historical_report_markdown("eia", older.id, session)

        self.assertIn("指定历史 Markdown 版本", response.markdown)
        self.assertNotIn("最新版本", response.markdown)
        self.assertEqual(response.charts, [])
