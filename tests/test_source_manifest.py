import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from server.source_manifest import (
    ManifestItem,
    SourceManifestError,
    load_source_manifest,
    parse_customs_rows,
    parse_usgs_mcs_rows,
)


class OfficialSourceManifestTests(unittest.TestCase):
    def _customs_item(self):
        return ManifestItem(
            source="customs_cn",
            source_url="https://english.customs.gov.cn/Statistics/Statistics",
            release_date="2026-08-20",
            geo_scope="China",
        )

    def test_customs_maps_hs_flow_units_partners_and_rejects_cumulative(self):
        rows = [
            {"HS编码": "100590", "月份": "2020-01", "进出口": "进口", "国家/地区": "美国", "数量": "2", "单位": "万吨"},
            {"HS编码": "100590", "月份": "2020-01", "进出口": "出口", "国家/地区": "越南", "数量": "3", "单位": "吨"},
            {"HS编码": "100590", "月份": "2026-07", "flow": "M", "partnerCode": "0", "quantity": "4000", "unit": "kg"},
            {"HS编码": "100590", "月份": "2025-01", "进出口": "进口", "国家/地区": "美国", "数量": "99", "单位": "吨", "统计类型": "累计"},
        ]
        records, report = parse_customs_rows(rows, item=self._customs_item(), file_hash="a" * 64)
        self.assertEqual(report["coverageWindowComplete"], True)
        self.assertEqual({row["metric_type"] for row in records}, {"imports", "exports", "trade_flow"})
        self.assertTrue(all(row["unit"] == "metric_ton" for row in records))
        self.assertTrue(all(row["raw_metadata"]["cumulative"] is False for row in records))
        self.assertTrue(any(row["raw_metadata"].get("partner") == "美国" for row in records if row["metric_type"] == "trade_flow"))
        imports = [row for row in records if row["metric_type"] == "imports" and row["period"].year == 2020]
        self.assertEqual(imports[0]["value"], 20000.0)
        self.assertEqual(report["rejectedCumulativeRows"], 1)

    def test_customs_all_cumulative_rows_fail_preflight(self):
        rows = [{"HS编码": "2601", "月份": "2026-07", "进出口": "进口", "数量": "10", "单位": "吨", "累计": "是"}]
        with self.assertRaises(SourceManifestError):
            parse_customs_rows(rows, item=self._customs_item(), file_hash="b" * 64)

    def test_customs_retains_logistics_fields_as_evidence_without_mapping(self):
        rows = [
            {
                "HS编码": "100590", "月份": "2020-01", "进出口": "进口",
                "国家/地区": "美国", "数量": "2", "单位": "吨",
                "报关单号": "D-100", "境内收货人": "某粮贸公司",
                "国内目的地": "上海市", "海关关区": "上海海关",
                "运输方式": "海运", "进出境口岸": "CNSHA", "仓库编码": "WH-SH",
            },
            {
                "HS编码": "100590", "月份": "2026-07", "进出口": "进口",
                "国家/地区": "美国", "数量": "2", "单位": "吨",
            },
        ]
        records, _ = parse_customs_rows(rows, item=self._customs_item(), file_hash="f" * 64)
        trade_rows = [row for row in records if row["metric_type"] == "trade_flow" and row["period"].year == 2020]
        self.assertEqual(len(trade_rows), 1)
        evidence = trade_rows[0]["raw_metadata"]["logisticsEvidence"]
        self.assertEqual(evidence[0]["declarationNo"], "D-100")
        self.assertEqual(evidence[0]["portCode"], "CNSHA")
        self.assertEqual(evidence[0]["warehouseId"], "WH-SH")
        # The declaration row has a stable document identity, so its
        # normalized amount can safely be carried to the staging bridge.
        self.assertEqual(evidence[0]["declaredQuantity"], "2.0")
        self.assertEqual(evidence[0]["declaredUnit"], "metric_ton")

    def test_customs_aggregate_evidence_does_not_receive_top_level_amount(self):
        rows = [{
            "HS编码": "100590", "月份": "2020-01", "进出口": "进口",
            "国家/地区": "美国", "数量": "20", "单位": "吨",
            "进出境口岸": "CNSHA",
        }, {
            "HS编码": "100590", "月份": "2026-07", "进出口": "进口",
            "国家/地区": "美国", "数量": "1", "单位": "吨",
        }]
        records, _ = parse_customs_rows(rows, item=self._customs_item(), file_hash="g" * 64)
        trade_rows = [row for row in records if row["metric_type"] == "trade_flow" and row["period"].year == 2020]
        evidence = trade_rows[0]["raw_metadata"]["logisticsEvidence"]
        self.assertEqual(evidence[0]["portCode"], "CNSHA")
        self.assertNotIn("declaredQuantity", evidence[0])
        aggregate = next(
            row for row in records
            if row["metric_type"] == "imports"
            and row["period"].year == 2020
            and row["raw_metadata"]["partnerCode"] == "0"
        )
        detail = next(row for row in trade_rows if row["raw_metadata"]["partnerCode"] != "0")
        self.assertTrue(aggregate["raw_metadata"]["derived"])
        self.assertEqual(aggregate["raw_metadata"]["formula"], "sum_partner_rows")
        self.assertFalse(detail["raw_metadata"]["derived"])

    def test_usgs_derives_supply_demand_and_keeps_us_scope(self):
        item = ManifestItem(
            source="usgs_mcs",
            source_url="https://data.usgs.gov/datacatalog/data/USGS%3A6797fc06d34ea8c18376e173",
            release_date="2025-02-01",
            geo_scope="US",
        )
        rows = [{
            "Year": 2024,
            "Unit": "1000 metric tons",
            "Production": 100,
            "Imports": 20,
            "Exports": 10,
            "Apparent Consumption": 80,
            "Ending Stocks": 5,
            "Reported Unit Value": 95,
        }]
        records, report = parse_usgs_mcs_rows(rows, item=item, file_hash="c" * 64)
        by_metric = {row["metric_type"]: row for row in records}
        self.assertEqual(set(by_metric), {"supply", "demand", "inventory", "usage", "imports", "exports", "price"})
        self.assertEqual(by_metric["supply"]["value"], 120000.0)
        self.assertEqual(by_metric["demand"]["value"], 90000.0)
        self.assertEqual(by_metric["inventory"]["value"], 5000.0)
        self.assertEqual(by_metric["price"]["value"], 95.0)
        self.assertEqual(by_metric["supply"]["raw_metadata"]["formula"], "production + imports")
        self.assertEqual(by_metric["demand"]["raw_metadata"]["formula"], "apparent_consumption + exports")
        self.assertEqual(by_metric["supply"]["raw_metadata"]["geoScope"], "US")
        self.assertTrue(by_metric["supply"]["raw_metadata"]["derived"])
        self.assertEqual(report["geoScope"], "US")

    def test_usgs_missing_operand_does_not_become_zero(self):
        item = ManifestItem(
            source="usgs_mcs",
            source_url="https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information",
            release_date="2025-02-01",
            geo_scope="US",
        )
        rows = [{"Year": 2024, "Production": 100, "Stocks": 5}]
        records, _ = parse_usgs_mcs_rows(
            rows,
            item=item,
            file_hash="d" * 64,
            requested_metrics={"supply", "inventory"},
        )
        self.assertEqual({row["metric_type"] for row in records}, {"inventory"})

    def test_usgs_2026_consolidated_rows_filter_iron_ore_chapter(self):
        item = ManifestItem(
            source="usgs_mcs",
            source_url="https://www.sciencebase.gov/catalog/item/696a75d5d4be0228872d3bf8",
            release_date="2026-02-06",
            geo_scope="US",
        )
        rows = [
            {"MCS chapter": "IRON ORE", "Commodity": "Iron Ore", "Country": "United States", "Statistics": "Production", "Unit": "thousand metric tons", "Year": "2025", "Value": "100"},
            {"MCS chapter": "IRON ORE", "Commodity": "Iron Ore", "Country": "United States", "Statistics": "Imports", "Unit": "thousand metric tons", "Year": "2025", "Value": "20"},
            {"MCS chapter": "IRON ORE", "Commodity": "Iron Ore", "Country": "United States", "Statistics": "Exports", "Unit": "thousand metric tons", "Year": "2025", "Value": "10"},
            {"MCS chapter": "IRON ORE", "Commodity": "Iron Ore", "Country": "United States", "Statistics": "Consumption (apparent)", "Unit": "thousand metric tons", "Year": "2025", "Value": "80"},
            {"MCS chapter": "IRON ORE", "Commodity": "Iron Ore", "Country": "United States", "Statistics": "Stocks", "Unit": "thousand metric tons", "Year": "2025", "Value": "5"},
            {"MCS chapter": "IRON ORE", "Commodity": "Iron Ore", "Country": "United States", "Statistics": "Unit value", "Unit": "dollars per ton", "Year": "2025", "Value": "95"},
            {"MCS chapter": "COPPER", "Commodity": "Copper", "Country": "United States", "Statistics": "Production", "Unit": "thousand metric tons", "Year": "2025", "Value": "999"},
        ]
        records, report = parse_usgs_mcs_rows(rows, item=item, file_hash="e" * 64)
        self.assertEqual({row["metric_type"] for row in records}, {"supply", "demand", "inventory", "usage", "imports", "exports", "price"})
        self.assertEqual({row["period"].year for row in records}, {2025})
        self.assertEqual(report["fileHash"], "e" * 64)

    def test_manifest_resolves_relative_file_and_checks_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "customs.csv"
            source.write_text(
                "HS编码,月份,进出口,国家/地区,数量,单位\n"
                "2601,2020-01,进口,澳大利亚,10,吨\n"
                "2601,2026-07,进口,澳大利亚,12,吨\n",
                encoding="utf-8",
            )
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"sources": [{
                "source": "customs_cn",
                "path": "customs.csv",
                "sourceUrl": "https://english.customs.gov.cn/Statistics/Statistics",
                "releaseDate": "2026-08-20",
                "geoScope": "China",
                "sha256": digest,
            }]}, ensure_ascii=False), encoding="utf-8")
            result = load_source_manifest(manifest, start=datetime(2020, 1, 1), end=datetime(2026, 8, 20))
            self.assertEqual(len(result.records), 4)
            self.assertEqual(result.items[0]["fileHash"], digest)


if __name__ == "__main__":
    unittest.main()
