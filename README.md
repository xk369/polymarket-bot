# Polymarket Trading Bot

Automated trading bot for Polymarket 5-minute BTC/ETH markets.

## Features

- Real-time BTC price feed with momentum analysis
- RSI and volatility indicators
- Copy-trading from top performers
- Self-learning strategy adjustment
- Risk management with daily stop-loss
- Telegram notifications

## Stack

- Python 3.12
- Polygon network (USDC)
- Polymarket CLOB API
- OpenClaw AI agent

## Setup

1. Clone the repo
2. Copy `.env.example` to `.env` and fill in your keys
3. Install dependencies:
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

4. Run:
```bash
python3 main.py
```

## Risk Warning

This bot trades real money. Start with small amounts.
Always set a daily stop-loss. Past performance does not guarantee future results.

## License

MIT
# polytrade_demo_bot
