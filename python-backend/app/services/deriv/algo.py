"""
python-backend/app/services/deriv/algo.py

Semi-auto trading algorithm for Deriv.
Analyses candles for synthetic indices and commodities,
produces BUY / SELL / HOLD signals with confidence + trade setup.

Strategies: EMA crossover, RSI, Bollinger Bands, ATR Momentum.
In semi-auto mode signals are only stored — actual trade placement
requires the user to click Approve in the dashboard (POST /deriv/trade).
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)

# ── Instruments ───────────────────────────────────────────────────────────────

SYNTHETIC_SYMBOLS = [
    "R_75",    # Volatility 75 Index
    "R_100",   # Volatility 100 Index
    "R_50",    # Volatility 50 Index
    "R_25",    # Volatility 25 Index
    "RDBULL",  # Bull Market Index
    "RDBEAR",  # Bear Market Index
]

COMMODITY_SYMBOLS = [
    "frxXAUUSD",  # Gold vs USD
    "frxXAGUSD",  # Silver vs USD
]

ALL_SYMBOLS = SYNTHETIC_SYMBOLS + COMMODITY_SYMBOLS

# ── Risk settings ─────────────────────────────────────────────────────────────

DEFAULT_STAKE_USD  = 5.0
DEFAULT_MULTIPLIER = 10
MIN_CONFIDENCE     = 0.55


# ── Signal dataclass ──────────────────────────────────────────────────────────

@dataclass
class Signal:
    symbol:       str
    signal:       str            # "BUY" | "SELL" | "HOLD" | "ERROR"
    confidence:   float
    score:        float
    price:        Optional[float]
    atr:          Optional[float]
    strategies:   dict
    setup:        Optional[dict]  # direction, stake, multiplier, sl, tp, etc.
    risk_ok:      bool
    risk_reason:  str
    analysed_at:  float = field(default_factory=time.time)
    error:        Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "symbol":     self.symbol,
            "signal":     self.signal,
            "confidence": round(self.confidence, 3),
            "score":      round(self.score, 3),
            "price":      self.price,
            "atr":        round(self.atr, 6) if self.atr else None,
            "strategies": self.strategies,
            "trade_setup": self.setup,
            "risk_check": {"approved": self.risk_ok, "reason": self.risk_reason},
            "agreeing_strategies": sum(
                1 for s in self.strategies.values()
                if s.get("signal") in ("BUY", "SELL") and s.get("signal") == self.signal
            ),
            "analysed_at": self.analysed_at,
            "error":       self.error,
        }


# ── Technical indicators ──────────────────────────────────────────────────────

def ema(closes: np.ndarray, period: int) -> np.ndarray:
    result = np.full_like(closes, np.nan)
    if len(closes) < period:
        return result
    k = 2 / (period + 1)
    result[period - 1] = closes[:period].mean()
    for i in range(period, len(closes)):
        result[i] = closes[i] * k + result[i - 1] * (1 - k)
    return result


def rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    delta    = np.diff(closes)
    gain     = np.where(delta > 0, delta, 0.0)
    loss     = np.where(delta < 0, -delta, 0.0)
    avg_gain = np.full(len(closes), np.nan)
    avg_loss = np.full(len(closes), np.nan)
    if len(gain) < period:
        return avg_gain
    avg_gain[period] = gain[:period].mean()
    avg_loss[period] = loss[:period].mean()
    for i in range(period + 1, len(closes)):
        avg_gain[i] = (avg_gain[i - 1] * (period - 1) + gain[i - 1]) / period
        avg_loss[i] = (avg_loss[i - 1] * (period - 1) + loss[i - 1]) / period
    rs      = np.where(avg_loss == 0, 100.0, avg_gain / avg_loss)
    rsi_arr = 100 - (100 / (1 + rs))
    rsi_arr[:period] = np.nan
    return rsi_arr


def bollinger(closes: np.ndarray, period: int = 20, std_dev: float = 2.0):
    upper = np.full_like(closes, np.nan)
    mid   = np.full_like(closes, np.nan)
    lower = np.full_like(closes, np.nan)
    for i in range(period - 1, len(closes)):
        window = closes[i - period + 1:i + 1]
        m = window.mean()
        s = window.std(ddof=1)
        mid[i]   = m
        upper[i] = m + std_dev * s
        lower[i] = m - std_dev * s
    return upper, mid, lower


def atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    tr = np.maximum(
        highs - lows,
        np.maximum(
            np.abs(highs - np.roll(closes, 1)),
            np.abs(lows  - np.roll(closes, 1)),
        ),
    )
    tr[0] = highs[0] - lows[0]
    atr_arr = np.full_like(closes, np.nan)
    if len(tr) < period:
        return atr_arr
    atr_arr[period - 1] = tr[:period].mean()
    for i in range(period, len(tr)):
        atr_arr[i] = (atr_arr[i - 1] * (period - 1) + tr[i]) / period
    return atr_arr


# ── Strategy functions ────────────────────────────────────────────────────────

def strategy_ema_cross(closes: np.ndarray) -> dict:
    fast = ema(closes, 9)
    slow = ema(closes, 21)
    if any(np.isnan(x) for x in [fast[-1], slow[-1], fast[-2], slow[-2]]):
        return {"signal": "HOLD", "confidence": 0.0, "timeframe": "1h", "details": "Not enough data"}
    crossed_up   = fast[-2] <= slow[-2] and fast[-1] > slow[-1]
    crossed_down = fast[-2] >= slow[-2] and fast[-1] < slow[-1]
    gap_pct = abs(fast[-1] - slow[-1]) / slow[-1] * 100
    if crossed_up:
        return {"signal": "BUY",  "confidence": min(0.5 + gap_pct * 2, 0.9), "timeframe": "1h", "details": f"EMA9 crossed above EMA21 (gap {gap_pct:.3f}%)"}
    if crossed_down:
        return {"signal": "SELL", "confidence": min(0.5 + gap_pct * 2, 0.9), "timeframe": "1h", "details": f"EMA9 crossed below EMA21 (gap {gap_pct:.3f}%)"}
    above = fast[-1] > slow[-1]
    return {"signal": "HOLD", "confidence": 0.3, "timeframe": "1h", "details": f"EMA9 {'above' if above else 'below'} EMA21, no crossover yet"}


def strategy_rsi(closes: np.ndarray) -> dict:
    rsi_arr = rsi(closes)
    r = rsi_arr[~np.isnan(rsi_arr)]
    if len(r) == 0:
        return {"signal": "HOLD", "confidence": 0.0, "timeframe": "1h", "details": "Not enough data"}
    val = r[-1]
    if val < 30:
        return {"signal": "BUY",  "confidence": min(0.5 + (30 - val) / 30, 0.95), "timeframe": "1h", "details": f"RSI oversold at {val:.1f}"}
    if val > 70:
        return {"signal": "SELL", "confidence": min(0.5 + (val - 70) / 30, 0.95), "timeframe": "1h", "details": f"RSI overbought at {val:.1f}"}
    return {"signal": "HOLD", "confidence": 0.3, "timeframe": "1h", "details": f"RSI neutral at {val:.1f}"}


def strategy_bollinger(closes: np.ndarray) -> dict:
    upper, mid, lower = bollinger(closes)
    p, u, m, l = closes[-1], upper[-1], mid[-1], lower[-1]
    if any(np.isnan(x) for x in [u, m, l]):
        return {"signal": "HOLD", "confidence": 0.0, "timeframe": "1h", "details": "Not enough data"}
    band_width = (u - l) / m * 100
    if p <= l:
        return {"signal": "BUY",  "confidence": min(0.5 + (l - p) / (l + 1e-8), 0.9), "timeframe": "1h", "details": f"Price at lower band ({band_width:.1f}% width)"}
    if p >= u:
        return {"signal": "SELL", "confidence": min(0.5 + (p - u) / (u + 1e-8), 0.9), "timeframe": "1h", "details": f"Price at upper band ({band_width:.1f}% width)"}
    pos = (p - l) / (u - l)
    return {"signal": "HOLD", "confidence": 0.3, "timeframe": "1h", "details": f"Price mid-band (pos {pos:.2f})"}


def strategy_atr_momentum(closes: np.ndarray, highs: np.ndarray, lows: np.ndarray) -> dict:
    atr_arr = atr(highs, lows, closes)
    a = atr_arr[~np.isnan(atr_arr)]
    if len(a) < 5:
        return {"signal": "HOLD", "confidence": 0.0, "timeframe": "1h", "details": "Not enough data"}
    current_atr = a[-1]
    avg_atr     = a[-20:].mean() if len(a) >= 20 else a.mean()
    momentum_5  = closes[-1] - closes[-6] if len(closes) >= 6 else 0
    vol_ratio   = current_atr / avg_atr if avg_atr > 0 else 1
    if vol_ratio < 0.5:
        return {"signal": "HOLD", "confidence": 0.3, "timeframe": "1h", "details": f"Low volatility (ATR ratio {vol_ratio:.2f})"}
    conf = min(0.4 + vol_ratio * 0.1, 0.8)
    if momentum_5 > current_atr * 0.5:
        return {"signal": "BUY",  "confidence": conf, "timeframe": "1h", "details": f"Bullish momentum, ATR={current_atr:.5f}"}
    if momentum_5 < -current_atr * 0.5:
        return {"signal": "SELL", "confidence": conf, "timeframe": "1h", "details": f"Bearish momentum, ATR={current_atr:.5f}"}
    return {"signal": "HOLD", "confidence": 0.3, "timeframe": "1h", "details": f"ATR={current_atr:.5f}, vol ratio={vol_ratio:.2f}"}


# ── Signal aggregation ────────────────────────────────────────────────────────

def aggregate_signals(
    symbol: str,
    strategies: dict,
    current_price: float,
    atr_val: Optional[float],
) -> Signal:
    scores = {"BUY": 0.0, "SELL": 0.0}
    for s in strategies.values():
        if s["signal"] == "BUY":
            scores["BUY"] += s["confidence"]
        elif s["signal"] == "SELL":
            scores["SELL"] += s["confidence"]

    n          = len(strategies)
    buy_score  = scores["BUY"]  / n if n else 0
    sell_score = scores["SELL"] / n if n else 0

    if buy_score > sell_score and buy_score >= MIN_CONFIDENCE:
        signal     = "BUY"
        confidence = buy_score
        score      = buy_score - sell_score
    elif sell_score > buy_score and sell_score >= MIN_CONFIDENCE:
        signal     = "SELL"
        confidence = sell_score
        score      = -(sell_score - buy_score)
    else:
        return Signal(
            symbol=symbol, signal="HOLD",
            confidence=max(buy_score, sell_score),
            score=buy_score - sell_score,
            price=current_price, atr=atr_val,
            strategies=strategies, setup=None,
            risk_ok=False, risk_reason="Signal below confidence threshold",
        )

    # Build trade setup
    direction = "up" if signal == "BUY" else "down"
    setup: dict = {
        "direction":     direction,
        "stake":         DEFAULT_STAKE_USD,
        "multiplier":    DEFAULT_MULTIPLIER,
        "symbol":        symbol,
        "contract_type": "MULTUP" if direction == "up" else "MULTDOWN",
    }
    if atr_val:
        setup["stop_loss"]   = round(DEFAULT_STAKE_USD * 0.5,  2)   # 50 % of stake
        setup["take_profit"] = round(DEFAULT_STAKE_USD * 1.5,  2)   # 150 % of stake (1:3 R:R)

    return Signal(
        symbol=symbol, signal=signal,
        confidence=confidence, score=score,
        price=current_price, atr=atr_val,
        strategies=strategies, setup=setup,
        risk_ok=True, risk_reason="Approved",
    )


# ── Main analyser ─────────────────────────────────────────────────────────────

async def analyse_symbol(client, symbol: str) -> Signal:
    """Fetch 1h candles and run all four strategies for one symbol."""
    try:
        candles = await client.get_candles(symbol, granularity=3600, count=120)
        if len(candles) < 30:
            return Signal(
                symbol=symbol, signal="ERROR", confidence=0, score=0,
                price=None, atr=None, strategies={}, setup=None,
                risk_ok=False, risk_reason="Insufficient data",
                error="Not enough candles returned",
            )

        highs  = np.array([float(c["high"])  for c in candles])
        lows   = np.array([float(c["low"])   for c in candles])
        closes = np.array([float(c["close"]) for c in candles])

        atr_arr = atr(highs, lows, closes)
        valid   = atr_arr[~np.isnan(atr_arr)]
        atr_val = float(valid[-1]) if len(valid) else None

        strategies = {
            "EMA Cross":    strategy_ema_cross(closes),
            "RSI":          strategy_rsi(closes),
            "Bollinger":    strategy_bollinger(closes),
            "ATR Momentum": strategy_atr_momentum(closes, highs, lows),
        }

        return aggregate_signals(symbol, strategies, float(closes[-1]), atr_val)

    except Exception as e:
        logger.error(f"analyse_symbol({symbol}): {e}")
        return Signal(
            symbol=symbol, signal="ERROR", confidence=0, score=0,
            price=None, atr=None, strategies={}, setup=None,
            risk_ok=False, risk_reason=str(e), error=str(e),
        )


async def scan_all(client, symbols: list = ALL_SYMBOLS) -> list:
    """Run analyse_symbol concurrently across all symbols."""
    tasks = [analyse_symbol(client, s) for s in symbols]
    return await asyncio.gather(*tasks)