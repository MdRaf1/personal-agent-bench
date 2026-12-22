"""Per-model token pricing helpers for Harbor adapter telemetry."""

from __future__ import annotations

# USD per 1,000,000 tokens: (uncached_input, cache_read, cache_write, output)
MODEL_RATES_PER_1M: dict[str, tuple[float, float, float, float]] = {
    "claude-sonnet-5-5": (2.00, 0.10, 2.50, 10.00),
    "claude-opus-5-5": (5.00, 0.50, 6.25, 25.00),
    "claude-haiku-5-5": (0.80, 0.08, 1.00, 4.00),
    "claude-sonnet-4-5": (3.00, 0.30, 3.75, 15.00),
    "gpt-6.2-astra": (2.50, 0.25, 2.50, 15.00),
}


def estimate_cost_usd(
    model_name: str | None,
    *,
    uncached_input: int,
    cache_read: int = 0,
    cache_write: int = 0,
    output: int = 0,
) -> float | None:
    """Estimate USD API cost from split token counts when model rates are known."""
    if not model_name:
        return None
    short = model_name.split("/")[-1].lower()
    rates = next((v for k, v in MODEL_RATES_PER_1M.items() if short.startswith(k)), None)
    if rates is None:
        return None
    r_in, r_cr, r_cw, r_out = rates
    total = (
        max(0, int(uncached_input)) * r_in
        + max(0, int(cache_read)) * r_cr
        + max(0, int(cache_write)) * r_cw
        + max(0, int(output)) * r_out
    ) / 1_000_000.0
    return round(total, 6)
