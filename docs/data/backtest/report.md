# Paper Trader backtest

Run 2026-12-20 21:14 IST. 5y of Yahoo daily candles; the first year only warms up the averages. NIFTY 500 stocks count only on days when they traded Rs 25 crore or more a day (20-session average) and closed at Rs 50 or more.

Each strategy runs as a Rs 1 lakh account with 10 equal slots, buying at the next open after a signal, with 0.12% charges a side. "Every signal" is the average result if every signal were taken (like Ultron). The stock lists are today's lists, which flatters all results; compare rows with each other and with NIFTY rather than reading any number as a forecast.

## Watchlist (110 stocks, 2023-01-04 to 2026-12-18)

NIFTY 50 over the same days: +42.6% (+9.5% a year), biggest drop 15.8%. By year: 2023 +20.4%, 2024 +8.8%, 2025 +10.5%, 2026 -1.5%

| Strategy | Account return | A year | Biggest drop | Trades | Win rate | Every signal: avg / trade | Profit factor |
|---|---|---|---|---|---|---|---|
| Current rules (R1+R2+R3) | -16.0% | -4.4% | 44.7% | 864 | 30% | 0.31% on 2552 | 1.11 |
| R1 reversal only | -8.9% | -2.4% | 21.4% | 121 | 25% | -0.75% on 122 | 0.8 |
| R2 breakout only | +35.0% | +8.0% | 17.9% | 631 | 32% | 0.52% on 1308 | 1.17 |
| R3 trend only | -3.1% | -0.8% | 34.7% | 810 | 31% | 0.42% on 1952 | 1.17 |
| R1 + R3 (no breakouts) | -19.1% | -5.3% | 46.7% | 838 | 30% | 0.34% on 2066 | 1.13 |
| Current, buys only when NIFTY > 50-day EMA | +16.5% | +4.0% | 28.7% | 605 | 33% | 0.51% on 1922 | 1.19 |
| Current, buys only when NIFTY > 200-day EMA | -2.8% | -0.7% | 35.9% | 676 | 30% | 0.45% on 2125 | 1.17 |
| Current, 40-session holding limit | +33.4% | +7.7% | 33.2% | 722 | 30% | 0.55% on 2383 | 1.21 |
| Pullback buyer | +19.6% | +4.7% | 20.6% | 1563 | 62% | 0.31% on 2622 | 1.23 |
| Momentum rotation (cash when NIFTY < 200-day EMA) | +144.0% | +25.7% | 17.5% | 174 |  |  |  |
| Momentum rotation (always invested) | +191.7% | +31.6% | 25.2% | 158 |  |  |  |

By year (account return):

| Strategy | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|
| Current rules (R1+R2+R3) | +21.5% | +0.2% | -26.4% | -6.2% |
| R1 reversal only | +2.7% | +6.9% | -12.0% | -5.7% |
| R2 breakout only | +25.8% | +20.1% | -7.7% | -3.2% |
| R3 trend only | +20.8% | -3.1% | -20.2% | +3.6% |
| R1 + R3 (no breakouts) | +15.5% | -1.6% | -27.6% | -1.7% |
| Current, buys only when NIFTY > 50-day EMA | +30.4% | -1.3% | -14.5% | +5.9% |
| Current, buys only when NIFTY > 200-day EMA | +16.3% | -0.3% | -20.3% | +5.2% |
| Current, 40-session holding limit | +50.2% | +1.0% | -18.9% | +8.5% |
| Pullback buyer | +21.0% | +4.2% | -3.4% | -1.8% |
| Momentum rotation (cash when NIFTY < 200-day EMA) | +47.0% | +32.5% | +22.9% | +1.9% |
| Momentum rotation (always invested) | +66.2% | +30.6% | +12.0% | +20.0% |
| NIFTY 50 | +20.4% | +8.8% | +10.5% | -1.5% |

Current rules, every signal, by rule: **R1** -0.86% a trade, 24% wins, 120 trades; **R2** +0.29% a trade, 34% wins, 892 trades; **R3** +0.41% a trade, 32% wins, 1540 trades

## NIFTY 500, liquid stocks only (486 stocks, 2023-01-04 to 2026-12-18)

NIFTY 50 over the same days: +42.6% (+9.5% a year), biggest drop 15.8%. By year: 2023 +20.4%, 2024 +8.8%, 2025 +10.5%, 2026 -1.5%

| Strategy | Account return | A year | Biggest drop | Trades | Win rate | Every signal: avg / trade | Profit factor |
|---|---|---|---|---|---|---|---|
| Current rules (R1+R2+R3) | -7.1% | -1.9% | 46.2% | 916 | 32% | 0.39% on 9855 | 1.14 |
| R1 reversal only | -7.3% | -1.9% | 35.9% | 347 | 28% | -0.54% on 421 | 0.83 |
| R2 breakout only | +16.3% | +3.9% | 37.7% | 781 | 36% | 0.44% on 5386 | 1.14 |
| R3 trend only | -37.0% | -11.2% | 57.8% | 928 | 31% | 0.46% on 7352 | 1.17 |
| R1 + R3 (no breakouts) | -38.9% | -11.9% | 63.5% | 958 | 31% | 0.41% on 7721 | 1.15 |
| Current, buys only when NIFTY > 50-day EMA | +14.2% | +3.5% | 22.6% | 626 | 37% | 0.58% on 7440 | 1.21 |
| Current, buys only when NIFTY > 200-day EMA | -7.1% | -1.9% | 38.4% | 720 | 33% | 0.57% on 8036 | 1.21 |
| Current, 40-session holding limit | -10.9% | -2.9% | 56.9% | 790 | 29% | 0.62% on 9182 | 1.22 |
| Pullback buyer | +20.1% | +4.8% | 28.3% | 2275 | 61% | 0.33% on 10159 | 1.23 |
| Momentum rotation (cash when NIFTY < 200-day EMA) | +127.2% | +23.4% | 32.8% | 232 |  |  |  |
| Momentum rotation (always invested) | +196.4% | +32.1% | 46.8% | 226 |  |  |  |

By year (account return):

| Strategy | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|
| Current rules (R1+R2+R3) | +24.0% | +11.8% | -18.5% | -17.8% |
| R1 reversal only | +10.5% | +6.8% | -15.9% | -6.5% |
| R2 breakout only | +40.4% | +13.2% | -18.0% | -10.8% |
| R3 trend only | +21.1% | -11.7% | -25.8% | -20.5% |
| R1 + R3 (no breakouts) | +14.6% | -3.5% | -20.3% | -30.8% |
| Current, buys only when NIFTY > 50-day EMA | +21.2% | -0.5% | -9.9% | +5.1% |
| Current, buys only when NIFTY > 200-day EMA | +19.6% | +11.3% | -27.4% | -3.9% |
| Current, 40-session holding limit | +27.6% | +25.2% | -27.7% | -22.9% |
| Pullback buyer | +27.4% | +3.3% | -10.5% | +2.0% |
| Momentum rotation (cash when NIFTY < 200-day EMA) | +87.7% | -0.3% | +6.5% | +14.0% |
| Momentum rotation (always invested) | +108.0% | +2.5% | -14.9% | +63.4% |
| NIFTY 50 | +20.4% | +8.8% | +10.5% | -1.5% |

Current rules, every signal, by rule: **R1** -0.52% a trade, 28% wins, 407 trades; **R2** +0.37% a trade, 36% wins, 3805 trades; **R3** +0.47% a trade, 33% wins, 5643 trades


Paper test on past prices only. Not investment advice.
