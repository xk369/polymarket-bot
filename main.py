import os
import time
import threading
import json
import requests
import fcntl
from datetime import datetime, timezone
from dotenv import load_dotenv

from price_feed import BTCPriceFeed
from market_scanner import MarketScanner, TraderTracker
from decision_engine import DecisionEngine
from executor import Executor
from learning import (
    log_trade, update_outcome, get_daily_pnl,
    get_consecutive_losses, run_learning_cycle, load_trades, load_strategy,
    resolve_pending_trades, has_recent_trade_signal, update_trader_shadow_stats,
    get_open_exposure
)
from risk_guard import RiskLimits, validate_trade

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_URL = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
SHADOW_MODE = os.getenv("SHADOW_MODE", "true").lower() in {"1", "true", "yes", "on"}
COPY_SIGNAL_WINDOW_SEC = int(os.getenv("COPY_SIGNAL_WINDOW_SEC", "180"))
MAX_LOSS_PER_TRADE = float(os.getenv("MAX_LOSS_PER_TRADE", "1.5"))
MAX_OPEN_EXPOSURE = float(os.getenv("MAX_OPEN_EXPOSURE", "15"))
MAX_DAILY_LOSS = float(os.getenv("MAX_DAILY_LOSS", "6"))
MICRO_LIVE_TRADER = os.getenv("MICRO_LIVE_TRADER", "").lower()
LOCK_FILE = os.getenv("POLYBOT_LOCK_FILE", "/tmp/polybot_main.lock")
HEALTH_REPORT_INTERVAL_SEC = int(os.getenv("HEALTH_REPORT_INTERVAL_SEC", "3600"))


def market_time_window_seconds(market: dict, shadow_mode: bool) -> tuple[int, int]:
    slug = str(market.get("slug", "")).lower()
    # Для 5m хотим быстрее копировать; для 15m можно чуть консервативнее.
    if "5m" in slug:
        return (45, 300) if shadow_mode else (60, 300)
    if "15m" in slug:
        return (60, 900) if shadow_mode else (90, 900)
    return (60, 900) if shadow_mode else (90, 900)

# --- Получаем chat_id из первого сообщения боту ---
def get_chat_id() -> str:
    try:
        r = requests.get(f"{TELEGRAM_URL}/getUpdates", timeout=5)
        updates = r.json().get("result", [])
        if updates:
            return str(updates[-1]["message"]["chat"]["id"])
    except:
        pass
    return ""

def send_telegram(text: str, chat_id: str):
    try:
        requests.post(
            f"{TELEGRAM_URL}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=5
        )
    except Exception as e:
        print(f"⚠️ Telegram error: {e}")

def format_hourly_report(chat_id: str):
    mode_key = "shadow" if SHADOW_MODE else "live"
    trades = [t for t in load_trades(mode=mode_key) if t.get("pnl") is not None]
    today = datetime.now(timezone.utc).date().isoformat()
    today_trades = [t for t in trades if t["timestamp"][:10] == today]

    if not today_trades:
        send_telegram("📊 <b>Отчёт за час</b>\nСделок пока нет.", chat_id)
        return

    wins = [t for t in today_trades if t["pnl"] > 0]
    win_rate = len(wins) / len(today_trades) if today_trades else 0
    daily_pnl = sum(t["pnl"] for t in today_trades)

    last_hour = today_trades[-min(10, len(today_trades)):]
    hour_pnl = sum(t["pnl"] for t in last_hour)
    hour_wins = sum(1 for t in last_hour if t["pnl"] > 0)

    best = max(today_trades, key=lambda x: x["pnl"])
    worst = min(today_trades, key=lambda x: x["pnl"])

    msg = f"""📊 <b>Отчёт за час</b>

⏱ За последний час:
  Сделок: {len(last_hour)} | Побед: {hour_wins}
  P&L: ${hour_pnl:+.2f}

📅 За день:
  Сделок: {len(today_trades)} | Win rate: {win_rate:.1%}
  P&L: ${daily_pnl:+.2f}

🏆 Лучшая: {best['market_title'][:30]}... ${best['pnl']:+.2f}
💀 Худшая: {worst['market_title'][:30]}... ${worst['pnl']:+.2f}"""

    send_telegram(msg, chat_id)

# --- Singleton lock ---
def acquire_singleton_lock():
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    fh = open(LOCK_FILE, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.write(str(os.getpid()))
        fh.flush()
        return fh
    except OSError:
        print("🛑 Another PolyBot instance is already running. Exit.")
        raise SystemExit(1)


# --- Главный цикл ---
def main():
    lock_fh = acquire_singleton_lock()
    print("🚀 PolyBot запускается...")

    feed = BTCPriceFeed()
    scanner = MarketScanner()
    tracker = TraderTracker()
    engine = DecisionEngine()
    executor = Executor()

    # Запускаем сбор цен в фоне
    price_thread = threading.Thread(target=feed.start_collecting, daemon=True)
    price_thread.start()

    # Ждём пока накопятся данные
    print("⏳ Накапливаем данные цен (15 сек)...")
    time.sleep(15)

    # Получаем chat_id
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if chat_id:
        mode_label = "SHADOW" if SHADOW_MODE else "LIVE"
        send_telegram(
            f"🤖 <b>PolyBot запущен!</b>\n"
            f"Режим: <b>{mode_label}</b>\n"
            f"Начинаю мониторинг BTC-рынков и copy-сигналов.",
            chat_id
        )
        print(f"✅ Telegram подключён, chat_id: {chat_id}")
    else:
        print("⚠️ Telegram chat_id не найден — напиши боту любое сообщение")

    # Обновляем статистику трейдеров при старте
    print("📊 Загружаем статистику трейдеров...")
    tracker.update_all_stats()

    # Быстрый старт пула трейдеров для ускорения обучения
    boot_added = tracker.bootstrap_traders_from_tape(limit=500, max_add=10)
    if boot_added:
        print(f"⚡ Bootstrapped traders: +{len(boot_added)} (total {len(tracker.tracked)})")
        if chat_id:
            send_telegram(
                f"⚡ Добавил {len(boot_added)} трейдеров из ленты для ускорения обучения. Всего: {len(tracker.tracked)}",
                chat_id
            )

    last_learning = time.time()
    last_hourly_report = time.time()
    last_trader_scan = time.time()
    last_trader_stats_refresh = time.time()
    last_shadow_rank_refresh = time.time()
    last_health_report = time.time()
    consecutive_losses = 0
    no_trade_stats = {}
    signal_count = 0
    executed_count = 0
    pause_until = 0
    cycle = 0

    print("✅ Бот запущен! Торговый цикл активен.")

    while True:
        try:
            now = time.time()
            cycle += 1

            # --- Обновляем исходы закрытых рынков ---
            resolved_count = resolve_pending_trades()
            if resolved_count and chat_id:
                send_telegram(f"🧾 Обновлены результаты сделок: {resolved_count}", chat_id)

            # --- Пауза после 3 убытков подряд ---
            if now < pause_until:
                remaining = int(pause_until - now)
                if cycle % 20 == 0:
                    print(f"⏸ Пауза после серии убытков: {remaining} сек")
                time.sleep(15)
                continue

            # --- Проверка дневного лимита ---
            mode_key = "shadow" if SHADOW_MODE else "live"
            daily_pnl = get_daily_pnl(mode=mode_key)
            if daily_pnl <= -MAX_DAILY_LOSS:
                if cycle % 20 == 0:
                    print(f"🛑 Дневной стоп-лосс: ${daily_pnl:.2f}")
                    if chat_id:
                        send_telegram(f"🛑 <b>Дневной стоп-лосс!</b>\nP&L: ${daily_pnl:.2f}\nТорги остановлены до завтра.", chat_id)
                time.sleep(60)
                continue

            # --- Торговый цикл ---
            momentum = feed.get_momentum(seconds=60)

            if cycle % 10 == 0:
                print(f"📈 BTC: ${momentum['price']:,.0f} | {momentum['direction']} | RSI: {momentum['rsi']:.0f} | P&L сегодня: ${daily_pnl:+.2f}")

            markets = scanner.get_open_5min_markets()
            if not markets:
                no_trade_stats["no_markets"] = no_trade_stats.get("no_markets", 0) + 1
            if cycle % 10 == 0:
                print(f"🧭 markets found: {len(markets)}")

            # Подготовка кандидатов + кэш трейдов один раз на цикл (ускоряет цикл и health-репорты)
            strategy_now = load_strategy()
            perf_whitelist = set(
                a.lower() for a in strategy_now.get("copy_whitelist_by_our_results", [])
            )

            tracked_candidates = list(tracker.tracked)
            if not SHADOW_MODE and MICRO_LIVE_TRADER:
                tracked_candidates = [a for a in tracked_candidates if a.lower() == MICRO_LIVE_TRADER]
            if perf_whitelist:
                overlap = [a for a in tracked_candidates if a.lower() in perf_whitelist]
                if overlap:
                    tracked_candidates = overlap

            candidate_addresses = []
            recent_trades_cache = {}
            for address in tracked_candidates[:12]:
                if not tracker.is_copy_allowed(address):
                    continue
                candidate_addresses.append(address)
                recent_trades_cache[address] = tracker.get_recent_trades(address, limit=5)

            for market in markets:
                # Fallback рынки разрешены в микро-live режиме

                seconds_left = scanner.seconds_until_close(market)
                min_sec, max_sec = market_time_window_seconds(market, SHADOW_MODE)

                if not (min_sec <= seconds_left <= max_sec):
                    no_trade_stats["time_window_filter"] = no_trade_stats.get("time_window_filter", 0) + 1
                    continue

                # Собираем сигналы трейдеров из кэша
                trader_signals = []
                for address in candidate_addresses:
                    trades = recent_trades_cache.get(address, [])
                    for t in trades:
                        try:
                            ts = t.get("timestamp")
                            if isinstance(ts, (int, float)):
                                trade_time = float(ts)
                            else:
                                trade_time = datetime.fromisoformat(
                                    str(ts).replace("Z", "+00:00")
                                ).timestamp()

                            age = now - trade_time
                            if age < COPY_SIGNAL_WINDOW_SEC and market.get("condition_id") in str(t):
                                side = "YES" if t.get("side") == "BUY" else "NO"
                                trader_signals.append({
                                    "side": side,
                                    "trader_win_rate": tracker.trader_stats.get(
                                        address, {}
                                    ).get("win_rate", 0.5),
                                    "address": address
                                })
                        except:
                            continue

                if not trader_signals:
                    no_trade_stats["no_trader_signals"] = no_trade_stats.get("no_trader_signals", 0) + 1

                # Принимаем решение
                decision = engine.decide(
                    market, momentum, trader_signals,
                    seconds_left, daily_pnl
                )

                if not decision:
                    no_trade_stats["decision_rejected"] = no_trade_stats.get("decision_rejected", 0) + 1
                    continue

                if decision:
                    if has_recent_trade_signal(decision["market_id"], decision["side"], within_seconds=180, mode=("shadow" if SHADOW_MODE else "live")):
                        no_trade_stats["duplicate_signal"] = no_trade_stats.get("duplicate_signal", 0) + 1
                        continue

                    decision["mode"] = "shadow" if SHADOW_MODE else "live"

                    open_exposure = get_open_exposure(mode=("shadow" if SHADOW_MODE else "live"))
                    limits = RiskLimits(
                        max_loss_per_trade=MAX_LOSS_PER_TRADE,
                        max_open_exposure=MAX_OPEN_EXPOSURE,
                        max_daily_loss=MAX_DAILY_LOSS,
                    )
                    ok_risk, risk_reason = validate_trade(decision["size"], daily_pnl, open_exposure, limits)
                    if not ok_risk:
                        # Если размер выше лимита — капаем к лимиту и перепроверяем риск
                        # (и в SHADOW, и в микро-LIVE).
                        if risk_reason == "max_loss_per_trade":
                            decision["size"] = round(MAX_LOSS_PER_TRADE, 2)
                            ok_risk, risk_reason = validate_trade(decision["size"], daily_pnl, open_exposure, limits)

                        if not ok_risk:
                            no_trade_stats[f"risk_{risk_reason}"] = no_trade_stats.get(f"risk_{risk_reason}", 0) + 1
                            continue

                    if SHADOW_MODE:
                        decision["executed"] = False
                        log_trade(decision)
                        signal_count += 1
                        if chat_id and cycle % 8 == 0:
                            signals_text = ", ".join([f"{s[0]}:{s[1]:.1f}" for s in decision["signals"]])
                            send_telegram(
                                f"🧪 <b>Shadow сигнал</b>\n"
                                f"📋 {decision['market_title'][:50]}\n"
                                f"{'🟢 YES' if decision['side'] == 'YES' else '🔴 NO'} @ {decision['price']} | ${decision['size']}\n"
                                f"🎲 Уверенность: {decision['confidence']:.1%}\n"
                                f"📊 {signals_text}",
                                chat_id
                            )
                        continue

                    balance = executor.get_balance()
                    # Если balance API недоступен/ломается (возвращает 0),
                    # не блокируем микро-live вход: даём бирже вернуть точную причину на ордере.
                    if balance > 0 and balance < decision["size"]:
                        no_trade_stats["insufficient_balance"] = no_trade_stats.get("insufficient_balance", 0) + 1
                        print(f"⚠️ Недостаточно баланса: ${balance:.2f}")
                        continue

                    result = executor.place_order(decision)

                    if result["success"]:
                        decision["executed"] = True
                        decision["order_id"] = result.get("order_id")
                        log_trade(decision)
                        executed_count += 1
                        consecutive_losses = 0
                    else:
                        no_trade_stats["order_rejected"] = no_trade_stats.get("order_rejected", 0) + 1

                    if result["success"]:

                        if chat_id:
                            signals_text = ", ".join([f"{s[0]}:{s[1]:.1f}" for s in decision["signals"]])
                            copy_line = ""
                            if decision.get("copied_from"):
                                copy_line = f"\n👥 Copy: {decision['copied_from'][:12]}... (size -20%)"

                            msg = f"""🎯 <b>Новая сделка!</b>
📋 {decision['market_title'][:50]}
{'🟢 YES' if decision['side'] == 'YES' else '🔴 NO'} @ {decision['price']} | ${decision['size']}
🎲 Уверенность: {decision['confidence']:.1%}
⏱ До закрытия: {seconds_left:.0f} сек
📊 Сигналы: {signals_text}{copy_line}"""
                            send_telegram(msg, chat_id)

            # --- Каждый час: обучение + отчёт ---
            if now - last_learning > 3600:
                print("🧠 Запускаем цикл обучения...")
                result = run_learning_cycle()
                engine.reload_strategy()

                if result and chat_id:
                    msg = f"""🧠 <b>Самообучение завершено</b>
Win rate: {result.get('win_rate', 0):.1%}
P&L всего: ${result.get('total_pnl', 0):+.2f}
Сделок: {result.get('total_trades', 0)}
Лучшие часы: {', '.join(result.get('good_hours', [])[:5]) or 'накапливаем данные'}"""
                    send_telegram(msg, chat_id)

                format_hourly_report(chat_id)
                last_learning = now
                last_hourly_report = now

            # --- Каждые 5 минут: обновляем статистику трейдеров ---
            if now - last_trader_stats_refresh > 300:
                tracker.update_all_stats()
                last_trader_stats_refresh = now

            # --- Каждые 10 минут: рейтинг трейдеров по нашим shadow/live результатам ---
            if now - last_shadow_rank_refresh > 600:
                rank_info = update_trader_shadow_stats(min_trades=3)
                if rank_info and chat_id:
                    top = rank_info.get("ranking", [])[:3]
                    if top:
                        top_txt = "\n".join(
                            [f"{i+1}) {r['trader'][:12]}... WR {r['win_rate']:.0%} PnL ${r['total_pnl']:+.2f}"
                             for i, r in enumerate(top)]
                        )
                        send_telegram(
                            f"📚 <b>Рейтинг copy-трейдеров (по нашим результатам)</b>\n{top_txt}",
                            chat_id
                        )
                last_shadow_rank_refresh = now

            # --- Каждые 2 часа: поиск новых трейдеров ---
            if now - last_trader_scan > 7200:
                print("🔍 Ищем новых трейдеров...")
                new_traders = tracker.find_similar_traders()
                added = 0
                for t in new_traders[:8]:
                    tracker.tracked.add(t["address"])
                    tracker.trader_stats[t["address"]] = t
                    added += 1

                if added and chat_id:
                    send_telegram(f"👥 Добавлено {added} новых трейдеров для отслеживания.\nВсего: {len(tracker.tracked)}", chat_id)

                last_trader_scan = now

            # --- Проверка серии убытков ---
            mode_key = "shadow" if SHADOW_MODE else "live"
            cons_losses = get_consecutive_losses(mode=mode_key)
            if cons_losses >= 3 and cons_losses > consecutive_losses:
                consecutive_losses = cons_losses
                pause_until = now + 1800  # пауза 30 минут
                print(f"⏸ 3 убытка подряд — пауза 30 минут")
                if chat_id:
                    send_telegram(f"⚠️ <b>3 убытка подряд!</b>\nПауза 30 минут для анализа.\nP&L сегодня: ${daily_pnl:+.2f}", chat_id)

            if cycle % 20 == 0 and no_trade_stats:
                top_reasons = sorted(no_trade_stats.items(), key=lambda x: x[1], reverse=True)[:5]
                reasons_text = ", ".join([f"{k}:{v}" for k, v in top_reasons])
                print(f"🧪 No-trade reasons: {reasons_text}")

            if chat_id and (now - last_health_report) >= HEALTH_REPORT_INTERVAL_SEC:
                top_reasons = sorted(no_trade_stats.items(), key=lambda x: x[1], reverse=True)[:5]
                reasons_text = "\n".join([f"• {k}: {v}" for k, v in top_reasons]) or "• none"
                mode_key = "shadow" if SHADOW_MODE else "live"
                send_telegram(
                    f"💓 <b>PolyBot health</b>\n"
                    f"Mode: <b>{mode_key.upper()}</b>\n"
                    f"Signals logged: {signal_count}\n"
                    f"Orders executed: {executed_count}\n"
                    f"Tracked traders: {len(tracker.tracked)}\n"
                    f"Daily P&L: ${daily_pnl:+.2f}\n"
                    f"Top no-trade reasons:\n{reasons_text}",
                    chat_id
                )
                last_health_report = now

            time.sleep(15)

        except KeyboardInterrupt:
            print("\n👋 Бот остановлен")
            if chat_id:
                send_telegram("🔴 PolyBot остановлен.", chat_id)
            break
        except Exception as e:
            print(f"❌ Ошибка главного цикла: {e}")
            time.sleep(30)

if __name__ == "__main__":
    main()
