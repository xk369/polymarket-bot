import json

class DecisionEngine:
    def __init__(self, strategy_path="data/strategy.json"):
        self.strategy_path = strategy_path
        self.strategy = self._load_strategy()

    def _load_strategy(self) -> dict:
        try:
            with open(self.strategy_path, "r") as f:
                return json.load(f)
        except:
            return {
                "base_bet": 3,
                "max_bet": 10,
                "min_confidence": 0.68,
                "signal_weights": {
                    "momentum_60s": 1.0,
                    "rsi": 0.8,
                    "copy_trading": 2.5
                }
            }

    def reload_strategy(self):
        self.strategy = self._load_strategy()

    def decide(self, market: dict, momentum: dict,
                trader_signals: list, seconds_to_close: float,
                daily_pnl: float) -> dict | None:

        # --- Жёсткие фильтры ---
        if seconds_to_close < 90:
            return None

        if seconds_to_close > 270:
            return None

        max_daily_loss = self.strategy.get("max_daily_loss", 20)
        if daily_pnl <= -max_daily_loss:
            print(f"🛑 Дневной стоп-лосс достигнут: ${daily_pnl:.2f}")
            return None

        # --- Собираем сигналы ---
        signals = []
        weights = self.strategy.get("signal_weights", {})

        # Сигнал 1: Momentum 60 сек
        w_momentum = weights.get("momentum_60s", 1.0)
        if momentum["direction"] == "up":
            signals.append(("YES", abs(momentum["change_pct"]) * 10 * w_momentum))
        elif momentum["direction"] == "down":
            signals.append(("NO", abs(momentum["change_pct"]) * 10 * w_momentum))

        # Сигнал 2: RSI
        w_rsi = weights.get("rsi", 0.8)
        if momentum["rsi"] > 72:
            signals.append(("NO", 15 * w_rsi))
        elif momentum["rsi"] < 28:
            signals.append(("YES", 15 * w_rsi))

        # Сигнал 3: Copy-trading (самый весомый)
        w_copy = weights.get("copy_trading", 2.5)
        for sig in trader_signals:
            weight = 20 * sig.get("trader_win_rate", 0.5) * w_copy
            signals.append((sig["side"], weight))

        if not signals:
            return None

        # --- Считаем перевес ---
        yes_score = sum(w for side, w in signals if side == "YES")
        no_score  = sum(w for side, w in signals if side == "NO")
        total = yes_score + no_score

        if total == 0:
            return None

        best_side  = "YES" if yes_score > no_score else "NO"
        confidence = max(yes_score, no_score) / total

        min_conf = self.strategy.get("min_confidence", 0.68)
        if confidence < min_conf:
            return None

        # --- Размер ставки (консервативный Kelly) ---
        base_size = self.strategy.get("base_bet", 3)
        max_size  = self.strategy.get("max_bet", 10)
        size = base_size * (1 + (confidence - 0.68) * 5)
        size = min(size, max_size)
        size = max(size, 1.0)

        # Если решение совпало с copy-сигналом, уменьшаем ставку на 20%
        aligned_copy = [
            s for s in trader_signals
            if s.get("side") == best_side and s.get("address")
        ]
        copied_from = None
        if aligned_copy:
            best_copy = max(aligned_copy, key=lambda x: x.get("trader_win_rate", 0))
            copied_from = best_copy.get("address")
            size *= 0.8

        size = round(size, 2)

        price    = market["yes_price"] if best_side == "YES" else market["no_price"]
        token_id = market["token_id_yes"] if best_side == "YES" else market["token_id_no"]

        return {
            "token_id": token_id,
            "side": best_side,
            "price": price,
            "size": size,
            "confidence": round(confidence, 3),
            "signals": signals,
            "market_id": market["id"],
            "market_title": market["title"],
            "seconds_to_close": int(seconds_to_close),
            "copied_from": copied_from
        }
