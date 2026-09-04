from app.agent_factory import create_agent
from app.reporting.source import ReportSource
from app.sources.eia.prompt import EIA_INSTRUCTIONS
from app.sources.eia.schemas import EiaBriefResult
from app.sources.eia.service import EiaReportService
from app.sources.gdacs.prompt import (
    GDACS_INSTRUCTIONS,
)
from functools import lru_cache
from app.config import (
    Settings,
    get_settings,
)
from app.sources.gdacs.schemas import (
    GdacsBriefResult,
)
from app.sources.gdacs.service import (
    GdacsReportService,
)
from app.sources.fao.prompt import FAO_INSTRUCTIONS
from app.sources.fao.schemas import FaoBriefResult
from app.sources.fao.service import FaoReportService
from app.sources.openmeteo.prompt import OPENMETEO_INSTRUCTIONS
from app.sources.openmeteo.schemas import OpenMeteoBriefResult
from app.sources.openmeteo.service import OpenMeteoReportService
from app.sources.epu.prompt import EPU_INSTRUCTIONS
from app.sources.epu.schemas import EpuBriefResult
from app.sources.epu.service import EpuReportService
from app.sources.shipping.prompt import SHIPPING_INSTRUCTIONS
from app.sources.shipping.schemas import ShippingBriefResult
from app.sources.shipping.service import ShippingReportService
from app.sources.gscpi.prompt import GSCPI_INSTRUCTIONS
from app.sources.gscpi.schemas import GscpiBriefResult
from app.sources.gscpi.service import GscpiReportService
from app.sources.worldbank.prompt import WORLDBANK_INSTRUCTIONS
from app.sources.worldbank.schemas import WorldBankBriefResult
from app.sources.worldbank.service import WorldBankReportService
from app.sources.bdi.prompt import BDI_INSTRUCTIONS
from app.sources.bdi.schemas import BdiBriefResult
from app.sources.bdi.service import BdiReportService
from app.sources.comtrade.prompt import COMTRADE_INSTRUCTIONS
from app.sources.comtrade.schemas import ComtradeBriefResult
from app.sources.comtrade.service import ComtradeReportService
from app.search.tool import (
    ReportAgentDeps,
    web_search,
)
from app.search.evidence import (
    validate_evidence_output,
)

# Keep the public source list independent from the AI clients.  The dashboard
# and report-history endpoints can still validate/read a source when the model
# key is intentionally absent in a local demo; only generation needs a live
# registry of model-backed services.
REPORT_SOURCE_KEYS = (
    "eia",
    "gdacs",
    "fao",
    "openmeteo",
    "epu",
    "shipping",
    "gscpi",
    "worldbank",
    "bdi",
    "comtrade",
)

class ReportRegistry:
    """
    本质上就是：
    {
        "eia": eia_service,
        "gdacs": gdacs_service,
    }
    """
    def __init__(self):
        self._sources: dict[
            str,
            ReportSource,
        ] = {}

    def keys(
            self,
    ) -> list[str]:

        return list(
            self._sources.keys()
        )

    def register(
        self,
        source: ReportSource,
    ) -> None:

        if source.key in self._sources:
            raise ValueError(
                f"数据源已经注册: {source.key}"
            )

        self._sources[source.key] = source

    def get(
        self,
        key: str,
    ) -> ReportSource:

        source = self._sources.get(key)

        if source is None:
            raise KeyError(
                f"不支持的数据源: {key}"
            )

        return source


def create_report_registry(
    settings: Settings,
) -> ReportRegistry:

    registry = ReportRegistry()

    # ========================================================
    # EIA
    # ========================================================
    # 应用组装位置。
    eia_agent = create_agent(
        settings,
        output_type=EiaBriefResult,
        instructions=EIA_INSTRUCTIONS,
        tools=[
            web_search,
        ],
        deps_type=ReportAgentDeps,
    )
    eia_agent.output_validator(
        validate_evidence_output
    )

    eia_service = EiaReportService(
        eia_agent
    )

    registry.register(
        eia_service
    )

    # ========================================================
    # GDACS
    # ========================================================

    gdacs_agent = create_agent(
        settings,
        output_type=GdacsBriefResult,
        instructions=GDACS_INSTRUCTIONS,
        tools=[
            web_search,
        ],
        deps_type=ReportAgentDeps,
    )
    gdacs_agent.output_validator(
        validate_evidence_output
    )
    gdacs_service = GdacsReportService(
        gdacs_agent
    )

    registry.register(
        gdacs_service
    )

    # ========================================================
    # FAO
    # ========================================================
    fao_agent = create_agent(
        settings,
        output_type=FaoBriefResult,
        instructions=FAO_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    fao_agent.output_validator(validate_evidence_output)
    registry.register(FaoReportService(fao_agent))

    # ========================================================
    # Open-Meteo
    # ========================================================
    openmeteo_agent = create_agent(
        settings,
        output_type=OpenMeteoBriefResult,
        instructions=OPENMETEO_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    openmeteo_agent.output_validator(validate_evidence_output)
    registry.register(OpenMeteoReportService(openmeteo_agent))

    # ========================================================
    # EPU
    # ========================================================
    epu_agent = create_agent(
        settings,
        output_type=EpuBriefResult,
        instructions=EPU_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    epu_agent.output_validator(validate_evidence_output)
    registry.register(EpuReportService(epu_agent))

    # ========================================================
    # Shipping indices
    # ========================================================
    shipping_agent = create_agent(
        settings,
        output_type=ShippingBriefResult,
        instructions=SHIPPING_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    shipping_agent.output_validator(validate_evidence_output)
    registry.register(ShippingReportService(shipping_agent))

    # ========================================================
    # GSCPI
    # ========================================================
    gscpi_agent = create_agent(
        settings,
        output_type=GscpiBriefResult,
        instructions=GSCPI_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    gscpi_agent.output_validator(validate_evidence_output)
    registry.register(GscpiReportService(gscpi_agent))

    # ========================================================
    # World Bank commodity prices
    # ========================================================
    worldbank_agent = create_agent(
        settings,
        output_type=WorldBankBriefResult,
        instructions=WORLDBANK_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    worldbank_agent.output_validator(validate_evidence_output)
    registry.register(WorldBankReportService(worldbank_agent))

    # ========================================================
    # Baltic Dry Index
    # ========================================================
    bdi_agent = create_agent(
        settings,
        output_type=BdiBriefResult,
        instructions=BDI_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    bdi_agent.output_validator(validate_evidence_output)
    registry.register(BdiReportService(bdi_agent))

    # ========================================================
    # UN Comtrade
    # ========================================================
    comtrade_agent = create_agent(
        settings,
        output_type=ComtradeBriefResult,
        instructions=COMTRADE_INSTRUCTIONS,
        tools=[web_search],
        deps_type=ReportAgentDeps,
    )
    comtrade_agent.output_validator(validate_evidence_output)
    registry.register(ComtradeReportService(comtrade_agent))

    return registry

@lru_cache
def get_report_registry() -> ReportRegistry:
    """返回整个应用共享的 ReportRegistry。"""

    return create_report_registry(
        get_settings()
    )
