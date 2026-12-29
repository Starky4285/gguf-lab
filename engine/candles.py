"""Candlestick pattern finder: textbook one-, two- and three-candle patterns on daily candles. No bot reads this file yet.

    find(o, h, l, c, atr) -> {pattern name: array of True/False, True on the candle that completes the pattern}

Sizes are measured against the stock's own usual day (ATR 14 of the day before), so one rule fits every stock.
Reversal patterns need a move to reverse: a fall (or rise) over the 5 sessions before the pattern starts.
"""
import numpy as np

BULL = ("hammer", "inverted hammer", "dragonfly doji", "bullish engulfing", "piercing line", "bullish harami", "tweezer bottom",
        "morning star", "three inside up", "three outside up", "three white soldiers", "bullish marubozu", "bullish kicker",
        "rising three methods", "inside day breakout", "bullish belt hold")
BEAR = ("shooting star", "hanging man", "gravestone doji", "bearish engulfing", "dark cloud cover", "bearish harami", "tweezer top",
        "evening star", "three inside down", "three outside down", "three black crows", "bearish marubozu", "bearish kicker")


def back(x, n):
    """x as it was n candles earlier."""
    out = np.full(len(x), np.nan)
    out[n:] = x[:-n]
    return out


def find(o, h, l, c, atr):
    o, h, l, c = (np.asarray(x, float) for x in (o, h, l, c))
    a = back(np.array([np.nan if x is None else x for x in atr], float), 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        body, rng = np.abs(c - o), h - l
        up, dn = c > o, c < o
        top, bot = np.maximum(o, c), np.minimum(o, c)
        upw, low = h - top, bot - l                             # upper and lower wick
        real = rng >= 0.5 * a                                   # not a dead day
        long_, small = body >= 0.6 * a, body <= 0.3 * a
        doji = body <= 0.1 * rng
        O1, H1, L1, C1, O2, C2 = back(o, 1), back(h, 1), back(l, 1), back(c, 1), back(o, 2), back(c, 2)
        P = lambda m, n: back(m.astype(float), n) == 1          # noqa: E731 - was m true n candles ago
        fell = {n: back(c, n) < back(c, n + 5) - a for n in (1, 2, 3)}    # fell by more than one usual day before an n-candle pattern
        rose = {n: back(c, n) > back(c, n + 5) + a for n in (1, 2, 3)}
        mid1, mid2 = (O1 + C1) / 2, (O2 + C2) / 2
        near = np.abs(l - L1) <= 0.05 * a
        nearh = np.abs(h - H1) <= 0.05 * a
        hammer = real & (low >= 2 * body) & (upw <= 0.15 * rng) & (body > 0.05 * rng)
        star = real & (upw >= 2 * body) & (low <= 0.15 * rng) & (body > 0.05 * rng)
        bull_eng = up & P(dn, 1) & (o <= C1) & (c >= O1) & (body > np.abs(C1 - O1)) & (body >= 0.4 * a)
        bear_eng = dn & P(up, 1) & (o >= C1) & (c <= O1) & (body > np.abs(C1 - O1)) & (body >= 0.4 * a)
        bull_har = P(dn & long_, 1) & (top < O1) & (bot > C1) & (body <= 0.5 * np.abs(C1 - O1))
        bear_har = P(up & long_, 1) & (top < C1) & (bot > O1) & (body <= 0.5 * np.abs(C1 - O1))
        maru = real & (body >= 0.9 * rng) & (body >= 1.0 * a)
        inside = (h < H1) & (l > L1)
        out = {
            "hammer": hammer & fell[1], "inverted hammer": star & fell[1],
            "dragonfly doji": real & doji & (low >= 0.7 * rng) & fell[1],
            "bullish engulfing": bull_eng & fell[2],
            "piercing line": up & P(dn & long_, 1) & (o < C1) & (c > mid1) & (c < O1) & fell[2],
            "bullish harami": bull_har & fell[2],
            "tweezer bottom": near & up & P(dn, 1) & real & fell[2],
            "morning star": P(dn & long_, 2) & P(small, 1) & (np.maximum(O1, C1) < mid2) & up & (body >= 0.4 * a) & (c > mid2) & fell[3],
            "three inside up": P(bull_har, 1) & up & (c > O2) & fell[3],
            "three outside up": P(bull_eng, 1) & (c > C1) & up & fell[3],
            "three white soldiers": up & P(up, 1) & P(up, 2) & (c > C1) & (C1 > C2) & (o < C1) & (o > O1) & (O1 < C2) & (O1 > O2)
            & (body >= 0.4 * a) & P(body >= 0.4 * a, 1) & P(body >= 0.4 * a, 2) & (upw <= 0.3 * rng),
            "bullish marubozu": maru & up,
            "bullish kicker": up & long_ & P(dn & (body >= 0.4 * a), 1) & (o > O1),
            "rising three methods": up & long_ & (c > back(c, 4)) & P(up & long_, 4) & P(small, 3) & P(small, 2) & P(small, 1)
            & (np.minimum.reduce([L1, back(l, 2), back(l, 3)]) > back(l, 4)) & (np.maximum.reduce([H1, back(h, 2), back(h, 3)]) < back(h, 4)),
            "inside day breakout": P(inside, 1) & (c > back(h, 2)) & up,
            "bullish belt hold": up & long_ & (low <= 0.05 * rng) & (o < C1) & fell[1],
            "shooting star": star & rose[1], "hanging man": hammer & rose[1],
            "gravestone doji": real & doji & (upw >= 0.7 * rng) & rose[1],
            "bearish engulfing": bear_eng & rose[2],
            "dark cloud cover": dn & P(up & long_, 1) & (o > C1) & (c < mid1) & (c > O1) & rose[2],
            "bearish harami": bear_har & rose[2],
            "tweezer top": nearh & dn & P(up, 1) & real & rose[2],
            "evening star": P(up & long_, 2) & P(small, 1) & (np.minimum(O1, C1) > mid2) & dn & (body >= 0.4 * a) & (c < mid2) & rose[3],
            "three inside down": P(bear_har, 1) & dn & (c < O2) & rose[3],
            "three outside down": P(bear_eng, 1) & (c < C1) & dn & rose[3],
            "three black crows": dn & P(dn, 1) & P(dn, 2) & (c < C1) & (C1 < C2) & (o > C1) & (o < O1) & (O1 > C2) & (O1 < O2)
            & (body >= 0.4 * a) & P(body >= 0.4 * a, 1) & P(body >= 0.4 * a, 2) & (low <= 0.3 * rng),
            "bearish marubozu": maru & dn,
            "bearish kicker": dn & long_ & P(up & (body >= 0.4 * a), 1) & (o < O1),
        }
    return {k: np.asarray(v, bool) for k, v in out.items()}
