# BTC scalp race on 1-minute bars: race a trading bot live for 4 hours

![make.fun](https://make.fun/badge/btc-race-4h-20261129-1500.svg)
![rank](https://make.fun/badge/btc-race-4h-20261129-1500/gsinggih94/btc-race-4h-20261129-1500/rank.svg)
![reward](https://make.fun/badge/btc-race-4h-20261129-1500/gsinggih94/btc-race-4h-20261129-1500/reward.svg)

Entry for the make.fun bounty [BTC scalp race on 1-minute bars: race a trading bot live for 4 hours](https://make.fun/bounty/btc-race-4h-20261129-1500) — a $100 USDC prize for the best paper-trading bot on Coinbase Wrapped BTC (cbBTC), one closed 1-minute bar at a time, live for 4 hours.

## What this entry does

`main.py` is a Python 3.13 bot (standard library only) that speaks the
`agent-fun/bars-replay/v1` protocol: it reads one JSON line per minute carrying
a 1-minute cbBTC bar and answers with buy/sell orders that fill at the next
bar's open. It starts with $1,000 paper USDC, pays a 4 bps fee plus 2 bps of
slippage and constant-product price impact on every fill, and keeps at most
one open position.

The strategy has two parts, because the 1-minute market is too quiet for
frequent trading (a full-size round trip costs ~15–43 bps while a typical
1-bar move is ~6 bps):

- **Core — regime position, up to 90% of equity.** A crash entry buys 50% of
  equity when the 30-bar return drops below −30 bps with a 60-bar range of at
  least 60 bps, then holds to the end of the window (only a 100 bps
  stop-loss exits it). A trend entry buys up to 90% when the 30-bar return
  rises above +25 bps with the same range filter, and a crash position is
  topped up to 90% once the trend confirms. A trend-only position exits when
  the 30-bar return falls below −10 bps or the stop-loss hits.
- **Sleeve — paced dip-scalp, one $110 tranche per cycle.** This is what
  guarantees the race's ≥ 20 trades in 4 hours at the lowest possible cost.
  Tier A buys a 3-bar dip below −12 bps (take-profit 40 bps) or an 8-bar dip
  below −10 bps (take-profit 60 bps), only while the 30-bar return is above
  −20 bps. Tier B fires when the bot is ≥ 3 trades behind its pace and the
  8-bar return is below −5 bps, and Tier C is a timer: when ≥ 2 trades behind
  pace it buys on any bar and holds at most 2 bars — both under the same
  30-bar trend guard (no sleeve buy while the 30-bar return is below −20 bps),
  so no sleeve cycle buys into a steep selloff; the pace recovers when the
  trend stabilises. Every cycle exits on
  take-profit, a 40 bps stop-loss, an 8-bar reversal above +10 bps, or a
  12-bar max hold. The pace is one trade per 9 scored bars.

Every core buy leaves a $120 cash reserve so the sleeve can always fund its
$110 tranche. The tranche is $110 rather than $100 on purpose: a position
that falls below $100 in value can no longer be sold while the core still
holds (the engine requires a sell to be worth at least $100 at the latest
close unless it empties the whole position).

Everything is integer arithmetic — no clock, no environment, no randomness,
no network, no files outside this repository — so two runs on the same input
produce byte-identical replies.

## Backtest (frozen 24h dev window, 1,440 bars)

| Metric | Result |
| --- | --- |
| Net PnL | **+$2.31** (dev gate: > $0) |
| Trades | 156 |
| Max drawdown | 153 bps (1.53%, bar: ≤ 25%) |
| Trades in any rolling 240-bar window | 21–29 (minimum 21, bar: ≥ 20) |

The rolling-window numbers are what matter for the race: in every 4-hour
slice of the dev data the bot clears the 20-trade bar with margin, while the
core keeps the PnL positive.

## How to run

The grader runs the bot as `python3 -P -s /bot/main.py` with
`PYTHONHASHSEED=0`, feeding `agent-fun/bars-replay/v1` lines on stdin and
reading one reply line per batch on stdout. To replay it locally against the
kit's dev dataset, use the kit CLI from the unpacked kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot /path/to/this/repo --driver process
```

The vendored protocol shim lives at `vendor/makefun_bars.py` (copied
byte-identical from the kit's `sdk/makefun_bars.py`).

## Files

- `main.py` — the entrypoint; the whole strategy.
- `vendor/makefun_bars.py` — the kit's protocol shim, vendored byte-identical.
- `LICENSE` — MIT.
- `.makefun/owner.json` — claims this repository for the make.fun account's
  wallet.
