import hashlib
import json
import os
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

WEIGHTS = {
    "direction": {
        "flow": 30,
        "momentum": 20,
        "premium": 20,
        "expansion": 15,
        "wallets": 15,
    },
    "pressure": {"aggression": 25, "impact": 25, "breadth": 25, "persistence": 25},
    "persistence": {"positions": 30, "harmony": 25, "efficiency": 25, "crowding": 20},
    "entry": {"value": 25, "basis": 25, "execution": 25, "risk": 25},
    "exit": {"divergence": 30, "abandonment": 25, "opposition": 25, "stretch": 20},
}
Fraction = Annotated[float, Field(ge=0, le=1)]
Positive = Annotated[float, Field(gt=0, le=1000000)]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    auto_trade_enabled: bool = False
    initial_equity: Positive = 200
    per_trade: Fraction = 0.10
    min_margin: Positive = 5
    margin_cap: Positive = 100
    min_leverage: int = Field(10, ge=1, le=100)
    max_leverage: int = Field(40, ge=1, le=100)
    min_loss: Positive = 2
    max_loss: Positive = 5
    taker: float = Field(0.00045, ge=0, le=0.05)
    maker: float = Field(0.00015, ge=0, le=0.05)
    slippage_bps: float = Field(3, ge=0, le=500)
    gap_bps: float = Field(10, ge=0, le=1000)
    funding_bps: float = Field(2, ge=0, le=500)
    max_lots: int = Field(4, ge=1, le=20)
    margin_limit: Fraction = 0.60
    risk_limit: Fraction = 0.10
    liquidation_buffer: Fraction = 0.65
    cooldown_minutes: int = Field(15, ge=0, le=1440)
    exclusion: Fraction = 0.0035
    breakeven: bool = True
    trailing: bool = True
    breakeven_r: Positive = 1
    trailing_r: Positive = 1.5
    trail_atr: Positive = 0.75
    stop_atr: Positive = 1.2
    coverage: Fraction = 0.70
    min_spot: int = Field(2, ge=2, le=4)
    min_perp: int = Field(2, ge=2, le=3)
    max_hourly_funding: Fraction = 0.001
    weights: dict[str, dict[str, Annotated[float, Field(ge=0, le=1000)]]] = WEIGHTS

    @model_validator(mode="after")
    def limits(self):
        if (
            self.min_margin > self.margin_cap
            or self.min_leverage > self.max_leverage
            or self.min_loss > self.max_loss
            or self.breakeven_r > self.trailing_r
        ):
            raise ValueError("Minimum must not exceed maximum or trailing threshold")
        if self.weights.keys() != WEIGHTS.keys():
            raise ValueError("Missing or unknown question")
        for k, v in self.weights.items():
            if v.keys() != WEIGHTS[k].keys() or not sum(v.values()):
                raise ValueError("Check weights for " + k)
            if abs(sum(v.values()) - 100) > 1e-9:
                self.weights[k] = {a: 100 * b / sum(v.values()) for a, b in v.items()}
        return self

    @property
    def version(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16]


def load(path: Path):
    return (
        Settings.model_validate_json(path.read_text()) if path.exists() else Settings()
    )


def save(path: Path, cfg: Settings):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(cfg.model_dump(), f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
