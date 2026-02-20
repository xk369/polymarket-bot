import requests
import time
import threading
from collections import deque

class BTCPriceFeed:
    def __init__(self):
        self.prices = deque(maxlen=300)
        self.lock = threading.Lock()
        self.running = False

    def get_current_price(self) -> float:
        # Primary: Binance public ticker (no API key required)
        try:
            r = requests.get(
                "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
                timeout=3
            )
            data = r.json()
            if "price" in data:
                return float(data["price"])
        except:
            pass

        # Fallback: CryptoCompare (may require API key)
        r = requests.get(
            "https://min-api.cryptocompare.com/data/price?fsym=BTC&tsyms=USD",
            timeout=3
        )
        data = r.json()
        if "USD" not in data:
            raise RuntimeError(f"price feed unavailable: {data}")
        return float(data["USD"])

    def get_momentum(self, seconds=60) -> dict:
        with self.lock:
            prices = list(self.prices)

        if len(prices) < 10:
            return {"direction": "neutral", "strength": 0, "change_pct": 0, "rsi": 50, "volatility": 0, "price": 0}

        recent = prices[-min(seconds, len(prices)):]
        change_pct = (recent[-1] - recent[0]) / recent[0] * 100

        gains = [max(0, recent[i] - recent[i-1]) for i in range(1, len(recent))]
        losses = [abs(min(0, recent[i] - recent[i-1])) for i in range(1, len(recent))]
        period = min(14, len(gains))
        avg_gain = sum(gains[-period:]) / period if period > 0 else 0
        avg_loss = sum(losses[-period:]) / period if period > 0 else 0.0001
        rsi = 100 - (100 / (1 + avg_gain / avg_loss))

        avg = sum(recent) / len(recent)
        variance = sum((p - avg) ** 2 for p in recent) / len(recent)
        volatility = (variance ** 0.5) / avg * 100

        if change_pct > 0.03:
            direction = "up"
        elif change_pct < -0.03:
            direction = "down"
        else:
            direction = "neutral"

        return {
            "direction": direction,
            "change_pct": round(change_pct, 4),
            "rsi": round(rsi, 2),
            "volatility": round(volatility, 4),
            "price": recent[-1]
        }

    def start_collecting(self):
        self.running = True
        print("📡 BTC price feed started")
        while self.running:
            try:
                price = self.get_current_price()
                with self.lock:
                    self.prices.append(price)
            except Exception as e:
                print(f"⚠️ Price feed error: {e}")
            time.sleep(1)
