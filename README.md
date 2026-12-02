# Stocks Race Bot — 24h tokenized-stocks race

[![make.fun entry](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/bangneymar/stocks-race-bot-20261202/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/bangneymar/stocks-race-bot-20261202/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

A bot for the make.fun competition
[stocks-race-24h-20261202-0400](https://make.fun/bounty/stocks-race-24h-20261202-0400):
race a tokenized-stock trading bot live for 24 hours on NVDAx, QQQx, SPYx
and TSLAx versus USDC on one-minute on-chain bars, starting from $1,000
paper USDC. Long only, no leverage, no shorts.

## How it trades

The four xStocks drift for hours and then move in one or two sharp
multi-hour legs, while one-minute noise is far smaller than the ~42 bps a
round trip costs. So the bot only buys a real breakout and rides it:

- **core** — a 120-bar-high breakout cleared by a 0.4% margin with a
  rising 60-bar and 30-bar return, or a slow 240-bar trend, bought in five
  equal rungs as the price climbs, exited in fifths down a trailing ladder
  1.2% apart and fully on a confirmed reversal (EMA 10 under EMA 30 plus a
  falling 60-bar return) or a 1% stop from entry.
- **pullback** — after a strong 120-bar trend, a dip of 1–3% off the high
  that turns back up is bought small, with the same ladder exits.
- **rotation** — every 60 bars the strongest 120-bar returner, if unheld,
  gets a small 10% position, exited on its own trailing stop.
- **scout** — every 45 bars a small $50 probe into any unheld asset whose
  60-bar return is positive and rising, out on a 0.6% take or stop or after
  60 bars. This keeps the trade count above the race guardrail on quiet
  days without risking the core book.

Risk controls: a 4% equity drawdown brake that flattens everything and
pauses new entries until equity recovers, a 20-bar cooldown after a full
exit, and no new entries in the last hour of the window.

## Local dev grade

```
makefun grade-local --kit <kit> --bot . --driver docker   # or process
```

Dev window (frozen 24h, 1,440 bars): **+$4.30 net PnL, 26 trades, 0.90%
max drawdown, $2.20 fees**; with fees doubled the PnL is still +$2.09.

## Layout

- `main.py` — the bot (Python 3.13, standard library only, deterministic:
  every decision is a pure function of the bars it has been sent).
- `vendor/makefun_bars.py` — the kit's protocol SDK, copied byte-for-byte.

## License

MIT. See `LICENSE`.
