from dataclasses import dataclass


@dataclass
class RiskLimits:
    max_loss_per_trade: float
    max_open_exposure: float
    max_daily_loss: float


def validate_trade(size: float, daily_pnl: float, open_exposure: float, limits: RiskLimits):
    """Return (ok: bool, reason: str)."""
    if size <= 0:
        return False, "invalid_size"
    if size > limits.max_loss_per_trade:
        return False, "max_loss_per_trade"
    if daily_pnl <= -abs(limits.max_daily_loss):
        return False, "daily_stop_loss"
    if open_exposure + size > limits.max_open_exposure:
        return False, "max_open_exposure"
    return True, "ok"
