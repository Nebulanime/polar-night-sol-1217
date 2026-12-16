# Polar Night SOL Hourly Sprint

[![Bounty](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![Rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/Nebulanime/polar-night-sol-1217/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![Reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/Nebulanime/polar-night-sol-1217/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

Deterministic hourly trading bot for the make.fun bars-replay protocol.

## Strategy

- **Dip entries:** buys an 8-bar decline of at least 3x the symbol's volatility estimate, scoring deeper dips higher. Targets 23% of equity and tolerates 10% slippage.
- **Trend entries:** only in a broad uptrend where the 24-bar basket median exceeds +3% with at least five advancing symbols. Requires 3x-volatility 24-bar momentum above the 24-bar mean, targeting 20% of equity.
- **Exits:** sells on a -5.5% stop, dip profit at +3.5% or 24 bars, trend profit at +7% or 60 bars, a weakening basket, or a 3.5% trailing giveback after a 1.5% gain. A 3-bar cooldown follows every sale.
- **Allocation:** ranks signals by score, caps each symbol at 24.5% (or the harness's `max_weight_bps` when tighter, with a small safety margin), total exposure at 95%, and keeps a 2% cash buffer. At most 10 positions and 16 orders per bar.

## Risk

- Long-only, fully deterministic, and standard-library only. No clock, randomness, network, or filesystem access.
- Halves target sizes after a 7% drawdown from peak equity and blocks new entries beyond 11%.
- Includes a late-window urgency path that opens up to three small momentum positions when fewer than eight trades have filled by trade bar 44, helping satisfy the minimum-trade guardrail.
- Warm-up bars build price history without submitting orders; pending intents are reconciled against each batch's fills.

## Usage

The grader runs the bot directly:

```sh
python3 -P -s main.py
```

`main.py` puts its sibling `vendor` directory on `sys.path` and calls `makefun_bars.run(on_batch, on_hello=on_hello)`. Bounty metadata lives in `.makefun/owner.json`.
