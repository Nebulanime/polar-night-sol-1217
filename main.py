"""Polar Night SOL Hourly Sprint trading bot.

Deterministic bars-replay strategy: dip reversals in range markets and momentum
continuation in broad uptrends, with a hard drawdown guard and a late-window
trade-count fallback. No clock, randomness, network, or filesystem use.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402


VOL_PCT = {
    "FARTCOIN": 1.09,
    "JITOSOL": 0.64,
    "POPCAT": 1.00,
    "RAY": 0.98,
    "SOL": 0.64,
    "WETH": 0.55,
    "WIF": 0.94,
}
DEFAULT_VOL = 0.85
UNIVERSE = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]

FEE_BPS = 10
DIP_SLIP_BPS = 1000
TREND_SLIP_BPS = 300
SELL_SLIP_BPS = 800


class Strategy:
    def __init__(self):
        self.symbols = list(UNIVERSE)
        self.hist = {}
        self.meta = {}
        self.pending = {}
        self.cooldown = {}
        self.filled = 0
        self.sells = 0
        self.peak_equity = 0.0
        self.quote_scale = 6
        self.min_buy = 50 * 10**6
        self.max_positions = 10
        self.max_orders = 16
        self.weight_cap = 0.245

    def on_hello(self, state):
        present = {row["symbol"] for row in state.hello["symbols"]}
        ordered = [sym for sym in UNIVERSE if sym in present]
        ordered.extend(sorted(present - set(ordered)))
        self.symbols = ordered
        self.hist = {sym: [] for sym in ordered}
        self.meta = {}
        self.pending = {}
        self.cooldown = {}
        self.filled = 0
        self.sells = 0
        self.peak_equity = float(state.equity)
        self.quote_scale = int(state.hello["capital"].get("quote_scale", 6))
        caps = state.hello.get("caps", {})
        self.max_positions = min(10, int(caps.get("max_open_positions", caps.get("max_positions", 10))))
        self.max_orders = min(16, int(caps.get("max_orders_per_bar", 16)))
        weight_cap_bps = int(caps.get("max_weight_bps", 2450) or 0) or 2450
        cap_fraction = weight_cap_bps / 10000.0
        self.weight_cap = cap_fraction * 0.99 if cap_fraction < 0.245 else 0.245
        cap_min = float(caps.get("min_notional_quote_units", 0))
        self.min_buy = max(50.0 * (10**self.quote_scale), cap_min)

    def on_batch(self, state, batch):
        self._record(state, batch)
        self._reconcile(state, batch)
        self.peak_equity = max(self.peak_equity, float(state.equity))
        if state.warming_up:
            return []
        trade_seq = state.seq - state.warmup_bars
        self._sync_meta(state, trade_seq)
        return self._decide(state, trade_seq)

    # ------------------------------------------------------------------ bookkeeping
    def _record(self, state, batch):
        for bar in batch.get("bars", []):
            sym = bar.get("symbol")
            if sym not in self.hist:
                self.hist[sym] = []
            self.hist[sym].append(int(bar["c"]))

    def _reconcile(self, state, batch):
        for fill in batch.get("fills", []):
            if not isinstance(fill, dict):
                continue
            cid = fill.get("client_id") or fill.get("id")
            intent = self.pending.get(cid)
            if intent is None:
                continue
            status = fill.get("status")
            if status is not None and status not in ("filled", "ok", "success", "partial", "partially_filled"):
                continue
            if intent["side"] == "buy":
                self.filled += 1
                sym = intent["symbol"]
                current = self._close(state, sym)
                if sym in self.meta:
                    self.meta[sym]["kind"] = intent["kind"]
                elif sym in state.positions:
                    self.meta[sym] = {
                        "kind": intent["kind"],
                        "entry_seq": intent["trade_seq"],
                        "peak": current,
                        "entry_price": self._entry_price(state, sym, state.positions[sym]),
                    }
            else:
                self.sells += 1
        self.pending.clear()

    def _sync_meta(self, state, trade_seq):
        for sym, holding in state.positions.items():
            current = self._close(state, sym)
            if sym not in self.meta:
                self.meta[sym] = {
                    "kind": "trend",
                    "entry_seq": trade_seq,
                    "peak": current,
                    "entry_price": self._entry_price(state, sym, holding),
                }
            else:
                self.meta[sym]["peak"] = max(self.meta[sym].get("peak", current), current)
        for sym in list(self.meta):
            if sym not in state.positions:
                del self.meta[sym]

    def _entry_price(self, state, sym, holding):
        if not holding.qty:
            return 0.0
        row = state.symbols[sym]
        return (holding.cost / (10.0**self.quote_scale)) / (
            holding.qty / (10.0 ** row["qty_scale"])
        )

    def _close(self, state, sym):
        raw = state.close(sym)
        if raw is None:
            return 0.0
        row = state.symbols.get(sym)
        scale = row["price_scale"] if row else 0
        return raw / (10.0**scale)

    def _return(self, sym, bars):
        hist = self.hist.get(sym, ())
        if len(hist) <= bars or hist[-1 - bars] <= 0:
            return None
        return hist[-1] / hist[-1 - bars] - 1.0

    def _mean(self, sym, bars):
        hist = self.hist.get(sym, ())
        if len(hist) < bars:
            return None
        chunk = hist[-bars:]
        return sum(chunk) / float(bars)

    def _basket(self, state):
        rets = []
        for sym in self.symbols:
            value = self._return(sym, 24)
            if value is not None:
                rets.append(value)
        if not rets:
            return None, 0
        rets.sort()
        n = len(rets)
        median = rets[n // 2] if n % 2 else (rets[n // 2 - 1] + rets[n // 2]) / 2.0
        breadth = sum(1 for value in rets if value > 0)
        return median, breadth

    def _vol(self, sym):
        return VOL_PCT.get(sym, DEFAULT_VOL) / 100.0

    # ------------------------------------------------------------------ decisions
    def _decide(self, state, trade_seq):
        orders = []
        orders.extend(self._sell_orders(state, trade_seq))
        dd = 0.0 if self.peak_equity <= 0 else max(0.0, 1.0 - state.equity / self.peak_equity)
        if dd <= 0.11:
            orders.extend(self._buy_orders(state, trade_seq, len(orders), dd))
        return orders[: self.max_orders]

    def _sell_orders(self, state, trade_seq):
        orders = []
        median, _breadth = self._basket(state)
        for sym in sorted(state.positions):
            holding = state.positions[sym]
            if holding.qty <= 0:
                continue
            value = state.value(sym, holding.qty)
            ret = value / holding.cost - 1.0 if holding.cost > 0 else 0.0
            meta = self.meta.get(sym, {})
            kind = meta.get("kind", "trend")
            entry_seq = meta.get("entry_seq", trade_seq)
            close = self._close(state, sym)
            peak = max(meta.get("peak", close), close)
            reason = None
            if ret <= -0.055:
                reason = "stop"
            elif kind == "dip" and ret >= 0.035:
                reason = "dip_tp"
            elif kind == "dip" and trade_seq - entry_seq >= 24:
                reason = "dip_time"
            elif kind == "trend" and ret >= 0.07:
                reason = "trend_tp"
            elif kind == "trend" and trade_seq - entry_seq >= 60:
                reason = "trend_time"
            elif kind == "trend" and median is not None and median < -0.02:
                reason = "trend_basket"
            elif ret >= 0.015 and peak > 0 and close < peak * (1.0 - 0.035):
                reason = "trail"
            if reason is None:
                continue
            cid = state.client_id()
            orders.append(
                {
                    "side": "sell",
                    "client_id": cid,
                    "symbol": sym,
                    "qty": holding.qty,
                    "max_slippage_bps": SELL_SLIP_BPS,
                }
            )
            self.cooldown[sym] = trade_seq
            self.pending[cid] = {"side": "sell", "symbol": sym, "trade_seq": trade_seq}
            if len(orders) >= self.max_orders:
                break
        return orders

    def _candidates(self, state, trade_seq):
        median, breadth = self._basket(state)
        regime = median is not None and median > 0.03 and breadth >= 5
        best = {}
        for sym in self.symbols:
            vol = self._vol(sym)
            held = sym in state.positions
            ret8 = self._return(sym, 8)
            if ret8 is not None and ret8 <= -3.0 * vol:
                if not held:
                    score = 10.0 + (-ret8) / vol
                    best[sym] = {"score": score, "target": 0.23, "kind": "dip", "slip": DIP_SLIP_BPS}
                elif self.meta.get(sym, {}).get("kind") == "trend":
                    score = 10.0 + (-ret8) / vol
                    best[sym] = {"score": score, "target": 0.23, "kind": "dip", "slip": DIP_SLIP_BPS}
            if held or not regime:
                continue
            mom24 = self._return(sym, 24)
            mean24 = self._mean(sym, 24)
            close = self.hist.get(sym, [])
            if mom24 is None or mean24 is None or not close:
                continue
            if mom24 >= 3.0 * vol and close[-1] > mean24:
                score = 5.0 + mom24 / vol
                prior = best.get(sym)
                if prior is None or score > prior["score"]:
                    best[sym] = {"score": score, "target": 0.20, "kind": "trend", "slip": TREND_SLIP_BPS}

        candidates = []
        for sym, info in best.items():
            item = dict(info)
            item["symbol"] = sym
            candidates.append(item)

        trades = self.filled + self.sells
        if trade_seq >= 44 and trades < 8:
            allow_short_hist = state.seq >= 58
            held = set(state.positions)
            pool = []
            for sym in self.symbols:
                if sym in held or sym in best or sym in self.cooldown and trade_seq - self.cooldown[sym] < 3:
                    continue
                hist = self.hist.get(sym, ())
                if len(hist) >= 13:
                    mom12 = self._return(sym, 12)
                elif allow_short_hist:
                    mom12 = None
                else:
                    continue
                if mom12 is not None and mom12 <= 0:
                    continue
                pool.append((sym, mom12))
            pool.sort(key=lambda item: (-(item[1] if item[1] is not None else 0.0), item[0]))
            need = min(3, max(0, 8 - trades - len(candidates)))
            for sym, mom12 in pool[:need]:
                vol = self._vol(sym)
                score = 100.0 + (mom12 or 0.0) / vol
                candidates.append(
                    {
                        "symbol": sym,
                        "score": score,
                        "target": 0.12,
                        "kind": "trend",
                        "slip": TREND_SLIP_BPS,
                    }
                )
        candidates.sort(key=lambda item: (-item["score"], item["symbol"]))
        return candidates

    def _buy_orders(self, state, trade_seq, already, dd):
        factor = 0.5 if dd > 0.07 else 1.0
        equity = float(state.equity)
        cash = float(state.cash)
        active = {sym for sym in state.positions if sym not in self.pending}
        sell_syms = {intent["symbol"] for intent in self.pending.values() if intent["side"] == "sell"}
        active -= sell_syms
        slots = max(0, self.max_positions - len(active))
        exposure_left = min(cash * 0.98, max(0.0, equity * 0.95 - (equity - cash)))
        if exposure_left <= 0:
            return []
        orders = []
        used = already
        for candidate in self._candidates(state, trade_seq):
            if used >= self.max_orders:
                break
            sym = candidate["symbol"]
            held = sym in state.positions
            if not held and slots <= 0:
                continue
            if trade_seq - self.cooldown.get(sym, -10**9) < 3:
                continue
            held_value = state.value(sym, state.positions[sym].qty) if held else 0.0
            target = candidate["target"] * factor * equity
            desired = target - held_value
            if desired <= 0:
                continue
            room = min(
                desired,
                equity * self.weight_cap - held_value,
                exposure_left,
                cash * 0.98,
            )
            if room < self.min_buy:
                continue
            amount = int(room)
            if amount <= 0:
                continue
            cid = state.client_id()
            orders.append(
                {
                    "side": "buy",
                    "client_id": cid,
                    "symbol": sym,
                    "notional_quote_units": amount,
                    "max_slippage_bps": candidate["slip"],
                }
            )
            self.pending[cid] = {
                "side": "buy",
                "symbol": sym,
                "kind": candidate["kind"],
                "trade_seq": trade_seq,
            }
            exposure_left -= amount
            used += 1
            if not held:
                slots -= 1
        return orders


STRATEGY = Strategy()


def on_hello(state):
    STRATEGY.on_hello(state)


def on_batch(state, batch):
    return STRATEGY.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
