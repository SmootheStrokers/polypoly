"""Signal generation and confidence scoring for sniper strategy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.sniper.indicators import (
    bollinger_bands,
    last_n_candle_directions,
    macd,
    roc,
    rsi,
    vwap,
    vwap_distance,
)


@dataclass
class SniperSignal:
    """Computed signal for one asset."""

    asset: str
    direction: str  # "Up" | "Down"
    confidence: float  # 0-100
    rsi: float | None
    macd_hist: float | None
    bb_position: float | None
    vwap_dist: float | None
    roc: float | None
    candle_bias: int  # -1, 0, 1
    polymarket_up_price: float | None
    polymarket_down_price: float | None
    volume_ratio: float | None  # last candle vs avg


def _rsi_score(rsi_val: float | None, direction: str) -> float:
    """RSI contribution: oversold->Up bullish, overbought->Down bearish. 0-15 pts."""
    if rsi_val is None:
        return 0.0
    if direction == "Up":
        if rsi_val < 30:
            return 15.0  # oversold = bullish
        if rsi_val > 70:
            return 0.0  # overbought = bearish for Up
        if rsi_val < 50:
            return 8.0
        return 3.0
    else:  # Down
        if rsi_val > 70:
            return 15.0  # overbought = bearish
        if rsi_val < 30:
            return 0.0  # oversold = bullish for Down
        if rsi_val > 50:
            return 8.0
        return 3.0


def _macd_score(macd_hist: float | None, direction: str) -> float:
    """MACD histogram: positive->bullish, negative->bearish. 0-15 pts."""
    if macd_hist is None:
        return 0.0
    if direction == "Up" and macd_hist > 0:
        return min(15.0, 7.5 + abs(macd_hist) * 100)  # scale by magnitude
    if direction == "Down" and macd_hist < 0:
        return min(15.0, 7.5 + abs(macd_hist) * 100)
    return 0.0


def _roc_score(roc_val: float | None, direction: str) -> float:
    """ROC: positive->bullish, negative->bearish. 0-10 pts."""
    if roc_val is None:
        return 0.0
    if direction == "Up" and roc_val > 0:
        return min(10.0, 5 + abs(roc_val) * 0.1)
    if direction == "Down" and roc_val < 0:
        return min(10.0, 5 + abs(roc_val) * 0.1)
    return 0.0


def _bb_score(bb_pos: float | None, direction: str) -> float:
    """Bollinger: lower band->Up, upper band->Down. 0-15 pts."""
    if bb_pos is None:
        return 0.0
    if direction == "Up" and bb_pos < -0.5:
        return 15.0 * (1 + bb_pos)  # -0.5 to -1 = full score
    if direction == "Down" and bb_pos > 0.5:
        return 15.0 * bb_pos  # 0.5 to 1 = full score
    return 0.0


def _vwap_score(vwap_dist: float | None, direction: str) -> float:
    """Price below VWAP -> bias Up. 0-10 pts."""
    if vwap_dist is None:
        return 0.0
    if direction == "Up" and vwap_dist < -0.001:
        return min(10.0, 5 + abs(vwap_dist) * 1000)
    if direction == "Down" and vwap_dist > 0.001:
        return min(10.0, 5 + abs(vwap_dist) * 1000)
    return 0.0


def _candle_bias_score(candle_bias: int, direction: str) -> float:
    """2 of last 3 candles same direction -> momentum. 0-10 pts."""
    if candle_bias == 0:
        return 0.0
    if direction == "Up" and candle_bias > 0:
        return 10.0
    if direction == "Down" and candle_bias < 0:
        return 10.0
    return 0.0


def _volume_score(vol_ratio: float | None) -> float:
    """High volume = stronger signal. 0-5 pts."""
    if vol_ratio is None or vol_ratio <= 1.0:
        return 0.0
    return min(5.0, (vol_ratio - 1.0) * 2.5)


def _polymarket_contrarian_score(
    up_price: float | None, down_price: float | None, direction: str
) -> float:
    """
    Polymarket contrarian: if Up < 0.45 consider contrarian Up; if Down < 0.45 consider Down.
    Cross-check with technical signal. 0-10 pts.
    """
    if direction == "Up" and up_price is not None and up_price < 0.45:
        return 10.0 * (1.0 - up_price / 0.45)  # more underpriced = higher score
    if direction == "Down" and down_price is not None and down_price < 0.45:
        return 10.0 * (1.0 - down_price / 0.45)
    return 0.0


def compute_signals(
    asset: str,
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    volumes: list[float],
    polymarket_up_ask: float | None = None,
    polymarket_down_ask: float | None = None,
) -> tuple[SniperSignal, SniperSignal]:
    """
    Compute Up and Down signals with confidence scores.
    Returns (up_signal, down_signal).
    """
    rsi_val = rsi(closes, 14)
    macd_line, macd_sig, macd_hist = macd(closes, 12, 26, 9)
    roc_val = roc(closes, 10)
    _, _, _, bb_pos = bollinger_bands(closes, 20, 2)
    vwap_val = vwap(opens, highs, lows, closes, volumes)
    vwap_dist = vwap_distance(closes[-1], vwap_val) if closes else None

    directions = last_n_candle_directions(closes, 3)
    candle_bias = sum(directions) if directions else 0
    if candle_bias >= 2:
        candle_bias = 1
    elif candle_bias <= -2:
        candle_bias = -1
    else:
        candle_bias = 0

    vol_ratio = None
    if len(volumes) >= 2:
        avg_vol = sum(volumes[:-1]) / (len(volumes) - 1) if len(volumes) > 1 else volumes[0]
        vol_ratio = volumes[-1] / avg_vol if avg_vol > 0 else None

    up_score = (
        _rsi_score(rsi_val, "Up")
        + _macd_score(macd_hist, "Up")
        + _roc_score(roc_val, "Up")
        + _bb_score(bb_pos, "Up")
        + _vwap_score(vwap_dist, "Up")
        + _candle_bias_score(candle_bias, "Up")
        + _volume_score(vol_ratio)
        + _polymarket_contrarian_score(polymarket_up_ask, polymarket_down_ask, "Up")
    )
    down_score = (
        _rsi_score(rsi_val, "Down")
        + _macd_score(macd_hist, "Down")
        + _roc_score(roc_val, "Down")
        + _bb_score(bb_pos, "Down")
        + _vwap_score(vwap_dist, "Down")
        + _candle_bias_score(candle_bias, "Down")
        + _volume_score(vol_ratio)
        + _polymarket_contrarian_score(polymarket_up_ask, polymarket_down_ask, "Down")
    )

    max_raw = 90.0
    up_conf = min(100.0, (up_score / max_raw) * 100.0) if max_raw > 0 else 0.0
    down_conf = min(100.0, (down_score / max_raw) * 100.0) if max_raw > 0 else 0.0

    up_signal = SniperSignal(
        asset=asset,
        direction="Up",
        confidence=up_conf,
        rsi=rsi_val,
        macd_hist=macd_hist,
        bb_position=bb_pos,
        vwap_dist=vwap_dist,
        roc=roc_val,
        candle_bias=candle_bias,
        polymarket_up_price=polymarket_up_ask,
        polymarket_down_price=polymarket_down_ask,
        volume_ratio=vol_ratio,
    )
    down_signal = SniperSignal(
        asset=asset,
        direction="Down",
        confidence=down_conf,
        rsi=rsi_val,
        macd_hist=macd_hist,
        bb_position=bb_pos,
        vwap_dist=vwap_dist,
        roc=roc_val,
        candle_bias=candle_bias,
        polymarket_up_price=polymarket_up_ask,
        polymarket_down_price=polymarket_down_ask,
        volume_ratio=vol_ratio,
    )
    return (up_signal, down_signal)


def get_signal_score_breakdown(
    rsi_val: float | None,
    macd_hist: float | None,
    roc_val: float | None,
    bb_pos: float | None,
    vwap_dist: float | None,
    candle_bias: int,
    vol_ratio: float | None,
    polymarket_up: float | None,
    polymarket_down: float | None,
    direction: str,
) -> dict[str, float]:
    """Return raw score breakdown for logging (RSI, MACD, BB, VWAP, candle, volume, polymarket)."""
    return {
        "rsi": _rsi_score(rsi_val, direction),
        "macd": _macd_score(macd_hist, direction),
        "roc": _roc_score(roc_val, direction),
        "bb": _bb_score(bb_pos, direction),
        "vwap": _vwap_score(vwap_dist, direction),
        "candle": _candle_bias_score(candle_bias, direction),
        "volume": _volume_score(vol_ratio),
        "polymarket": _polymarket_contrarian_score(polymarket_up, polymarket_down, direction),
    }


def direction_confirmation(price_ticks: list[float], direction: str) -> bool:
    """
    Check if first 2+ price moves trending same way (for entry timing).
    price_ticks: list of prices sampled every 5s during the window.
    Needs at least 3 ticks to have 2 moves.
    """
    if len(price_ticks) < 3:
        return False
    ups = sum(1 for i in range(1, len(price_ticks)) if price_ticks[i] > price_ticks[i - 1])
    downs = sum(1 for i in range(1, len(price_ticks)) if price_ticks[i] < price_ticks[i - 1])
    if direction == "Up":
        return ups >= 2 and ups >= downs
    return downs >= 2 and downs >= ups
