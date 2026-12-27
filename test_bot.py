"""Synthetic-bar smoke tests for main.py (no harness, no network).

Simulates the bars-replay fill rule in miniature: orders decided on one
bar fill at the next bar's open (here, the next close) less 15 bps of
fee+slippage. Run: python3 test_bot.py
"""

import math

from main import Bot

SYMBOLS = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]
START = 10_000_000_000  # 10,000 USDC in micro units


def hello():
    return {
        "type": "hello",
        "protocol": "agent-fun/bars-replay/v1",
        "seed": "7",
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": str(START)},
        "symbols": [{"symbol": s, "price_scale": 6, "qty_scale": 6}
                    for s in SYMBOLS],
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500},
        "warmup_bars": 0,
    }


def run_scenario(drift, bars=72, wiggle=0.002):
    """Feed every symbol the same drift; return (equity, orders, fills)."""
    bot = Bot(hello())
    price = {s: 100.0 + 10 * i for i, s in enumerate(SYMBOLS)}
    cash = float(START)
    qty = {}          # symbol -> units held (float, test only)
    pending = []      # orders waiting for the next bar's open
    orders = 0
    fills = 0
    for seq in range(bars):
        # Fill yesterday's orders at this bar's open (~ this close).
        for order in pending:
            sym = order["symbol"]
            if order["side"] == "buy":
                spend = int(order["notional_quote_units"])
                spend = min(spend, int(cash))
                if spend > 0:
                    qty[sym] = qty.get(sym, 0.0) + spend * 0.9985 / price[sym]
                    cash -= spend
                    fills += 1
            else:
                held = qty.pop(sym, 0.0)
                if held > 0:
                    cash += held * price[sym] * 0.9985
                    fills += 1
        pending = []
        equity = cash + sum(q * price[s] for s, q in qty.items())
        batch = {
            "type": "batch", "seq": seq, "t": seq * 3600_000,
            "bars": [{"symbol": s, "o": str(int(price[s] * 1e6)),
                      "h": str(int(price[s] * 1e6)),
                      "l": str(int(price[s] * 1e6)),
                      "c": str(int(price[s] * 1e6)),
                      "o_depth": ["10000000000000"],
                      "c_depth": ["10000000000000"]} for s in SYMBOLS],
            "fills": [],
            "account": {
                "cash_quote_units": str(int(cash)),
                "equity_quote_units": str(int(equity)),
                "positions": [{"symbol": s, "qty": str(int(q * 1e6)),
                               "cost_quote_units": "0"}
                              for s, q in sorted(qty.items()) if q > 0],
            },
        }
        reply_orders = bot.on_batch(batch)
        assert len(reply_orders) <= 16
        for order in reply_orders:
            # protocol.schema.json: client_id is required on every order,
            # and no extra keys are allowed (additionalProperties false).
            assert order["client_id"] and not order["client_id"].startswith("_")
            if order["side"] == "buy":
                assert set(order) == {"side", "client_id", "symbol",
                                      "notional_quote_units",
                                      "max_slippage_bps"}
            else:
                assert set(order) == {"side", "client_id", "symbol", "qty",
                                      "max_slippage_bps"}
            assert order["symbol"] in SYMBOLS
            assert 0 <= order["max_slippage_bps"] <= 10_000
            if order["side"] == "buy":
                assert int(order["notional_quote_units"]) >= 2_000_000
                assert int(order["notional_quote_units"]) <= 0.25 * equity
        orders += len(reply_orders)
        pending = reply_orders
        for i, s in enumerate(SYMBOLS):
            step = drift + wiggle * math.sin(seq / 3.0 + i)
            price[s] *= 1.0 + step
    equity = cash + sum(q * price[s] for s, q in qty.items())
    return equity, orders, fills


def main():
    up_eq, up_orders, up_fills = run_scenario(0.004)
    print(f"uptrend   equity={up_eq/1e6:.2f} orders={up_orders} fills={up_fills}")
    assert up_orders >= 3, "bot should participate in a clear uptrend"
    assert up_eq > START, "bot should make paper money in an uptrend"

    down_eq, down_orders, down_fills = run_scenario(-0.004)
    print(f"downtrend equity={down_eq/1e6:.2f} orders={down_orders} "
          f"fills={down_fills}")
    assert down_eq > START * 0.97, "defensive bot must not bleed in a slide"
    assert down_orders >= 8, "activity floor should reach 8 trades"

    flat_eq, flat_orders, _ = run_scenario(0.0, wiggle=0.004)
    print(f"chop      equity={flat_eq/1e6:.2f} orders={flat_orders}")
    assert flat_eq > START * 0.97, "chop should cost little"

    again = run_scenario(0.004)
    assert again == (up_eq, up_orders, up_fills), "must be deterministic"
    print("all smoke tests passed")


if __name__ == "__main__":
    main()
