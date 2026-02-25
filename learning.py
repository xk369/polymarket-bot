import json
import os
from datetime import datetime, timezone

import requests

GAMMA_API = "https://gamma-api.polymarket.com"

TRADES_FILE = "data/trades.json"
TRADES_SHADOW_FILE = "data/trades_shadow.json"
TRADES_LIVE_FILE = "data/trades_live.json"
STRATEGY_FILE = "data/strategy.json"


def _trades_file_for_mode(mode: str | None) -> str:
    if mode == "shadow":
        return TRADES_SHADOW_FILE
    if mode == "live":
        return TRADES_LIVE_FILE
    return TRADES_FILE


def load_trades(mode: str | None = None) -> list:
    path = _trades_file_for_mode(mode)
    try:
        with open(path, "r") as f:
            return json.load(f)
    except:
        return []


def save_trades(trades: list, mode: str | None = None):
    path = _trades_file_for_mode(mode)
    with open(path, "w") as f:
        json.dump(trades, f, indent=2, ensure_ascii=False)

def load_strategy() -> dict:
    try:
        with open(STRATEGY_FILE, "r") as f:
            return json.load(f)
    except:
        return {}

def save_strategy(strategy: dict):
    with open(STRATEGY_FILE, "w") as f:
        json.dump(strategy, f, indent=2, ensure_ascii=False)

def log_trade(decision: dict):
    mode = decision.get("mode", "live")
    trades = load_trades(mode=mode)
    trades.append({
        "id": f"{decision['market_id']}_{int(datetime.now(timezone.utc).timestamp())}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "market_id": decision["market_id"],
        "market_title": decision["market_title"],
        "side": decision["side"],
        "price": decision["price"],
        "size": decision["size"],
        "confidence": decision["confidence"],
        "signals": decision["signals"],
        "seconds_to_close": decision.get("seconds_to_close"),
        "mode": decision.get("mode", "live"),
        "copied_from": decision.get("copied_from"),
        "executed": bool(decision.get("executed", False)),
        "order_id": decision.get("order_id"),
        "outcome": None,
        "pnl": None
    })
    save_trades(trades, mode=mode)
    print(
        f"📝 Сделка записана [{decision.get('mode', 'live')}]: "
        f"{decision['market_title'][:40]} | {decision['side']} @ {decision['price']}"
    )

def update_outcome(market_id: str, won: bool, entry_price: float, size: float):
    trades = load_trades()
    updated = False
    for t in trades:
        if t["market_id"] == market_id and t["outcome"] is None:
            t["outcome"] = "win" if won else "loss"
            if won:
                t["pnl"] = round(size * (1 / entry_price - 1), 4)
            else:
                t["pnl"] = round(-size, 4)
            updated = True
    if updated:
        save_trades(trades)
        print(f"✅ Результат обновлён: market {market_id[:10]}... {'WIN' if won else 'LOSS'}")

def _fetch_market_outcome(market_id: str) -> dict | None:
    try:
        market = None

        # 1) Пробуем как /markets/{id}
        r = requests.get(f"{GAMMA_API}/markets/{market_id}", timeout=8)
        if r.status_code == 200:
            m = r.json()
            if isinstance(m, dict) and m.get("outcomePrices"):
                market = m

        # 2) Fallback: если market_id на самом деле conditionId (0x...), ищем по query
        if market is None:
            r2 = requests.get(f"{GAMMA_API}/markets", params={"conditionId": market_id}, timeout=8)
            if r2.status_code == 200:
                arr = r2.json()
                if isinstance(arr, list) and arr:
                    market = arr[0]

        if market is None:
            return None

        outcome_prices = market.get("outcomePrices") or []
        if isinstance(outcome_prices, str):
            try:
                import json as _json
                outcome_prices = _json.loads(outcome_prices)
            except:
                return None

        if len(outcome_prices) < 2:
            return None

        yes_price = float(outcome_prices[0])
        no_price = float(outcome_prices[1])

        # Рынок считаем зарезолвленным только когда один из исходов ≈ 1
        if yes_price >= 0.98 and no_price <= 0.02:
            return {"resolved": True, "winner": "YES"}
        if no_price >= 0.98 and yes_price <= 0.02:
            return {"resolved": True, "winner": "NO"}

        return {"resolved": False}
    except:
        return None


def resolve_pending_trades() -> int:
    """Обновляет outcome/pnl по незакрытым сделкам в shadow и live."""
    total_updated = 0

    for mode in ("shadow", "live"):
        trades = load_trades(mode=mode)
        updated = 0

        for t in trades:
            if t.get("outcome") is not None:
                continue

            market_id = t.get("market_id")
            if not market_id:
                continue

            info = _fetch_market_outcome(market_id)
            if not info or not info.get("resolved"):
                continue

            won = t.get("side") == info.get("winner")
            size = float(t.get("size", 0) or 0)
            entry_price = float(t.get("price", 0) or 0)

            t["outcome"] = "win" if won else "loss"
            if won and entry_price > 0:
                t["pnl"] = round(size * (1 / entry_price - 1), 4)
            else:
                t["pnl"] = round(-size, 4)

            updated += 1

        if updated:
            save_trades(trades, mode=mode)
        total_updated += updated

    return total_updated


def get_daily_pnl(mode: str | None = None) -> float:
    trades = load_trades(mode=mode)
    today = datetime.now(timezone.utc).date().isoformat()
    return sum(
        t["pnl"] for t in trades
        if t.get("pnl") is not None and str(t.get("timestamp", ""))[:10] == today
    )


def get_consecutive_losses(mode: str | None = None) -> int:
    trades = [t for t in load_trades(mode=mode) if t.get("outcome") is not None]
    if not trades:
        return 0
    count = 0
    for t in reversed(trades):
        if t["outcome"] == "loss":
            count += 1
        else:
            break
    return count


def has_recent_trade_signal(market_id: str, side: str, within_seconds: int = 180, mode: str | None = None) -> bool:
    now = datetime.now(timezone.utc).timestamp()
    for t in reversed(load_trades(mode=mode)):
        if t.get("market_id") != market_id or t.get("side") != side:
            continue
        ts_raw = t.get("timestamp")
        try:
            ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).timestamp()
        except:
            continue
        if now - ts <= within_seconds:
            return True
        break
    return False


def get_open_exposure(mode: str = "live") -> float:
    trades = load_trades(mode=mode)
    return round(sum(float(t.get("size", 0) or 0) for t in trades if t.get("executed") and t.get("outcome") is None), 4)

def update_trader_shadow_stats(min_trades: int = 5) -> dict:
    """Рейтинг трейдеров по НАШИМ результатам (shadow/live), а не по их витринному P&L."""
    trades = [
        t for t in (load_trades(mode="shadow") + load_trades(mode="live"))
        if t.get("pnl") is not None and t.get("copied_from")
    ]
    if not trades:
        return {}

    by_trader = {}
    for t in trades:
        trader = str(t.get("copied_from")).lower()
        bucket = by_trader.setdefault(trader, {
            "trades": 0,
            "wins": 0,
            "total_pnl": 0.0,
            "avg_confidence": 0.0,
            "shadow_trades": 0,
            "live_trades": 0,
        })

        bucket["trades"] += 1
        if t.get("pnl", 0) > 0:
            bucket["wins"] += 1
        bucket["total_pnl"] += float(t.get("pnl", 0) or 0)
        bucket["avg_confidence"] += float(t.get("confidence", 0) or 0)
        if t.get("mode") == "shadow":
            bucket["shadow_trades"] += 1
        elif t.get("mode") == "live":
            bucket["live_trades"] += 1

    ranking = []
    for trader, s in by_trader.items():
        n = s["trades"]
        win_rate = s["wins"] / n if n else 0
        avg_pnl = s["total_pnl"] / n if n else 0
        avg_conf = s["avg_confidence"] / n if n else 0
        expectancy = avg_pnl  # фактический средний P&L на сделку у нас
        score = expectancy * 100 + (win_rate - 0.5) * 10

        ranking.append({
            "trader": trader,
            "trades": n,
            "win_rate": round(win_rate, 4),
            "total_pnl": round(s["total_pnl"], 4),
            "avg_pnl": round(avg_pnl, 4),
            "expectancy": round(expectancy, 4),
            "avg_confidence": round(avg_conf, 4),
            "shadow_trades": s["shadow_trades"],
            "live_trades": s["live_trades"],
            "score": round(score, 4),
        })

    ranking.sort(key=lambda x: (x["score"], x["total_pnl"], x["trades"]), reverse=True)

    whitelist = [
        r["trader"] for r in ranking
        if r["trades"] >= min_trades and r["expectancy"] > 0 and r["win_rate"] >= 0.5
    ]

    strategy = load_strategy()
    strategy["shadow_trader_ranking"] = ranking[:20]
    strategy["copy_whitelist_by_our_results"] = whitelist
    strategy["shadow_trader_stats_updated_at"] = datetime.now(timezone.utc).isoformat()
    save_strategy(strategy)

    return {
        "ranking": ranking,
        "whitelist": whitelist,
        "updated": strategy["shadow_trader_stats_updated_at"],
    }


def run_learning_cycle() -> dict:
    trades = [t for t in (load_trades(mode="shadow") + load_trades(mode="live")) if t.get("pnl") is not None]
    if len(trades) < 10:
        return {}

    strategy = load_strategy()

    # --- Базовая статистика ---
    wins = [t for t in trades if t["pnl"] > 0]
    win_rate = len(wins) / len(trades)
    total_pnl = sum(t["pnl"] for t in trades)

    # --- Анализ по уровню уверенности ---
    by_confidence = {}
    for t in trades:
        bucket = round(t["confidence"] * 10) / 10
        key = str(bucket)
        if key not in by_confidence:
            by_confidence[key] = {"trades": 0, "wins": 0, "pnl": 0}
        by_confidence[key]["trades"] += 1
        by_confidence[key]["pnl"] += t["pnl"]
        if t["pnl"] > 0:
            by_confidence[key]["wins"] += 1

    # --- Анализ по времени суток ---
    by_hour = {}
    for t in trades:
        hour = t["timestamp"][11:13]
        if hour not in by_hour:
            by_hour[hour] = {"trades": 0, "wins": 0}
        by_hour[hour]["trades"] += 1
        if t["pnl"] > 0:
            by_hour[hour]["wins"] += 1

    # --- Автокоррекция стратегии ---
    if win_rate < 0.48:
        old = strategy.get("base_bet", 3)
        strategy["base_bet"] = max(1, round(old * 0.85, 1))
        strategy["min_confidence"] = min(0.80, strategy.get("min_confidence", 0.68) + 0.02)
        print(f"📉 Win rate низкий ({win_rate:.1%}) — снижаем ставки и порог")

    elif win_rate > 0.62:
        old = strategy.get("base_bet", 3)
        strategy["base_bet"] = min(8, round(old * 1.1, 1))
        print(f"📈 Win rate высокий ({win_rate:.1%}) — увеличиваем ставки")

    # --- Лучший порог уверенности ---
    profitable = [
        float(c) for c, s in by_confidence.items()
        if s["trades"] >= 5 and s["wins"] / s["trades"] > 0.55
    ]
    if profitable:
        strategy["min_confidence"] = min(profitable)

    # --- Лучшие часы для торговли ---
    good_hours = [
        h for h, s in by_hour.items()
        if s["trades"] >= 3 and s["wins"] / s["trades"] > 0.58
    ]
    strategy["prefer_hours"] = good_hours

    # --- Обновляем статистику ---
    strategy["stats"] = {
        "total_trades": len(trades),
        "wins": len(wins),
        "win_rate": round(win_rate, 3),
        "total_pnl": round(total_pnl, 4)
    }

    save_strategy(strategy)

    result = {
        "win_rate": win_rate,
        "total_pnl": total_pnl,
        "total_trades": len(trades),
        "by_confidence": by_confidence,
        "by_hour": by_hour,
        "good_hours": good_hours
    }

    print(f"🧠 Обучение завершено: win_rate={win_rate:.1%}, P&L=${total_pnl:.2f}")
    return result
