# Intraday backtest: Friday and EDITH variants

Run 2026-12-21 16:48 IST. 49 sessions, 2026-10-09 to 2026-12-21, 517 stocks, Yahoo 5-minute candles. NIFTY 50 over the same days: +14.54%.

Each row is a Rs 1 lakh account. Costs are per round trip: 0.10% (charges) and 0.20% (charges plus slippage). Pass = profit at both costs, profit factor 1.2+, 30+ trades, and at most half the profit from the best 3 days. News filters cannot be replayed and are left out. This is a short test: a pass means worth trying on paper, nothing more.

## Friday: one trade a day with all its cash

| Variant | Return at 0.10% | at 0.20% | Trades | Win rate | Profit factor | Biggest drop | Best 3 days' share | Pass |
|---|---|---|---|---|---|---|---|---|
| F0 Friday as it is: yesterday's best signal, 30-min range, +2% / -1% | +2.01% | +0.39% | 16 | 44% | 1.29 | 2.88% | 272% | no |
| F1 Same pick, +3% target | +0.97% | -0.63% | 16 | 38% | 1.15 | 2.99% | 572% | no |
| F2 Same pick, no target: stop at the range low, hold to 3:15 | +10.37% | +8.62% | 16 | 50% | 3.26 | 1.78% | 91% | no |
| F3 Same pick, 15-min range (9:15-9:30) | -1.38% | -3.24% | 19 | 37% | 0.88 | 5.05% |  | no |
| F4 First of yesterday's top 3 signals to break out | +0.90% | -2.28% | 32 | 44% | 1.08 | 4.27% | 524% | no |
| F5 Today's busiest gainer at 9:45 (gap up, 2x opening volume), +2% / -1% | +1.73% | -0.38% | 21 | 33% | 1.17 | 3.65% | 300% | no |
| F6 Today's busiest gainer, stop at the range low, hold to 3:15 | -11.84% | -13.69% | 21 | 43% | 0.54 | 15.43% |  | no |
| F7 First of today's 3 busiest gainers, stop at the range low, hold to 3:15 | -11.41% | -15.15% | 43 | 37% | 0.77 | 17.96% |  | no |
| F8 As F6, only when NIFTY is above its open at 9:45 | -2.30% | -3.18% | 9 | 44% | 0.69 | 3.84% |  | no |

## EDITH: up to 2 positions, Rs 250 risk a trade, stops for the day at +Rs 1,000 or -Rs 500

| Variant | Return at 0.10% | at 0.20% | Trades | Win rate | Profit factor | Biggest drop | Best 3 days' share | Pass |
|---|---|---|---|---|---|---|---|---|
| E0 EDITH v4-B: 15-min range breakout, target 2x risk, buys to 2:30 | +5.41% | +3.73% | 118 | 50% | 1.57 | 1.57% | 50% | no |
| E1 No target: hold to 3:15 | +3.60% | +2.06% | 108 | 46% | 1.37 | 1.57% | 67% | no |
| E2 Buys before 11:00 only, target 2x risk | +4.04% | +2.58% | 104 | 49% | 1.46 | 1.49% | 59% | no |
| E3 Buys before 11:00, no target | +2.42% | +1.02% | 100 | 45% | 1.26 | 1.39% | 84% | no |
| E4 As E3, only stocks in a daily uptrend near their 55-day high | +0.75% | -0.61% | 89 | 45% | 1.08 | 2.18% | 293% | no |
| E5 As E3, only when NIFTY is above its open at 9:45 | +3.21% | +2.47% | 56 | 50% | 1.67 | 1.04% | 63% | no |
| E6 As E3 with a 30-min range | -0.35% | -1.62% | 93 | 40% | 0.96 | 3.46% |  | no |
| E7 As E3, opening volume 3x normal or more | +2.27% | +1.09% | 86 | 47% | 1.27 | 1.95% | 89% | no |

Paper test on past prices only. Not investment advice.
