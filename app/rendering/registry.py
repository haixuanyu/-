from collections.abc import Callable

from app.rendering.schemas import (
    ReportIR,
)

from app.sources.eia.mapper import (
    map_eia_report,
)

from app.sources.gdacs.mapper import (
    map_gdacs_report,
)
from app.sources.fao.mapper import map_fao_report
from app.sources.openmeteo.mapper import map_openmeteo_report
from app.sources.epu.mapper import map_epu_report
from app.sources.shipping.mapper import map_shipping_report
from app.sources.gscpi.mapper import map_gscpi_report
from app.sources.worldbank.mapper import map_worldbank_report
from app.sources.bdi.mapper import map_bdi_report
from app.sources.comtrade.mapper import map_comtrade_report


ReportMapper = Callable[
    [object],
    ReportIR,
]


REPORT_MAPPERS: dict[
    str,
    ReportMapper,
] = {
    "eia": map_eia_report,
    "gdacs": map_gdacs_report,
    "fao": map_fao_report,
    "openmeteo": map_openmeteo_report,
    "epu": map_epu_report,
    "shipping": map_shipping_report,
    "gscpi": map_gscpi_report,
    "worldbank": map_worldbank_report,
    "bdi": map_bdi_report,
    "comtrade": map_comtrade_report,
}


def get_report_mapper(
    source: str,
) -> ReportMapper:

    mapper = REPORT_MAPPERS.get(
        source
    )

    if mapper is None:
        raise KeyError(
            f"没有报告渲染映射器: {source}"
        )

    return mapper
