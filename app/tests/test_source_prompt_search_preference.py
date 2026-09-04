from unittest import TestCase

from app.sources.eia.prompt import EIA_INSTRUCTIONS
from app.sources.epu.prompt import EPU_INSTRUCTIONS
from app.sources.fao.prompt import FAO_INSTRUCTIONS
from app.sources.gdacs.prompt import GDACS_INSTRUCTIONS
from app.sources.openmeteo.prompt import OPENMETEO_INSTRUCTIONS
from app.sources.shipping.prompt import SHIPPING_INSTRUCTIONS
from app.sources.gscpi.prompt import GSCPI_INSTRUCTIONS
from app.sources.worldbank.prompt import WORLDBANK_INSTRUCTIONS
from app.sources.bdi.prompt import BDI_INSTRUCTIONS
from app.sources.comtrade.prompt import COMTRADE_INSTRUCTIONS


class SourcePromptSearchPreferenceTests(TestCase):
    def test_every_source_prefers_one_focused_web_search(self) -> None:
        for instructions in (
            EIA_INSTRUCTIONS,
            GDACS_INSTRUCTIONS,
            FAO_INSTRUCTIONS,
            OPENMETEO_INSTRUCTIONS,
            EPU_INSTRUCTIONS,
            SHIPPING_INSTRUCTIONS,
            GSCPI_INSTRUCTIONS,
            WORLDBANK_INSTRUCTIONS,
            BDI_INSTRUCTIONS,
            COMTRADE_INSTRUCTIONS,
        ):
            self.assertTrue("Web Search" in instructions)
            self.assertIn("external_findings", instructions)
