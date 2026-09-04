from datetime import date

from pydantic import BaseModel


class WorldBankObservation(BaseModel):
    commodity: str
    period: date
    value: float
    unit: str

