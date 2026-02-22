"""Technical indicators for sniper strategy. Pure Python, no pandas."""

from __future__ import annotations


def rsi(closes: list[float], period: int = 14) -> float | None:
    """
    RSI (14 period). Returns 0-100 or None if insufficient data.
    oversold < 30 = bullish, overbought > 70 = bearish
    """
    if len(closes) < period + 1:
        return None

    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))

    if len(gains) < period:
        return None

    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def ema(data: list[float], period: int) -> list[float]:
    """Exponential moving average."""
    if not data or period < 1:
        return []
    mult = 2.0 / (period + 1)
    result = [data[0]]
    for i in range(1, len(data)):
        val = (data[i] - result[-1]) * mult + result[-1]
        result.append(val)
    return result


def macd(
    closes: list[float], fast: int = 12, slow: int = 26, signal_period: int = 9
) -> tuple[float | None, float | None, float | None]:
    """
    MACD (12/26/9). Returns (macd_line, signal_line, histogram) or (None,None,None).
    Crossover direction = signal direction.
    """
    min_bars = slow + signal_period
    if len(closes) < min_bars:
        return (None, None, None)

    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    macd_line = [ema_fast[i] - ema_slow[i] for i in range(len(closes))]
    signal_ema = ema(macd_line, signal_period)

    macd_val = macd_line[-1]
    signal_val = signal_ema[-1]
    hist = macd_val - signal_val
    return (macd_val, signal_val, hist)


def roc(closes: list[float], period: int = 10) -> float | None:
    """Rate of Change: (close - close_n_ago) / close_n_ago * 100."""
    if len(closes) < period + 1:
        return None
    curr = closes[-1]
    past = closes[-1 - period]
    if past == 0:
        return None
    return ((curr - past) / past) * 100.0


def bollinger_bands(
    closes: list[float], period: int = 20, std_dev: float = 2.0
) -> tuple[float | None, float | None, float | None, float | None]:
    """
    Bollinger Bands (20/2). Returns (upper, middle, lower, position).
    position: -1 at lower band (expect Up), +1 at upper band (expect Down), 0 at middle.
    Normalized position in [-1, 1] based on distance from middle to bands.
    """
    if len(closes) < period:
        return (None, None, None, None)

    slice_closes = closes[-period:]
    mean = sum(slice_closes) / period
    variance = sum((x - mean) ** 2 for x in slice_closes) / period
    std = variance ** 0.5 if variance > 0 else 0

    upper = mean + std_dev * std
    lower = mean - std_dev * std
    middle = mean
    price = closes[-1]

    if upper == lower:
        position = 0.0
    else:
        # position: -1 at lower band (bullish), 0 at middle, +1 at upper band (bearish)
        position = (price - middle) / (upper - lower)
        position = max(-1.0, min(1.0, position))

    return (upper, middle, lower, position)


def vwap(
    opens: list[float], highs: list[float], lows: list[float],
    closes: list[float], volumes: list[float]
) -> float | None:
    """Volume-weighted average price for the given bars."""
    if not opens or len(opens) != len(volumes):
        return None
    cum_tp_v = 0.0
    cum_v = 0.0
    for i in range(len(opens)):
        tp = (highs[i] + lows[i] + closes[i]) / 3.0
        v = volumes[i] if i < len(volumes) else 0
        cum_tp_v += tp * v
        cum_v += v
    if cum_v == 0:
        return None
    return cum_tp_v / cum_v


def vwap_distance(
    close: float, vwap_val: float | None
) -> float | None:
    """
    Distance from VWAP as fraction: (close - vwap) / vwap.
    If price significantly below VWAP, bias Up (negative distance).
    """
    if vwap_val is None or vwap_val == 0:
        return None
    return (close - vwap_val) / vwap_val


def last_n_candle_directions(closes: list[float], n: int = 3) -> list[int]:
    """
    Direction of last n candles: 1 = up (close > prev_close), -1 = down, 0 = flat.
    Returns list of -1, 0, or 1 for each of the last n-1 comparisons.
    """
    if len(closes) < n + 1:
        return []
    directions = []
    for i in range(len(closes) - n, len(closes) - 1):
        if closes[i + 1] > closes[i]:
            directions.append(1)
        elif closes[i + 1] < closes[i]:
            directions.append(-1)
        else:
            directions.append(0)
    return directions
