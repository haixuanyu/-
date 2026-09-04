import asyncio
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from server.map_data import (
    COUNTRY_CENTERS,
    MapDataService,
    MapLayerUnavailable,
    _country,
    _merge_route_measure_items,
    parse_bbox,
)
from server.material_store import MaterialRecord, TradeWarehouseAllocation, WarehouseLocation


class _Result:
    def __init__(self, rows):
        self.rows = list(rows)

    def all(self):
        return self.rows


class _Session:
    def __init__(self, rows=None, sequences=None, sql_rows=None):
        self.rows = list(rows or [])
        self.sequences = [list(rows) for rows in (sequences or [])]
        self.sql_rows = sql_rows or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def exec(self, _statement):
        rows = self.sequences.pop(0) if self.sequences else self.rows
        return _Result(rows)

    def connection(self):
        return _Connection(self.sql_rows)


class _Connection:
    def __init__(self, sql_rows):
        self.sql_rows = sql_rows

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, _params):
        query_text = str(query)
        if "openmeteo_marine_obs" in query_text:
            rows = self.sql_rows.get("marine", [])
        elif "openmeteo_land_obs" in query_text:
            rows = self.sql_rows.get("land", [])
        else:
            rows = self.sql_rows.get("risk", [])
        return _MappingResult(rows)


class _MappingResult:
    def __init__(self, rows):
        self.rows = list(rows)

    def mappings(self):
        return self

    def all(self):
        return self.rows


def _record(record_id, metric, value, *, region="840", period=None, unit="kt", metadata=None, geo_ref=None, source="test-source"):
    return MaterialRecord(
        record_id=record_id,
        sub_category="corn",
        metric_type=metric,
        value=value,
        unit=unit,
        region=region,
        period=period or datetime(2024, 6, 1),
        source=source,
        raw_metadata=metadata or {},
        geo_ref=geo_ref or {"country_code": region},
    )


def _gas_record(record_id, metric, value, *, region="US", period=None, unit="MMCF", metadata=None, source="eia"):
    return MaterialRecord(
        record_id=record_id,
        sub_category="natural_gas",
        metric_type=metric,
        value=value,
        unit=unit,
        region=region,
        period=period or datetime(2024, 6, 1),
        source=source,
        raw_metadata=metadata or {"flow": metric},
        geo_ref={"country_code": region},
    )


class MapDataServiceTests(unittest.TestCase):
    def test_coordinate_parser_and_bbox_reject_unreliable_values(self):
        self.assertEqual(parse_bbox("-10,20,30,40"), (-10.0, 20.0, 30.0, 40.0))
        self.assertIsNone(parse_bbox("30,20,-10,40"))
        self.assertEqual(_country("US")["code"], "840")
        self.assertEqual(_country("CHN")["code"], "156")
        self.assertEqual(_country("DE")["code"], "276")
        self.assertEqual(_country("China")["name"], "中国")
        self.assertIsNone(_country("999"))

    def test_trade_aggregates_same_endpoints_and_caps_at_48(self):
        period = datetime(2024, 6, 1)
        rows = [
            _record("trade-a-1", "trade_flow", 4, period=period, metadata={"originCode": "840", "destinationCode": "156"}),
            _record("trade-a-2", "trade_flow", 6, period=datetime(2024, 12, 1), metadata={"originCode": "840", "destinationCode": "156"}),
            _record("trade-a-wrong-unit", "trade_flow", 100, period=period, unit="USD", metadata={"originCode": "840", "destinationCode": "156"}),
        ]
        # Add more valid routes so the documented top-48 cap is exercised.
        countries = [code for code in COUNTRY_CENTERS if code not in {"840", "156"}][:50]
        for index in range(50):
            rows.append(_record(f"trade-{index}", "trade_flow", index + 1, period=period, metadata={"originCode": countries[index], "destinationCode": "156"}))
        allocations = [
            TradeWarehouseAllocation(source_record_id="trade-a-1", warehouse_id="WH-CN-SH-001", allocated_quantity=4, unit="kt"),
            TradeWarehouseAllocation(source_record_id="trade-a-2", warehouse_id="WH-CN-SH-001", allocated_quantity=6, unit="kt"),
            TradeWarehouseAllocation(source_record_id="trade-a-wrong-unit", warehouse_id="WH-CN-SH-001", allocated_quantity=100, unit="USD"),
        ]
        allocations.extend(
            TradeWarehouseAllocation(source_record_id=f"trade-{index}", warehouse_id="WH-CN-SH-001", allocated_quantity=index + 1, unit="kt")
            for index in range(50)
        )
        warehouse = WarehouseLocation(
            warehouse_id="WH-CN-SH-001", name="上海综合仓", longitude=121.47, latitude=31.23,
            country_code="156", province_code="310000", province="上海市", city="上海市", category="省级库",
        )
        service = MapDataService(lambda: _Session(rows=rows))
        warnings = []
        items, _updated = service._trade(_Session(sequences=[rows, allocations, [warehouse]]), "corn", 2024, None, None, warnings)
        self.assertLessEqual(len(items), 48)
        combined = next(item for item in items if item["origin"]["code"] == "840" and item["destination"].get("warehouseId") == "WH-CN-SH-001")
        self.assertEqual(combined["quantity"], 10.0)
        self.assertEqual(set(combined["sourceRecordIds"]), {"trade-a-1", "trade-a-2"})
        self.assertTrue(any("单位不一致" in warning for warning in warnings))
        self.assertEqual((combined["origin"]["lon"], combined["destination"]["lon"]), (-99.0, 121.47))
        self.assertEqual(combined["destination"]["warehouseId"], "WH-CN-SH-001")
        self.assertEqual(combined["destination"]["nodeType"], "warehouse")
        self.assertFalse(any(item["origin"]["lon"] == 0 and item["origin"]["lat"] == 0 for item in items))

    def test_trade_split_follows_multiple_real_warehouses_and_reports_remainder(self):
        record = _record(
            "trade-split", "trade_flow", 100, region="840",
            metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
        )
        allocations = [
            TradeWarehouseAllocation(source_record_id="trade-split", warehouse_id="WH-SH", allocated_quantity=60, unit="kt"),
            TradeWarehouseAllocation(source_record_id="trade-split", warehouse_id="WH-GD", allocated_quantity=25, unit="kt"),
        ]
        warehouses = [
            WarehouseLocation(warehouse_id="WH-SH", name="上海仓", longitude=121.47, latitude=31.23, country_code="156", province="上海市", category="省级库"),
            WarehouseLocation(warehouse_id="WH-GD", name="广州仓", longitude=113.26, latitude=23.13, country_code="156", province="广东省", category="省级库"),
        ]
        service = MapDataService(lambda: _Session())
        items, _updated = service._trade(_Session(sequences=[[record], allocations, warehouses]), "corn", 2024, None, None, [])
        self.assertEqual({item["destination"]["warehouseId"] for item in items}, {"WH-SH", "WH-GD"})
        self.assertEqual(sum(item["quantity"] for item in items), 85.0)
        self.assertTrue(all(item["destination"]["nodeType"] == "warehouse" for item in items))
        self.assertEqual(service._trade_mapping_stats["mappedRecordCount"], 1)
        self.assertEqual(service._trade_mapping_stats["unmappedRecordCount"], 1)
        self.assertEqual(service._trade_mapping_stats["unmappedQuantity"], 15.0)

    def test_export_trade_starts_at_associated_warehouse(self):
        record = _record(
            "trade-export", "trade_flow", 50, region="156",
            metadata={"originCode": "156", "destinationCode": "840", "flow": "exports"},
        )
        allocation = TradeWarehouseAllocation(source_record_id="trade-export", warehouse_id="WH-CN-BJ", allocated_quantity=50, unit="kt")
        warehouse = WarehouseLocation(warehouse_id="WH-CN-BJ", name="北京应急仓", longitude=116.4, latitude=39.9, country_code="156", category="中央库")
        service = MapDataService(lambda: _Session())
        items, _updated = service._trade(_Session(sequences=[[record], [allocation], [warehouse]]), "corn", 2024, None, None, [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["origin"]["warehouseId"], "WH-CN-BJ")
        self.assertEqual(items[0]["origin"]["nodeType"], "warehouse")
        self.assertEqual(items[0]["destination"]["code"], "840")

    def test_customs_partner_metadata_resolves_country_endpoints(self):
        record = _record(
            "trade-customs", "trade_flow", 20, region="China",
            metadata={
                "partnerCode": "840",
                "origin": "840",
                "destination": "156",
                "flow": "imports",
            },
        )
        allocation = TradeWarehouseAllocation(
            source_record_id="trade-customs", warehouse_id="WH-SH",
            allocated_quantity=20, unit="kt",
        )
        warehouse = WarehouseLocation(
            warehouse_id="WH-SH", name="上海仓", longitude=121.47,
            latitude=31.23, country_code="156", category="省级库",
        )
        service = MapDataService(lambda: _Session())
        items, _updated = service._trade(
            _Session(sequences=[[record], [allocation], [warehouse]]),
            "corn", 2024, None, None, [],
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["origin"]["code"], "840")
        self.assertEqual(items[0]["destination"]["warehouseId"], "WH-SH")

    def test_partner_only_export_metadata_starts_from_china_warehouse(self):
        record = _record(
            "trade-customs-export", "trade_flow", 20, region="China",
            metadata={"partnerCode": "840", "flow": "exports"},
        )
        allocation = TradeWarehouseAllocation(
            source_record_id="trade-customs-export", warehouse_id="WH-SH",
            allocated_quantity=20, unit="kt",
        )
        warehouse = WarehouseLocation(
            warehouse_id="WH-SH", name="上海仓", longitude=121.47,
            latitude=31.23, country_code="156", category="省级库",
        )
        service = MapDataService(lambda: _Session())
        items, _updated = service._trade(
            _Session(sequences=[[record], [allocation], [warehouse]]),
            "corn", 2024, None, None, [],
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["origin"]["warehouseId"], "WH-SH")
        self.assertEqual(items[0]["destination"]["code"], "840")

    def test_unmapped_trade_does_not_fall_back_to_china_center(self):
        record = _record(
            "trade-unmapped", "trade_flow", 12, region="840",
            metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
        )
        service = MapDataService(lambda: _Session())
        warnings = []
        items, _updated = service._trade(_Session(sequences=[[record], []]), "corn", 2024, None, None, warnings)
        self.assertEqual(items, [])
        self.assertEqual(service._trade_mapping_stats["unmappedRecordCount"], 1)
        self.assertEqual(service._trade_mapping_stats["unmappedQuantity"], 12.0)
        self.assertTrue(any("未关联有效仓库" in warning for warning in warnings))

    def test_country_level_trade_fallback_is_disabled_even_for_legacy_flag(self):
        record = _record(
            "trade-country-fallback", "trade_flow", 12, region="840",
            metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
        )
        service = MapDataService(lambda: _Session(sequences=[[record], []]))
        payload = service.get_layer(
            "trade-route",
            commodity="corn",
            year=2024,
            include_unmapped=True,
        )
        self.assertEqual(payload["status"], "empty")
        self.assertEqual(payload["items"], [])
        self.assertFalse(payload["mappingStats"]["unmappedFallback"])
        self.assertEqual(payload["mappingStats"]["unmappedFallbackRouteCount"], 0)
        self.assertIsNone(payload["mappingStats"]["effectiveYear"])
        self.assertFalse(payload["filters"]["includeUnmapped"])
        self.assertTrue(any("includeUnmapped 已停用" in warning for warning in payload["warnings"]))

    def test_natural_gas_trade_projection_uses_pipeline_reference_without_database_rows(self):
        imports = [
            _gas_record("gas-import-old", "imports", 1000, period=datetime(2024, 1, 1)),
            _gas_record("gas-import-latest", "imports", 1200, period=datetime(2024, 12, 1)),
            # EIA wins over a lower-priority source for the same country/flow.
            _gas_record("gas-import-jodi", "imports", 9999, period=datetime(2024, 12, 1), source="jodi"),
            _gas_record("gas-import-cn", "imports", 400, region="CN", unit="M3", source="jodi"),
        ]
        exports = [
            _gas_record("gas-export-us", "exports", 500, period=datetime(2024, 12, 1)),
            _gas_record("gas-export-cn", "exports", 300, region="CN", unit="M3", source="jodi"),
        ]
        service = MapDataService(lambda: _Session())
        warnings = []
        items, updated = service._trade(
            _Session(sequences=[imports, exports]),
            "natural_gas",
            2024,
            None,
            None,
            warnings,
            province="上海市",
        )

        self.assertEqual(len(items), 12)
        self.assertEqual(updated, "2024-12-02T00:00:00Z")
        self.assertTrue(all(item["routeSource"] == "official_pipeline_reference" for item in items))
        self.assertTrue(all(item["mappingStatus"] == "pipeline-reference" for item in items))
        self.assertTrue(all(item["entityType"] == "pipeline" for item in items))
        self.assertFalse(any("WORLD" in str(item).upper() for item in items))
        self.assertTrue(any("暂不支持省级筛选" in warning for warning in warnings))

    def test_pending_allocation_is_not_rendered_before_review(self):
        record = _record(
            "trade-pending", "trade_flow", 20, region="840",
            metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
        )
        allocation = TradeWarehouseAllocation(
            source_record_id="trade-pending", warehouse_id="WH-SH", allocated_quantity=20,
            unit="metric_ton", review_status="pending",
        )
        warehouse = WarehouseLocation(
            warehouse_id="WH-SH", name="上海仓", longitude=121.47, latitude=31.23,
            country_code="156", category="省级库",
        )
        service = MapDataService(lambda: _Session())
        items, _updated = service._trade(
            _Session(sequences=[[record], [allocation], [warehouse]]), "corn", 2024, None, None, [],
        )
        self.assertEqual(items, [])

    def test_trade_measure_switch_keeps_quantity_and_value_separate(self):
        quantity_record = _record(
            "trade-quantity", "trade_flow", 100, unit="metric_ton",
            metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
        )
        value_record = _record(
            "trade-value", "trade_flow", 2500, unit="USD",
            metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
        )
        allocations = [
            TradeWarehouseAllocation(source_record_id="trade-quantity", warehouse_id="WH-SH", allocated_quantity=100, unit="metric_ton"),
            TradeWarehouseAllocation(source_record_id="trade-value", warehouse_id="WH-SH", allocated_quantity=2500, unit="USD"),
        ]
        warehouse = WarehouseLocation(
            warehouse_id="WH-SH", name="上海仓", longitude=121.47, latitude=31.23,
            country_code="156", category="省级库",
        )
        service = MapDataService(lambda: _Session())
        quantity_items, _updated = service._trade(
            _Session(sequences=[[quantity_record, value_record], allocations, [warehouse]]),
            "corn", 2024, None, None, [], measure="quantity",
        )
        value_items, _updated = service._trade(
            _Session(sequences=[[quantity_record, value_record], allocations, [warehouse]]),
            "corn", 2024, None, None, [], measure="value",
        )
        self.assertEqual(len(quantity_items), 1)
        self.assertEqual(quantity_items[0]["measureType"], "quantity")
        self.assertEqual(quantity_items[0]["quantity"], 100.0)
        self.assertNotIn("tradeValue", quantity_items[0])
        self.assertEqual(len(value_items), 1)
        self.assertEqual(value_items[0]["measureType"], "value")
        self.assertEqual(value_items[0]["tradeValue"], 2500.0)
        self.assertNotIn("quantity", value_items[0])

    def test_route_hover_metrics_pair_value_and_quantity_by_endpoints(self):
        primary = [{
            "from": {"code": "840", "name": "美国"},
            "to": {"warehouseId": "WH-SH", "name": "上海仓"},
            "warehouseId": "WH-SH",
            "routeSource": "warehouse",
            "mappingStatus": "warehouse-mapped",
            "measureType": "value",
            "amount": 2500,
            "tradeValue": 2500,
            "unit": "USD",
        }]
        secondary = [{
            "from": {"code": "840", "name": "美国"},
            "to": {"warehouseId": "WH-SH", "name": "上海仓"},
            "warehouseId": "WH-SH",
            "routeSource": "warehouse",
            "mappingStatus": "warehouse-mapped",
            "measureType": "quantity",
            "amount": 100,
            "quantity": 100,
            "unit": "metric_ton",
        }]

        merged = _merge_route_measure_items(primary, secondary, "value")

        self.assertEqual(merged[0]["tradeValue"], 2500)
        self.assertEqual(merged[0]["tradeValueUnit"], "USD")
        self.assertEqual(merged[0]["quantity"], 100)
        self.assertEqual(merged[0]["quantityUnit"], "metric_ton")
        self.assertEqual(merged[0]["routeMetrics"]["tradeValue"], 2500.0)
        self.assertEqual(merged[0]["routeMetrics"]["quantity"], 100.0)

    def test_trade_mixed_units_are_returned_as_separate_routes_and_stats(self):
        records = [
            _record(
                "trade-kg", "trade_flow", 1000, unit="kg",
                metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
            ),
            _record(
                "trade-ton", "trade_flow", 2, unit="metric_ton",
                metadata={"originCode": "840", "destinationCode": "156", "flow": "imports"},
            ),
        ]
        allocations = [
            TradeWarehouseAllocation(source_record_id="trade-kg", warehouse_id="WH-SH", allocated_quantity=500, unit="kg"),
            TradeWarehouseAllocation(source_record_id="trade-ton", warehouse_id="WH-SH", allocated_quantity=1, unit="metric_ton"),
        ]
        warehouse = WarehouseLocation(
            warehouse_id="WH-SH", name="上海仓", longitude=121.47, latitude=31.23,
            country_code="156", category="省级库",
        )
        service = MapDataService(lambda: _Session())
        items, _updated = service._trade(
            _Session(sequences=[records, allocations, [warehouse]]),
            "corn", 2024, None, None, [], measure="quantity",
        )
        self.assertEqual(len(items), 2)
        self.assertEqual({item["unit"] for item in items}, {"kg", "metric_ton"})
        self.assertEqual(service._trade_mapping_stats["unit"], "mixed")
        self.assertIsNone(service._trade_mapping_stats["mappedAmount"])
        self.assertEqual(service._trade_mapping_stats["mappedAmountByUnit"], {"kg": 500.0, "metric_ton": 1.0})

    def test_supply_demand_requires_exact_period_and_unit(self):
        period = datetime(2024, 6, 1)
        supply = [_record("supply-1", "supply", 40, period=period)]
        demand = [
            _record("demand-1", "demand", 55, period=period),
            _record("demand-wrong-unit", "demand", 999, period=period, unit="bushel"),
        ]
        session = _Session(sequences=[supply, demand])
        service = MapDataService(lambda: session)
        warnings = []
        items, _updated = service._supply_demand(session, "corn", 2024, None, None, warnings)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["value"], 15.0)
        self.assertEqual(set(items[0]["sourceRecordIds"]), {"supply-1", "demand-1"})

    def test_price_uses_latest_record_and_previous_change(self):
        current = [_record("price-current", "price", 120, period=datetime(2024, 12, 1), unit="USD/t")]
        previous = [_record("price-previous", "price", 100, period=datetime(2024, 11, 1), unit="USD/t")]
        session = _Session(sequences=[current, previous])
        service = MapDataService(lambda: session)
        items, _updated = service._latest_metric(session, "price", "corn", 2024, None, None, [])
        self.assertEqual(items[0]["recordId"], "price-current")
        self.assertEqual(items[0]["changePct"], 20.0)
        self.assertEqual(items[0]["unit"], "USD/t")

    def test_weather_uses_openmeteo_land_and_marine_composite_keys(self):
        land = [{"location_code": "beij", "location_name": "北京", "latitude": 39.9, "longitude": 116.4, "period": "2024-12-31", "timezone": "Asia/Shanghai", "t_mean": 2.0, "t_max": 4.0, "t_min": -1.0, "precip": 0.0}]
        marine = [{"location_code": "malacca", "location_name": "马六甲", "latitude": 5.5, "longitude": 96.0, "period": "2024-12-31", "timezone": "Asia/Jakarta", "wave_height": 1.2, "wave_period": 7.0, "swell_wave_height": 0.8, "sst": 30.5}]
        session = _Session(rows=[], sql_rows={"land": land, "marine": marine})
        service = MapDataService(lambda: session)
        items, _updated = service._weather(session, "iron_ore", 2024, None, None, [])
        self.assertEqual(len(items), 2)
        self.assertTrue(any(item["recordId"] == "malacca|2024-12-31" for item in items))
        self.assertTrue(all((item["lon"], item["lat"]) != (0, 0) for item in items))

    def test_weather_metric_switch_keeps_temperature_and_precipitation_units_separate(self):
        land = [{"location_code": "beij", "location_name": "北京", "latitude": 39.9, "longitude": 116.4, "period": "2024-12-31", "timezone": "Asia/Shanghai", "t_mean": 2.0, "t_max": 4.0, "t_min": -1.0, "precip": 18.5}]
        session = _Session(rows=[], sql_rows={"land": land, "marine": []})
        service = MapDataService(lambda: session)
        temperature, _updated = service._weather(session, "iron_ore", 2024, None, None, [], weather_metric="temperature")
        precipitation, _updated = service._weather(session, "iron_ore", 2024, None, None, [], weather_metric="precipitation")
        self.assertEqual([(item["value"], item["unit"], item["weatherMetric"]) for item in temperature], [(2.0, "°C", "temperature")])
        self.assertEqual([(item["value"], item["unit"], item["weatherMetric"]) for item in precipitation], [(18.5, "mm", "precipitation")])

    def test_natural_gas_layer_returns_official_pipeline_reference_without_database_rows(self):
        rows = [
            _gas_record("gas-import", "imports", 1000, region="US", period=datetime(2024, 12, 1)),
            _gas_record("gas-export", "exports", 500, region="US", period=datetime(2024, 12, 1)),
        ]
        service = MapDataService(lambda: _Session(rows=rows))
        payload = service.get_layer("trade-route", commodity="natural_gas", year=2024)
        self.assertEqual(payload["provider"], "official-reference")
        self.assertEqual(payload["representation"], "pipeline_network")
        self.assertEqual(payload["detailLevel"], "schematic_pipeline")
        self.assertNotIn("countryAggregate", payload)
        self.assertTrue(payload["detailAvailable"])
        self.assertEqual(payload["pipelineStats"]["pipelineCount"], 12)
        self.assertEqual(payload["pipelineStats"]["crossBorderPipelineCount"], 4)
        self.assertEqual(payload["pipelineStats"]["foreignNodeCount"], 18)
        self.assertEqual(set(payload["pipelineStats"]["foreignCountries"]), {"俄罗斯", "哈萨克斯坦", "土库曼斯坦", "乌兹别克斯坦", "缅甸"})
        self.assertEqual(payload["networkScope"], "china_and_asian_cross_border_context")
        self.assertEqual(payload["networkScopeLabel"], "中国及亚洲跨境天然气主干管网")
        self.assertTrue(all(item["entityType"] == "pipeline" for item in payload["items"]))
        self.assertTrue(all("countryAggregate" not in item for item in payload["items"]))
        self.assertTrue(all("WORLD" not in str(item).upper() for item in payload["items"]))
        self.assertTrue(all("amount" not in item and "quantity" not in item and "tradeValue" not in item for item in payload["items"]))
        self.assertEqual(len({item["id"] for item in payload["items"]}), 12)
        for item in payload["items"]:
            self.assertGreaterEqual(len(item["path"]), 2)
            self.assertEqual(item["path"][0]["id"], item["from"]["id"])
            self.assertEqual(item["path"][-1]["id"], item["to"]["id"])
            self.assertTrue(item["sourceUrl"])
            self.assertEqual(item["statusCode"], "operating")
            self.assertEqual(item["statusLabel"], "已投运")
            self.assertTrue(all(-180 <= node["lon"] <= 180 and -90 <= node["lat"] <= 90 for node in item["path"]))
        cross_border = [item for item in payload["items"] if item.get("crossBorder")]
        self.assertEqual({item["name"] for item in cross_border}, {"西气东输二线", "西气东输三线", "中俄东线", "中缅线"})
        self.assertTrue(all(item["foreignCountries"] for item in cross_border))
        self.assertTrue(all(any(node.get("foreign") for node in item["path"]) for item in cross_border))
        self.assertTrue(all(item["from"].get("foreign") for item in cross_border))

    def test_natural_gas_pipeline_reference_does_not_open_database(self):
        def fail_session():
            raise AssertionError("natural gas pipeline reference must not open a database session")

        service = MapDataService(fail_session)
        payload = service.get_layer("trade-route", commodity="natural_gas", year=2026, measure="value")
        self.assertEqual(payload["status"], "available")
        self.assertEqual(len(payload["items"]), 12)
        self.assertEqual(payload["filters"]["measure"], "value")

    def test_natural_gas_pipeline_reference_is_china_scoped(self):
        service = MapDataService(lambda: _Session())
        payload = service.get_layer("trade-route", commodity="natural_gas", year=2026, country="US")
        self.assertEqual(payload["status"], "empty")
        self.assertEqual(payload["items"], [])
        self.assertTrue(any("仅覆盖中国" in warning for warning in payload["warnings"]))

    def test_labels_fall_back_to_real_inventory_nodes_when_trade_is_empty(self):
        service = MapDataService(lambda: _Session())
        node = {
            "recordId": "inventory-1", "name": "美国", "lon": -99.0, "lat": 38.0,
            "metric": "库存 12 kt", "source": "USDA", "period": "2024-12-01T00:00:00Z",
            "sourceRecordIds": ["inventory-1"], "geoRef": {"country_code": "840"},
        }
        with patch.object(service, "_trade", return_value=([], None)), patch.object(service, "_latest_metric", return_value=([node], "2024-12-01T00:00:00Z")):
            items, updated = service._labels(_Session(), "corn", 2024, None, None, [])
        self.assertEqual(items[0]["recordId"], "inventory-1")
        self.assertEqual(updated, "2024-12-01T00:00:00Z")

    def test_layer_contract_distinguishes_empty_and_unavailable_sources(self):
        class EmptySession:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        service = MapDataService(lambda: EmptySession())
        with patch.object(service, "_trade", return_value=([], None)):
            payload = service.get_layer("trade-route", commodity="corn", year=2024)
        self.assertEqual(payload["provider"], "mysql")
        self.assertEqual(payload["status"], "empty")
        self.assertEqual(payload["coordinateSystem"], "EPSG:4326")
        self.assertIn("filters", payload)
        self.assertEqual(payload["sourceRecordIds"], [])
        with patch.object(service, "_trade", return_value=([{"sourceRecordIds": ["should-not-render"]}], "2024-01-01T00:00:00Z")):
            invalid_bbox = service.get_layer("trade-route", commodity="corn", year=2024, bbox="not-a-bbox")
        self.assertEqual(invalid_bbox["status"], "empty")
        self.assertTrue(invalid_bbox["warnings"])
        with self.assertRaises(MapLayerUnavailable):
            service.get_layer("news-event", commodity="corn", year=2024)

    def test_gdacs_filters_aliases_and_limits_to_100(self):
        rows = [{
            "id": index, "eventtype": "EQ", "eventid": index, "eventname": f"event-{index}", "name": None,
            "description": None, "alertlevel": "RED" if index < 2 else "GREEN", "alertscore": 100 - index,
            "country": "United States", "fromdate": datetime(2024, 1, 1), "todate": datetime(2024, 1, 2),
            "iso3": "USA", "source": "NEIC", "url_report": None, "severity": 1, "severity_text": "High",
            "longitude": -99.0, "latitude": 38.0, "updated_at": datetime(2024, 1, 2),
        } for index in range(120)]
        session = _Session(sql_rows={"risk": rows})
        service = MapDataService(lambda: session)
        items, _updated = service._risk(session, 2024, "US", None, "high", [])
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["recordId"], "0")
        self.assertEqual(items[0]["sourceRecordIds"], ["0"])

        limit_warnings = []
        limited, _updated = service._risk(session, 2024, "US", None, None, limit_warnings)
        self.assertEqual(len(limited), 100)
        self.assertTrue(any("前 100 条" in warning for warning in limit_warnings))

        common_risk = {
            "eventtype": "EQ", "eventid": "shared", "name": None,
            "description": None, "country": "United States",
            "fromdate": datetime(2024, 1, 1), "todate": datetime(2024, 1, 2),
            "iso3": "USA", "source": "NEIC", "url_report": None,
            "severity_text": "High", "longitude": -99.0, "latitude": 38.0,
            "updated_at": datetime(2024, 1, 2),
        }
        duplicate_rows = [
            {**common_risk, "id": "shared-low", "eventname": " Shared storm ", "alertlevel": "GREEN", "alertscore": 99, "severity": 9},
            {**common_risk, "id": "shared-red", "eventname": "shared storm", "alertlevel": "RED", "alertscore": 10, "severity": 1, "longitude": -98.0},
            {**common_risk, "id": "shared-orange-high", "eventname": "shared storm", "alertlevel": "ORANGE", "alertscore": 200, "severity": 20, "longitude": -97.0},
            {**common_risk, "id": "other", "eventname": "Other event", "alertlevel": "YELLOW", "alertscore": 5, "severity": 1, "longitude": -96.0},
        ]
        duplicate_session = _Session(sql_rows={"risk": duplicate_rows})
        deduped, _updated = service._risk(duplicate_session, 2024, None, None, None, [])
        self.assertEqual([item["recordId"] for item in deduped], ["shared-red", "other"])
        self.assertEqual(deduped[0]["duplicateRecordIds"], ["shared-low", "shared-orange-high"])


class MapApiTests(unittest.TestCase):
    def setUp(self):
        self._runtime_snapshot_env = patch.dict(
            os.environ,
            {"RUNTIME_SNAPSHOT_ENABLED": "false"},
            clear=False,
        )
        self._runtime_snapshot_env.start()

    def tearDown(self):
        self._runtime_snapshot_env.stop()

    def test_unknown_layer_is_404_and_database_errors_are_503(self):
        from fastapi import HTTPException
        from server import main

        with self.assertRaises(HTTPException) as unknown:
            asyncio.run(main.map_layer("news-event", year=2024))
        self.assertEqual(unknown.exception.status_code, 404)

        class BrokenService:
            def get_layer(self, *_args, **_kwargs):
                raise RuntimeError("database offline")

        with patch.object(main, "MAP_DATA_SERVICE", BrokenService()):
            with self.assertRaises(HTTPException) as failed:
                asyncio.run(main.map_layer("price", year=2024))
        self.assertEqual(failed.exception.status_code, 503)

    def test_trade_measure_accepts_only_quantity_or_value(self):
        from fastapi import HTTPException
        from server import main

        with self.assertRaises(HTTPException) as invalid:
            asyncio.run(main.map_layer("trade-route", year=2024, measure="mixed"))
        self.assertEqual(invalid.exception.status_code, 422)

    def test_news_map_layer_preserves_word_cloud_payload(self):
        from server import main

        async def fake_news_search(**_kwargs):
            return {
                "provider": "bing_news", "status": "available",
                "items": [{"id": "story-1", "title": "Global market supply"}],
                "wordCloud": {
                    "status": "available", "documentCount": 1,
                    "terms": [{"text": "market", "count": 1, "itemIds": ["story-1"]}],
                },
            }

        with patch.object(main, "news_search", fake_news_search):
            payload = asyncio.run(main.news_map_layer(commodity="all", days=2, limit=5))
        self.assertEqual(payload["wordCloud"]["terms"][0]["itemIds"], ["story-1"])


if __name__ == "__main__":
    unittest.main()
