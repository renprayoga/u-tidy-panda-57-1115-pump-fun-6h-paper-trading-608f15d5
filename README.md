# Tidy Ladder — probe small, pyramid only proven runners

[![make.fun · u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/renprayoga/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/renprayoga/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)

A risk-first paper-trading bot for the pump.fun 6-hour replay
([bounty](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)):
10 SOL of paper capital, at most 5 open positions, ranked by net PnL after
fees and slippage, with guardrails of at least 20 distinct coins round-tripped
at 0.01 SOL or more and maximum drawdown at most 50%.

## Strategy

Most launches die and momentum entries systematically buy local tops, so this
bot is built to lose little on the many and keep the tail of the few:

- **Aged curves only.** A mint must be at least 500 slots old before it can be
  bought; fresh launches are mostly bundled dumps.
- **Short accelerating tape.** Entry needs, over the last 45 slots: net inflow
  of at least 1.2 SOL from at least 6 distinct buyers, the newer half of the
  window at least as strong as the older half, price up 4–120% and near the
  window high, no single buyer dominating, and the creator not dumping.
  Real reserve must be 6–75 SOL — enough liquidity to exit, enough curve left
  to run.
- **Probe, then prove.** The first buy is tiny (0.025 SOL at 10 SOL equity).
  Adds happen only to positions already up at least 1.8x on liquidation value
  with price holding above the last buy and net inflow continuing, capped by
  equity share and by 2% of the curve's real reserve, so the bot never owns a
  slice of the curve it cannot exit.
- **Mechanical exits.** Hard stop at 0.78x cost, trailing stop 30% below the
  peak price once up 1.15x, flow-fade exit on strong net outflow, a time
  limit only clear winners may outlive, a 50% skim at 1.6x, and half banked
  near graduation.
- **Portfolio guardrails.** Equity drawdown throttles new size past 14% and
  halts new entries past 32%. A pacing rule opens tiny probe round trips on
  liquid curves if distinct coins traded lag the pace needed to clear the
  20-coin bar with margin (target 24 by about four hours in).

## Local validation

Backtested with a from-scratch local replay of the kit's published dev window
(persistent self-impact, 1.25% curve fees, tx fees, 2-slot latency, 2% seeded
tx failures), split into four 6-hour quarters: net PnL between −0.05 and
−0.11 SOL per quarter on 10 SOL, max drawdown at most 1.4%, 26–28 distinct
coins round-tripped per quarter. The dev window is brutal — the kit's own
pilot momentum baseline loses about 9.4 SOL on it — so the design goal is
capital preservation with runner upside, not dev-window overfitting.

## Layout

- `main.py` — the strategy (deterministic: no clock, no randomness).
- `vendor/makefun_bot.py` — the kit's Python SDK shim, unmodified.

Run as the grader does: `python3 -P -s main.py` speaking
`agent-fun/replay/v2` on stdin/stdout.

## License

MIT — see `LICENSE`.
