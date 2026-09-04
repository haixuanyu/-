import tempfile
import unittest
from pathlib import Path

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from server.customs_csv_stage import (
    _context_from_referrer,
    _read_csv,
    build_event_rows,
    build_province_route_rows,
    stage_customs_csv,
)
from server.map_data import ensure_map_schema
from server.material_store import TradeLogisticsEvent


CSV_TEXT = (
    "商品编码,商品名称,注册地编码,注册地名称,贸易伙伴编码,贸易伙伴名称,"
    "贸易方式编码,贸易方式名称,第一数量,第一计量单位,第二数量,第二计量单位,人民币,\n"
    "10059000,玉米，种用除外,11,北京市,347,乌克兰,10,一般贸易,1500,千克,0,?,123456,\n"
)

SOYBEAN_CSV_TEXT = (
    "商品编码,商品名称,注册地编码,注册地名称,贸易伙伴编码,贸易伙伴名称,"
    "贸易方式编码,贸易方式名称,第一数量,第一计量单位,第二数量,第二计量单位,人民币,\n"
    "12019010,黄大豆，种用除外,11,北京市,402,阿根廷,10,一般贸易,2000,千克,0,?,600000,\n"
)

IRON_ORE_CSV_TEXT = (
    "商品编码,商品名称,注册地编码,注册地名称,贸易伙伴编码,贸易伙伴名称,"
    "贸易方式编码,贸易方式名称,第一数量,第一计量单位,第二数量,第二计量单位,人民币,\n"
    "25020000,未焙烧的黄铁矿,11,北京市,840,美国,10,一般贸易,3000,千克,0,?,900000,\n"
    "26011120,平均粒度不小于0.8mm但不大于6.3mm的未烧结铁矿砂及其精矿,31,上海市,36,澳大利亚,10,一般贸易,5000,千克,0,?,1200000,\n"
)

ZERO_QUANTITY_CSV_TEXT = (
    "商品编码,商品名称,注册地编码,注册地名称,贸易伙伴编码,贸易伙伴名称,"
    "贸易方式编码,贸易方式名称,第一数量,第一计量单位,第二数量,第二计量单位,人民币,\n"
    "26011110,未烧结铁矿砂,11,北京市,840,美国,10,一般贸易,0,千克,0,?,244,\n"
)

CRUDE_OIL_CSV_TEXT = (
    "商品编码,商品名称,注册地编码,注册地名称,贸易伙伴编码,贸易伙伴名称,"
    "贸易方式编码,贸易方式名称,第一数量,第一计量单位,第二数量,第二计量单位,人民币,\n"
    "27090000,石油原油及从沥青矿物提取的原油,31,上海市,643,俄罗斯,10,一般贸易,12000,千克,0,?,72000000,\n"
)


class CustomsCsvStageTests(unittest.TestCase):
    def test_reads_gbk_csv_and_builds_quantity_and_value_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "customs.csv"
            path.write_bytes(CSV_TEXT.encode("gb18030"))
            rows, encoding, headers = _read_csv(path)
            period, flow = _context_from_referrer(
                "https://stats.customs.gov.cn/queryData/queryDataList?"
                "year=2020&startMonth=1&endMonth=1&iEType=1"
            )
            events, totals = build_event_rows(
                rows,
                path=path,
                file_hash="a" * 64,
                encoding=encoding,
                period=period,
                flow=flow,
                source_id="test_customs",
                source_url="https://stats.customs.gov.cn/queryData/queryDataList",
            )

        self.assertEqual(encoding, "gb18030")
        self.assertIn("商品编码", headers)
        self.assertEqual(flow, "imports")
        self.assertEqual(period.strftime("%Y-%m"), "2020-01")
        self.assertEqual(len(events), 2)
        self.assertEqual(totals["quantity:metric_ton"], 1.5)
        self.assertEqual(totals["value:CNY"], 123456.0)
        self.assertEqual({event["measure_type"] for event in events}, {"quantity", "value"})
        self.assertEqual({event["foreign_country_code"] for event in events}, {"804"})

    def test_staging_is_idempotent(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        ensure_map_schema(engine)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "customs.csv"
            path.write_bytes(CSV_TEXT.encode("gb18030"))
            session_factory = lambda: Session(engine)
            first = stage_customs_csv(
                path,
                session_factory=session_factory,
                source_id="test_customs",
                period="2020-01",
                flow="imports",
            )
            retry = stage_customs_csv(
                path,
                session_factory=session_factory,
                source_id="test_customs",
                period="2020-01",
                flow="imports",
            )

        self.assertEqual(first["event_inserted"], 2)
        self.assertEqual(retry["event_inserted"], 0)
        self.assertEqual(retry["event_unchanged"], 2)
        with Session(engine) as session:
            self.assertEqual(len(session.exec(select(TradeLogisticsEvent)).all()), 2)

    def test_soybean_rows_build_registered_province_route_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "soybean.csv"
            path.write_bytes(SOYBEAN_CSV_TEXT.encode("gb18030"))
            rows, encoding, _headers = _read_csv(path)
            period, flow = _context_from_referrer(
                "https://stats.customs.gov.cn/queryData/queryDataList?"
                "year=2020&startMonth=1&endMonth=1&iEType=1"
            )
            facts, totals = build_province_route_rows(
                rows,
                path=path,
                file_hash="b" * 64,
                encoding=encoding,
                period=period,
                flow=flow,
                source_id="test_customs",
                source_url="https://customs.example/export",
                batch_id="customs-province-test",
            )

        self.assertEqual(len(facts), 2)
        self.assertEqual({fact["commodity"] for fact in facts}, {"soybean"})
        self.assertEqual({fact["location_type"] for fact in facts}, {"registered_province"})
        self.assertEqual({fact["domestic_region_code"] for fact in facts}, {"110000"})
        self.assertEqual({fact["locode"] for fact in facts}, {None})
        self.assertEqual(totals["quantity:metric_ton"], 2.0)
        self.assertEqual(totals["value:CNY"], 600000.0)

    def test_iron_ore_export_codes_share_existing_iron_ore_category(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "iron-ore.csv"
            path.write_bytes(IRON_ORE_CSV_TEXT.encode("gb18030"))
            rows, encoding, _headers = _read_csv(path)
            period, flow = _context_from_referrer(
                "https://stats.customs.gov.cn/queryData/queryDataList?"
                "year=2020&startMonth=1&endMonth=1&iEType=1"
            )
            facts, totals = build_province_route_rows(
                rows,
                path=path,
                file_hash="c" * 64,
                encoding=encoding,
                period=period,
                flow=flow,
                source_id="test_customs",
                source_url="https://customs.example/export",
                batch_id="customs-province-iron-ore-test",
            )

        self.assertEqual(len(facts), 4)
        self.assertEqual({fact["commodity"] for fact in facts}, {"iron_ore"})
        self.assertEqual(totals["quantity:metric_ton"], 8.0)
        self.assertEqual(totals["value:CNY"], 2100000.0)

    def test_zero_quantity_row_keeps_value_evidence_without_fabricating_volume(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "zero-quantity.csv"
            path.write_bytes(ZERO_QUANTITY_CSV_TEXT.encode("gb18030"))
            rows, encoding, _headers = _read_csv(path)
            period, flow = _context_from_referrer(
                "https://stats.customs.gov.cn/queryData/queryDataList?"
                "year=2020&startMonth=1&endMonth=1&iEType=1"
            )
            events, totals = build_event_rows(
                rows,
                path=path,
                file_hash="d" * 64,
                encoding=encoding,
                period=period,
                flow=flow,
                source_id="test_customs",
                source_url="https://customs.example/export",
            )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["measure_type"], "value")
        self.assertEqual(totals["quantity:metric_ton"], 0.0)
        self.assertEqual(totals["value:CNY"], 244.0)

    def test_crude_oil_export_code_uses_existing_crude_oil_category(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "crude-oil.csv"
            path.write_bytes(CRUDE_OIL_CSV_TEXT.encode("gb18030"))
            rows, encoding, _headers = _read_csv(path)
            period, flow = _context_from_referrer(
                "https://stats.customs.gov.cn/queryData/queryDataList?"
                "year=2020&startMonth=1&endMonth=1&iEType=1"
            )
            facts, totals = build_province_route_rows(
                rows,
                path=path,
                file_hash="e" * 64,
                encoding=encoding,
                period=period,
                flow=flow,
                source_id="test_customs",
                source_url="https://customs.example/export",
                batch_id="customs-province-crude-oil-test",
            )

        self.assertEqual(len(facts), 2)
        self.assertEqual({fact["commodity"] for fact in facts}, {"crude_oil"})
        self.assertEqual(totals["quantity:metric_ton"], 12.0)
        self.assertEqual(totals["value:CNY"], 72000000.0)


if __name__ == "__main__":
    unittest.main()
