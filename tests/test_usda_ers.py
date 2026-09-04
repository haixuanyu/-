import os
import unittest
from datetime import datetime
from unittest.mock import patch

import httpx

from server.dashboard_data import DashboardDataService, _normalized_record


def _client_factory(body: bytes):
    def factory(**kwargs):
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=body))
        return httpx.Client(transport=transport, **kwargs)

    return factory


class UsdaErsTests(unittest.TestCase):
    def test_corn_quarter_is_converted_and_traced(self):
        body = (
            b"table_group,table_name,commodity_group,commodity,attribute,geography,year,frequency,timeperiod,unit,amount\n"
            b"Feed Grains,\"Table 4--Corn: Supply and disappearance, million bushels\",Feed Grains,Corn,Total supply,United States,2024,Quarterly,Marketing year Q1 Sep-Nov,Million bushels,100\n"
            b"Feed Grains,\"Table 4--Corn: Supply and disappearance, million bushels\",Feed Grains,Corn,Total use,United States,2024,Quarterly,Marketing year Q1 Sep-Nov,Million bushels,80\n"
            b"Feed Grains,\"Table 4--Corn: Supply and disappearance, million bushels\",Feed Grains,Corn,Ending stocks,United States,2024,Quarterly,Marketing year Q1 Sep-Nov,Million bushels,20\n"
            b"Feed Grains,\"Table 4--Corn: Supply and disappearance, million bushels\",Feed Grains,Corn,Total domestic use,United States,2024,Quarterly,Marketing year Q1 Sep-Nov,Million bushels,70\n"
        )
        service = DashboardDataService(http_client_factory=_client_factory(body))
        with patch.dict(os.environ, {"USDA_ERS_FEED_GRAINS_URL": "https://example.test/feed.csv"}, clear=False):
            records, warning = service._fetch_usda_ers(
                "corn",
                {"supply", "demand", "inventory", "usage"},
                datetime(2024, 1, 1),
                datetime(2024, 12, 31),
            )
        self.assertIsNone(warning)
        self.assertEqual(len(records), 4)
        self.assertEqual({row["metric_type"] for row in records}, {"supply", "demand", "inventory", "usage"})
        self.assertEqual(records[0]["period"], datetime(2024, 9, 1))
        self.assertAlmostEqual(records[0]["value"], 100 * 25.401172, places=5)
        self.assertEqual(records[0]["unit"], "1000 MT")
        self.assertEqual(records[0]["raw_metadata"]["geoScope"], "US")
        self.assertEqual(records[0]["raw_metadata"]["marketingYearLabel"], "MY 2024/25")
        self.assertEqual(records[0]["raw_metadata"]["marketingYearStart"], "2024-09-01")
        self.assertEqual(records[0]["raw_metadata"]["marketingYearEnd"], "2025-08-31")
        self.assertEqual(len(records[0]["raw_metadata"]["fileHash"]), 64)

    def test_soybean_quarter_derives_domestic_use_without_filling_na(self):
        body = (
            b"Timeperiod_Desc,Marketing_Year,MY_Definition,Commodity_Group,Commodity_Desc,Commodity_Desc2,Attribute_Desc,Attribute_Desc2,Geography_Desc,Geography_Desc2,Amount,Unit_Desc,Table_number,Table_name\n"
            b"MY Total,2024/25,September-August,Oil Crops,Soybeans,,Total supply,,United States,,10000,Thousand bushels,3,Table 3\n"
            b"MY Total,2024/25,September-August,Oil Crops,Soybeans,,Total disappearance,,United States,,8000,Thousand bushels,3,Table 3\n"
            b"MY Total,2024/25,September-August,Oil Crops,Soybeans,,Ending stocks,,United States,,2000,Thousand bushels,3,Table 3\n"
            b"MY Total,2024/25,September-August,Oil Crops,Soybeans,,Exports,,United States,,1000,Thousand bushels,3,Table 3\n"
            b"Sep.-Nov.,2024/25,September-August,Oil Crops,Soybeans,,Total supply,,United States,,5000,Thousand bushels,6,Table 6\n"
            b"Sep.-Nov.,2024/25,September-August,Oil Crops,Soybeans,,Total disappearance,,United States,,4000,Thousand bushels,6,Table 6\n"
            b"Sep.-Nov.,2024/25,September-August,Oil Crops,Soybeans,,Ending stocks,,United States,,1000,Thousand bushels,6,Table 6\n"
            b"Sep.-Nov.,2024/25,September-August,Oil Crops,Soybeans,,Exports,,United States,,500,Thousand bushels,6,Table 6\n"
        )
        service = DashboardDataService(http_client_factory=_client_factory(body))
        with patch.dict(os.environ, {"USDA_ERS_OIL_CROPS_URL": "https://example.test/oil.csv"}, clear=False):
            records, warning = service._fetch_usda_ers(
                "soybean",
                {"supply", "demand", "inventory", "usage"},
                datetime(2024, 1, 1),
                datetime(2025, 12, 31),
            )
        self.assertIsNone(warning)
        usage = [row for row in records if row["metric_type"] == "usage"]
        self.assertEqual(len(usage), 2)
        quarterly_usage = next(row for row in usage if row["period"] == datetime(2024, 9, 1))
        self.assertAlmostEqual(quarterly_usage["value"], 3500 * 27.215542 / 1000, places=5)
        self.assertEqual(quarterly_usage["raw_metadata"]["formula"], "total_disappearance - exports")
        self.assertTrue(quarterly_usage["raw_metadata"]["derived"])

    def test_quarter_chart_prefers_ers_over_annual_psd(self):
        records = []
        for metric, value in (("supply", 100), ("demand", 80), ("inventory", 20)):
            records.append(_normalized_record(
                source="usda_psd",
                commodity="corn",
                metric=metric,
                period=datetime(2025, 1, 1),
                value=value,
                unit="1000 MT",
                region="WORLD",
                raw_metadata={"frequency": "annual", "geoScope": "WORLD"},
            ))
            for month in (3, 6, 9, 12):
                records.append(_normalized_record(
                    source="usda_ers",
                    commodity="corn",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=value + month,
                    unit="1000 MT",
                    region="US",
                    raw_metadata={"frequency": "quarterly", "geoScope": "US", "fileHash": "a" * 64},
                ))
        service = DashboardDataService(
            now_fn=lambda: datetime(2026, 8, 19),
            query_records=lambda **_kwargs: list(records),
            write_records=lambda _records: None,
        )
        chart = service.build(commodity="corn", year=2025, period="quarter", chart_ids=["C06"], scope="US")["charts"]["C06"]
        self.assertEqual(chart["meta"]["source"], "usda_ers")
        self.assertEqual(chart["meta"]["selectedScope"], "US")
        self.assertEqual(chart["meta"]["frequency"], "quarterly")
        self.assertEqual(chart["dates"], ["2025.Q1", "2025.Q2", "2025.Q3", "2025.Q4"])

    def test_ers_chart_preserves_marketing_year_label_and_quarter_node(self):
        records = [
            _normalized_record(
                source="usda_ers",
                commodity="corn",
                metric=metric,
                period=datetime(2024, 9, 1),
                value=value,
                unit="1000 MT",
                region="US",
                raw_metadata={
                    "frequency": "quarterly",
                    "geoScope": "US",
                    "marketingYear": "2024/25",
                    "providerPeriod": "Marketing year Q1 Sep-Nov",
                },
            )
            for metric, value in (("supply", 100), ("demand", 80), ("inventory", 20))
        ]
        service = DashboardDataService(
            now_fn=lambda: datetime(2026, 8, 19),
            query_records=lambda **_kwargs: list(records),
            write_records=lambda _records: None,
        )
        chart = service.build(
            commodity="corn",
            year=2024,
            period="quarter",
            chart_ids=["C06"],
            scope="US",
        )["charts"]["C06"]
        self.assertEqual(chart["dates"], ["MY 2024/25 Q1"])
        self.assertEqual(chart["meta"]["timeBasis"], "marketing_year")
        self.assertEqual(chart["meta"]["marketingYears"], ["MY 2024/25"])
        self.assertTrue(chart["meta"]["noCalendarInterpolation"])


if __name__ == "__main__":
    unittest.main()
