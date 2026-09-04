from datetime import date
from typing import Literal

from pydantic import BaseModel


class ComtradeObservation(BaseModel):
    commodity: str
    period: date
    value: float
    unit: str
    flow: Literal["imports", "exports"]
    measure: Literal["quantity", "value"]
    frequency: str
    partner: str | None = None
    is_world_total: bool = False
    metric_type: str = "trade_flow"
    record_id: str | None = None
