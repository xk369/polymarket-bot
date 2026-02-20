#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

export SHADOW_MODE="${SHADOW_MODE:-true}"
export TRADING_TIMEFRAMES="${TRADING_TIMEFRAMES:-15m}"
export COPY_SIGNAL_WINDOW_SEC="${COPY_SIGNAL_WINDOW_SEC:-180}"

exec ./venv/bin/python main.py
