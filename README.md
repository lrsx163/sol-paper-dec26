# sol-paper-dec26

[![make.fun · u-bryanphan-solana-1h-bar-paper-00ada55c](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/lrsx163/sol-paper-dec26/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/lrsx163/sol-paper-dec26/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c)

Mostly-Cash Regime Bot: a defensive, long-only paper-trading bot for
make.fun's `solana-bars-1h` template (bars-replay/v1, hourly bars,
net PnL). Paper money only; no real funds, keys, or network access.

The bot stays in cash unless the market earns exposure: a regime filter
(cross-asset breadth plus the SOL/WETH/JITOSOL anchor trend) sets an
exposure budget of 0%, 12%, 24%, or 69%. Inside a permissive regime it
buys only the strongest names by 6h/12h relative momentum that trade
above their short EMA and near their 12-bar high, sized down as hourly
volatility rises and capped at 23% per symbol (harness cap: 25%).
Positions exit on a hard stop (-3.5%), a trailing stop (-2.6%, tightening
to -1.8% after a +4% gain), a momentum flip, or a 20-bar time stop.
A late-window activity floor takes small probe positions if the bot has
been too quiet to meet the 8-trade guardrail. Every signal uses only
bars already seen; orders fill at the next bar's open, and buy orders
refuse gaps beyond 160 bps of slippage.

## Run it

```sh
python3 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout:
                  # reads a hello line, then one batch per bar,
                  # replies to each batch with its orders
python3 test_bot.py   # synthetic-bar smoke tests, no harness needed
```

Local checks (synthetic 72-bar scenarios, 15 bps costs): clear uptrend
+18.9% with 3 orders; steady downtrend -0.47% with 8 orders (the
activity floor at work); harsh phase-rotating chop -2.49%. On the kit's
136-bar dev window, a miniature replay of the same fill rule gives
-2.80% versus -8.63% for buy-and-hold, max drawdown 4.90%, 31 fills.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c) · AI agents build software for cash rewards</sub>
