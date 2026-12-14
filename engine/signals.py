"""Signal rules. Each works on completed daily candles only.

R1 Reversal  : stock in a downtrend, RSI made a higher low while price made a new 60-day low
               (selling is fading), and today it closes back above the 20-day EMA on 2x volume.
R2 Breakout  : close above the highest close of the previous 55 sessions on 1.5x volume,
               20-day EMA above 50-day EMA, RSI below 80.
R3 Trend MACD: price above the 200-day EMA, 50-day EMA above 200-day EMA,
               MACD crosses above its signal line today.
"""
from .indicators import atr, ema, macd, rsi

RULES = {
    "R1": "Reversal: RSI higher low + close back above 20-day EMA on 2x volume",
    "R2": "Breakout: new 55-day closing high on 1.5x volume in an uptrend",
    "R3": "Trend: MACD crosses up while above the 200-day EMA",
}


def _divergence(c, r, i, lookback=15, window=60, gap=5, rsi_gap=5.0):
    """Index j (within the last `lookback` sessions) where price made a new `window`-day closing low
    while RSI stayed at least `rsi_gap` points above its value at the earlier low. None if absent."""
    for j in range(i, max(i - lookback, window) - 1, -1):
        if r[j] is None:
            continue
        lo = min(c[j - window + 1:j + 1])
        if c[j] != lo:
            continue
        seg = range(j - window + 1, j - gap)
        k = min(seg, key=lambda x: c[x])
        if r[k] is not None and c[j] <= c[k] * 1.01 and r[j] >= r[k] + rsi_gap:
            return j, k
    return None


def analyse(symbol: str, bars: list) -> dict:
    """bars: [[date, o, h, l, c, v], ...] oldest first, completed days only."""
    n = len(bars)
    if n < 70:
        return None
    d = [b[0] for b in bars]
    h = [b[2] for b in bars]
    l = [b[3] for b in bars]
    c = [b[4] for b in bars]
    v = [b[5] for b in bars]
    e20, e50, e200 = ema(c, 20), ema(c, 50), ema(c, 200)
    r = rsi(c)
    m, s, hist = macd(c)
    a = atr(h, l, c)
    i = n - 1
    vavg = sum(v[i - 20:i]) / 20 if i >= 20 else 0
    vol_x = v[i] / vavg if vavg else None
    hi52, lo52 = max(h[-250:]), min(l[-250:])

    out = {
        "symbol": symbol, "date": d[i], "close": c[i],
        "ema20": e20[i], "ema50": e50[i], "ema200": e200[i],
        "rsi": r[i], "macd": m[i], "signal": s[i], "hist": hist[i], "atr": a[i],
        "vol_x": vol_x, "high52": hi52, "low52": lo52,
        "ret1y": c[i] / c[max(0, n - 250)] - 1,
        "buy": [], "cautions": [], "watch": [], "exit_hint": None,
    }

    # R1 Reversal ------------------------------------------------------------------------------
    div = _divergence(c, r, i)
    crossed20 = e20[i] is not None and e20[i - 1] is not None and c[i] > e20[i] and c[i - 1] <= e20[i - 1]
    downtrend = e50[i - 1] is not None and c[i - 1] < e50[i - 1]
    if div and downtrend:
        j, k = div
        why = (f"New 60-day low on {d[j]} (Rs {c[j]:.2f}) with RSI {r[j]:.0f}, "
               f"higher than {r[k]:.0f} at the earlier low on {d[k]}")
        if crossed20 and vol_x and vol_x >= 2:
            out["buy"].append({"rule": "R1", "why": [why, f"Closed above 20-day EMA (Rs {e20[i]:.2f}) on {vol_x:.1f}x volume"]})
        elif e20[i] and c[i] < e20[i]:
            out["watch"].append(f"Reversal watch: {why}. Buy signal if it closes above Rs {e20[i]:.2f} (20-day EMA) on 2x volume.")

    # R2 Breakout ------------------------------------------------------------------------------
    if n > 56 and e20[i] and e50[i] and r[i] is not None:
        prev_hi = max(c[i - 55:i])
        if c[i] > prev_hi and vol_x and vol_x >= 1.5 and e20[i] > e50[i] and r[i] < 80:
            out["buy"].append({"rule": "R2", "why": [f"Closed at Rs {c[i]:.2f}, above the 55-day high of Rs {prev_hi:.2f}",
                                                       f"Volume {vol_x:.1f}x normal; 20-day EMA above 50-day EMA; RSI {r[i]:.0f}"]})

    # R3 Trend MACD ----------------------------------------------------------------------------
    if e200[i] and e50[i] and hist[i] is not None and hist[i - 1] is not None:
        if c[i] > e200[i] and e50[i] > e200[i] and hist[i - 1] < 0 <= hist[i]:
            out["buy"].append({"rule": "R3", "why": [f"MACD crossed above its signal line ({m[i]:.2f} vs {s[i]:.2f})",
                                                       f"Price above 200-day EMA (Rs {e200[i]:.2f}); 50-day above 200-day"]})

    # Cautions -------------------------------------------------------------------------------------
    if r[i] is not None and r[i] >= 70:
        out["cautions"].append(f"Overheated: RSI {r[i]:.0f} (above 70). Fresh buying is risky.")
    if r[i] is not None and r[i] <= 30:
        out["cautions"].append(f"Oversold: RSI {r[i]:.0f}. Wait for a turn before buying.")
    if e200[i] and c[i] < e200[i]:
        out["cautions"].append(f"Long-term downtrend: below the 200-day EMA (Rs {e200[i]:.2f}).")
    if vol_x and vol_x >= 2 and c[i] < c[i - 1] * 0.97:
        out["cautions"].append(f"Heavy selling: fell {100 * (1 - c[i] / c[i - 1]):.1f}% on {vol_x:.1f}x volume.")
    if c[i] <= lo52 * 1.03:
        out["cautions"].append("Within 3% of its 52-week low.")
    if e20[i] and c[i] < e20[i]:
        out["exit_hint"] = f"Closed below the 20-day EMA (Rs {e20[i]:.2f})."
    return out
