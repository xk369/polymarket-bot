import os
import re
import requests
from datetime import datetime, timezone

GAMMA_API = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com"

class MarketScanner:
    def __init__(self):
        # Пример: TRADING_TIMEFRAMES=5m,15m
        tfs = os.getenv("TRADING_TIMEFRAMES", "15m").lower()
        self.allowed_timeframes = {x.strip() for x in tfs.split(",") if x.strip()}

    def get_open_5min_markets(self) -> list:
        """Оставили старое имя метода для совместимости с main.py."""
        try:
            params = {
                "active": "true",
                "closed": "false",
                "limit": 500,
                "tag_slug": "crypto"
            }
            r = requests.get(f"{GAMMA_API}/markets", params=params, timeout=10)
            markets = r.json()

            selected = []
            for m in markets:
                title = (m.get("question") or "").lower()
                slug = (m.get("slug") or "").lower()

                if not ("btc" in title or "bitcoin" in title or slug.startswith("btc-")):
                    continue
                if not m.get("active", False):
                    continue
                if m.get("closed", False):
                    continue

                tf_ok = True
                if self.allowed_timeframes:
                    tf_ok = any(tf in slug for tf in self.allowed_timeframes)
                if not tf_ok:
                    continue

                clob_ids = m.get("clobTokenIds")
                outcome_prices = m.get("outcomePrices")
                if not clob_ids or not outcome_prices:
                    continue

                try:
                    token_ids = clob_ids
                    if isinstance(clob_ids, str):
                        # gamma часто отдаёт строкой JSON
                        import json
                        token_ids = json.loads(clob_ids)

                    prices = outcome_prices
                    if isinstance(outcome_prices, str):
                        import json
                        prices = json.loads(outcome_prices)

                    if len(token_ids) < 2 or len(prices) < 2:
                        continue

                    yes_price = float(prices[0])
                    no_price = float(prices[1])
                    if yes_price <= 0 or no_price <= 0:
                        continue

                    selected.append({
                        "id": str(m.get("id")),
                        "condition_id": m.get("conditionId"),
                        "title": m.get("question"),
                        "end_time": m.get("endDateIso"),
                        "token_id_yes": str(token_ids[0]),
                        "token_id_no": str(token_ids[1]),
                        "yes_price": yes_price,
                        "no_price": no_price,
                        "slug": slug,
                        "source": "gamma",
                    })
                except:
                    continue

            if selected:
                return selected

            # Fallback: строим список активных рынков из потока последних trades
            # (когда gamma не возвращает нужные крипто intraday-рынки)
            r2 = requests.get(f"{DATA_API}/trades", params={"limit": 400}, timeout=8)
            if r2.status_code != 200:
                return []

            seen = set()
            fallback = []
            now_ts = datetime.now(timezone.utc).timestamp()

            for t in r2.json():
                title = (t.get("title") or "").lower()
                slug = (t.get("slug") or "").lower()
                condition_id = t.get("conditionId")
                if not condition_id or condition_id in seen:
                    continue

                if not ("btc" in title or "bitcoin" in title or slug.startswith("btc-")):
                    continue

                if self.allowed_timeframes and not any(tf in slug for tf in self.allowed_timeframes):
                    continue

                # slug вида btc-updown-15m-1771406100, где хвост = старт окна
                parts = slug.split("-")
                if not parts:
                    continue
                try:
                    start_ts = int(parts[-1])
                except:
                    continue

                # Длина окна по таймфрейму
                duration_sec = 900
                if "5m" in slug:
                    duration_sec = 300
                elif "15m" in slug:
                    duration_sec = 900

                end_ts = start_ts + duration_sec
                # Берём только ещё не закрытые
                if end_ts <= now_ts:
                    continue

                outcome = (t.get("outcome") or "").lower()
                price = float(t.get("price", 0.5) or 0.5)
                yes_price = price if outcome in {"up", "yes"} else max(0.01, min(0.99, 1 - price))
                no_price = max(0.01, min(0.99, 1 - yes_price))

                fallback.append({
                    "id": condition_id,
                    "condition_id": condition_id,
                    "title": t.get("title") or slug,
                    "end_time": datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat(),
                    # Для shadow достаточно стабильного token_id; в live нужно реальное отображение token id.
                    "token_id_yes": str(t.get("asset") or ""),
                    "token_id_no": str(t.get("asset") or ""),
                    "yes_price": yes_price,
                    "no_price": no_price,
                    "slug": slug,
                    "source": "trades_fallback",
                })
                seen.add(condition_id)

            return fallback

        except Exception as e:
            print(f"⚠️ Market scanner error: {e}")
            return []

    def seconds_until_close(self, market: dict) -> float:
        try:
            end_str = market.get("end_time", "")
            if not end_str:
                return 0
            end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            return max(0, (end - now).total_seconds())
        except:
            return 0


class TraderTracker:
    # Полный адрес ключевого трейдера (из профиля @0x1d0034134e)
    SEED_TRADERS = ["0x1d0034134e339a309700ff2d34e99fa2d48b0313"]

    def __init__(self):
        self.tracked = set(self.SEED_TRADERS)
        self.trader_stats = {}

    def resolve_trader_address(self, handle_or_address: str) -> str:
        """Преобразует short-handle (@0x1d0034134e) в полный 0x... адрес, если нужно."""
        value = (handle_or_address or "").strip().lower().replace("@", "")
        if re.fullmatch(r"0x[a-f0-9]{40}", value):
            return value

        if not value.startswith("0x"):
            return value

        # Пытаемся вытащить полный адрес из HTML профиля по префиксу
        try:
            html = requests.get(f"https://polymarket.com/@{value}", timeout=8).text
            candidates = re.findall(r"0x[a-fA-F0-9]{40}", html)
            for addr in candidates:
                if addr.lower().startswith(value):
                    return addr.lower()
        except:
            pass

        return value

    def get_recent_trades(self, address: str, limit=20) -> list:
        try:
            resolved = self.resolve_trader_address(address)
            r = requests.get(
                f"{DATA_API}/activity",
                params={"user": resolved, "limit": limit},
                timeout=5
            )
            if r.status_code == 200:
                data = r.json()
                # Если адрес был short/неполный, нормализуем tracked-множество полным адресом
                if resolved != address and data:
                    self.tracked.discard(address)
                    self.tracked.add(resolved)
                return data
            return []
        except:
            return []

    def calc_stats(self, address: str) -> dict:
        trades = self.get_recent_trades(address, limit=100)
        if not trades:
            return {"win_rate": 0, "trades_count": 0, "avg_size": 0, "consecutive_losses": 0}

        # В activity у многих записей pnl отсутствует, поэтому не считаем None/0 как луз
        pnl_known = []
        for t in trades:
            pnl = t.get("pnl")
            if pnl is None:
                continue
            try:
                pnl_known.append(float(pnl))
            except:
                continue

        wins = sum(1 for p in pnl_known if p > 0)
        total = len(pnl_known)

        consecutive_losses = 0
        for t in trades:
            pnl = t.get("pnl")
            if pnl is None:
                break
            try:
                pnl_v = float(pnl)
            except:
                break
            if pnl_v < 0:
                consecutive_losses += 1
            elif pnl_v > 0:
                break
            else:
                break

        inferred_win_rate = round(wins / total, 3) if total else 0.5

        return {
            "win_rate": inferred_win_rate,
            "trades_count": len(trades),
            "avg_size": round(sum(float(t.get("usdcSize", 0)) for t in trades) / len(trades), 2),
            "consecutive_losses": consecutive_losses
        }

    def update_all_stats(self):
        for address in list(self.tracked):
            stats = self.calc_stats(address)
            self.trader_stats[address] = stats
            print(
                f"📊 Trader {address[:10]}... win_rate: {stats['win_rate']} | "
                f"loss_streak: {stats.get('consecutive_losses', 0)}"
            )

    def is_copy_allowed(self, address: str) -> bool:
        stats = self.trader_stats.get(address, {})
        return stats.get("consecutive_losses", 0) < 3

    def bootstrap_traders_from_tape(self, limit: int = 400, max_add: int = 12) -> list:
        """Быстрый набор кандидатов из свежей BTC-ленты, чтобы ускорить обучение."""
        added = []
        try:
            r = requests.get(f"{DATA_API}/trades", params={"limit": limit}, timeout=8)
            if r.status_code != 200:
                return added

            seen = set()
            for t in r.json():
                title = (t.get("title") or "").lower()
                slug = (t.get("slug") or "").lower()
                if not ("btc" in title or "bitcoin" in title or slug.startswith("btc-")):
                    continue
                addr = (t.get("proxyWallet") or "").lower()
                if not re.fullmatch(r"0x[a-f0-9]{40}", addr):
                    continue
                if addr in self.tracked or addr in seen:
                    continue
                seen.add(addr)

            for addr in list(seen)[:max_add * 2]:
                stats = self.calc_stats(addr)
                # Мягкий фильтр для ускорения старта
                if stats["trades_count"] >= 5 and stats["win_rate"] >= 0.45:
                    self.tracked.add(addr)
                    self.trader_stats[addr] = stats
                    added.append({"address": addr, **stats})
                if len(added) >= max_add:
                    break
        except:
            return added

        return sorted(added, key=lambda x: (x["win_rate"], x["trades_count"]), reverse=True)

    def find_similar_traders(self) -> list:
        """Ищем похожих трейдеров через общие conditionId в публичной ленте trades."""
        new_traders = set()

        for address in list(self.tracked):
            trades = self.get_recent_trades(address, limit=30)
            condition_ids = [t.get("conditionId") for t in trades if t.get("conditionId")]

            for condition_id in condition_ids[:20]:
                try:
                    r = requests.get(
                        f"{DATA_API}/trades",
                        params={"conditionId": condition_id, "limit": 120},
                        timeout=5
                    )
                    if r.status_code != 200:
                        continue

                    for t in r.json():
                        addr = (t.get("proxyWallet") or "").lower()
                        if not addr or addr in self.tracked:
                            continue
                        new_traders.add(addr)
                except:
                    continue

        qualified = []
        for addr in new_traders:
            stats = self.calc_stats(addr)
            # Мягче пороги на этапе обучения, жёсткий отсев будет позже по НАШЕЙ статистике
            if stats["trades_count"] >= 5 and stats["win_rate"] >= 0.45:
                qualified.append({"address": addr, **stats})

        return sorted(qualified, key=lambda x: (x["win_rate"], x["trades_count"]), reverse=True)
