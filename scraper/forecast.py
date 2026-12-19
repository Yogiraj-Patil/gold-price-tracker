"""Experimental drift forecasts with walk-forward comparison to an unchanged-price baseline."""
import csv
import math
import statistics
from datetime import datetime, timedelta, timezone

TROY_OUNCE_GRAMS = 31.1034768
GOLD_PURITY_22K = 22 / 24
MIN_HISTORY_DAYS = 20
MIN_MARKET_PAIRS = 10
MIN_BACKTEST_SAMPLES = 8
HORIZONS = (1, 5)
STALE_DAYS = 2
IST = timezone(timedelta(hours=5, minutes=30))


def read_market_history(path):
    try:
        f = open(path, newline="", encoding="utf-8")
    except FileNotFoundError:
        return []
    with f:
        return list(csv.DictReader(f))


def market_levels(rows, metal):
    levels = {}
    for row in rows:
        day = row["fetched_at"][:10]
        gold_usd = float(row["gold_usd_per_oz"])
        silver_usd = float(row["silver_usd_per_oz"])
        usd_inr = float(row["usd_inr"])
        if metal == "gold":
            level = gold_usd * usd_inr / TROY_OUNCE_GRAMS * GOLD_PURITY_22K
        else:
            level = silver_usd * usd_inr / TROY_OUNCE_GRAMS
        levels[day] = level
    return sorted(levels.items())


def log_returns(series):
    result = {}
    for (prev_date, prev_rate), (date, rate) in zip(series, series[1:]):
        gap = (datetime.strptime(date, "%Y-%m-%d").date()
               - datetime.strptime(prev_date, "%Y-%m-%d").date()).days
        if gap > 0 and prev_rate > 0 and rate > 0:
            result[date] = math.log(rate / prev_rate) / gap
    return result


def _variance(values):
    return statistics.pvariance(values) if len(values) > 1 else 0.0


def _fit_daily_drift(rate_days, market_returns):
    rate_returns = log_returns(rate_days)
    if not rate_returns:
        return None

    rate_tail = list(rate_returns.values())[-20:]
    paired_dates = sorted(set(rate_returns) & set(market_returns))
    if len(paired_dates) >= MIN_MARKET_PAIRS:
        pairs = [(market_returns[d], rate_returns[d]) for d in paired_dates[-60:]]
        market_values = [p[0] for p in pairs]
        rate_values = [p[1] for p in pairs]
        market_mean = statistics.mean(market_values)
        rate_mean = statistics.mean(rate_values)
        market_var = _variance(market_values)
        if market_var > 1e-12:
            beta = sum((x - market_mean) * (y - rate_mean)
                       for x, y in pairs) / (len(pairs) * market_var)
            residuals = [y - beta * x for x, y in pairs]
            recent_market = list(market_returns.values())[-20:]
            market_mu = statistics.mean(recent_market[-5:])
            residual_mu = statistics.mean(residuals[-20:])
            daily_variance = beta * beta * _variance(recent_market) + _variance(residuals[-20:])
            return {
                "mu": beta * market_mu + residual_mu,
                "sigma": math.sqrt(max(daily_variance, 0.0)),
                "source": "store_and_market",
                "market_pairs": len(pairs),
            }

    recent = rate_tail[-5:]
    return {
        "mu": statistics.mean(recent),
        "sigma": math.sqrt(max(_variance(rate_tail), 0.0)),
        "source": "store_history",
        "market_pairs": len(paired_dates),
    }


def _backtest(rate_days, market_returns, horizon):
    errors = []
    baseline_errors = []
    first_origin = 12
    for origin in range(first_origin, len(rate_days) - horizon):
        prefix = rate_days[:origin + 1]
        origin_day = prefix[-1][0]
        available_market = {
            day: value for day, value in market_returns.items() if day <= origin_day
        }
        fit = _fit_daily_drift(prefix, available_market)
        if fit is None:
            continue
        actual = math.log(rate_days[origin + horizon][1] / rate_days[origin][1])
        predicted = fit["mu"] * horizon
        errors.append(abs(actual - predicted) * 100)
        baseline_errors.append(abs(actual) * 100)
    if not errors:
        return {
            "samples": 0,
            "model_mae_pct": None,
            "unchanged_mae_pct": None,
            "skill_pct": None,
            "beats_unchanged": False,
        }
    model_mae = statistics.mean(errors)
    baseline_mae = statistics.mean(baseline_errors)
    skill = ((baseline_mae - model_mae) / baseline_mae * 100) if baseline_mae else 0.0
    return {
        "samples": len(errors),
        "model_mae_pct": round(model_mae, 3),
        "unchanged_mae_pct": round(baseline_mae, 3),
        "skill_pct": round(skill, 1),
        "beats_unchanged": len(errors) >= MIN_BACKTEST_SAMPLES and model_mae < baseline_mae,
    }


def _probability_up(mu, sigma):
    if sigma <= 1e-12:
        return 0.5 if abs(mu) <= 1e-12 else (1.0 if mu > 0 else 0.0)
    z = mu / sigma
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def forecast_horizon(rate_days, market_returns, horizon):
    backtest = _backtest(rate_days, market_returns, horizon)
    if len(rate_days) < MIN_HISTORY_DAYS:
        return {
            "status": "collecting_history",
            "history_days": len(rate_days),
            "backtest": backtest,
        }

    fit = _fit_daily_drift(rate_days, market_returns)
    if fit is None:
        return {
            "status": "collecting_history",
            "history_days": len(rate_days),
            "backtest": backtest,
        }
    current = rate_days[-1][1]
    mu = fit["mu"] * horizon
    sigma = fit["sigma"] * math.sqrt(horizon)
    p_up = _probability_up(mu, sigma)
    interval = 1.2815515655446004 * sigma
    if p_up >= 0.55:
        direction = "up"
    elif p_up <= 0.45:
        direction = "down"
    else:
        direction = "uncertain"
    return {
        "status": "experimental",
        "horizon_days": horizon,
        "direction": direction,
        "probability_up_pct": round(p_up * 100),
        "expected_rate": round(current * math.exp(mu), 2),
        "range_80_low": round(current * math.exp(mu - interval), 2),
        "range_80_high": round(current * math.exp(mu + interval), 2),
        "model_source": fit["source"],
        "market_pairs": fit["market_pairs"],
        "history_days": len(rate_days),
        "backtest": backtest,
    }


def market_context(rows, market_by_metal, today):
    if not rows:
        return {"status": "collecting", "days_collected": 0}
    latest = rows[-1]
    age = (today - datetime.strptime(latest["fetched_at"][:10], "%Y-%m-%d").date()).days
    status = "stale" if age > STALE_DAYS else (
        "collecting" if len(market_by_metal["gold"]) < MIN_MARKET_PAIRS else "available"
    )
    return {
        "status": status,
        "age_days": age,
        "days_collected": len(market_by_metal["gold"]),
        "latest_sample": latest.get("fetched_at", ""),
        "gold_spot_usd_per_oz": float(latest["gold_usd_per_oz"]),
        "silver_spot_usd_per_oz": float(latest["silver_usd_per_oz"]),
        "usd_inr": float(latest["usd_inr"]),
        "gold_22k_benchmark_inr_per_g": market_by_metal["gold"][-1][1],
        "silver_benchmark_inr_per_g": market_by_metal["silver"][-1][1],
    }


def forecast_metal(items, market_rows, metal):
    today = datetime.now(IST).date()
    market_by_metal = {
        name: market_levels(market_rows, name) for name in ("gold", "silver")
    }
    market_age = (
        (today - datetime.strptime(market_rows[-1]["fetched_at"][:10], "%Y-%m-%d").date()).days
        if market_rows else None
    )
    market_is_fresh = market_age is not None and market_age <= STALE_DAYS
    market_returns = log_returns(market_by_metal[metal]) if market_is_fresh else {}
    live_items = []
    for store, _, rate_days in items:
        age = (today - datetime.strptime(rate_days[-1][0], "%Y-%m-%d").date()).days
        if age <= STALE_DAYS:
            live_items.append((store, rate_days))

    horizons = {}
    if live_items:
        daily_by_store = [
            {day: rate for day, rate in rate_days}
            for _, rate_days in live_items
        ]
        shared_dates = sorted(set.intersection(*(set(rates) for rates in daily_by_store)))
        overall_rates = [
            (day, statistics.median(rates[day] for rates in daily_by_store))
            for day in shared_dates
        ]
        horizons = {
            str(days): forecast_horizon(overall_rates, market_returns, days)
            for days in HORIZONS
        }
        status = "experimental" if len(overall_rates) >= MIN_HISTORY_DAYS else "collecting_history"
        as_of = overall_rates[-1][0] if overall_rates else None
        current_rate = overall_rates[-1][1] if overall_rates else None
    else:
        latest_date = max(
            (rate_days[-1][0] for _, _, rate_days in items),
            default=None,
        )
        horizon_status = "stale_history" if items else "collecting_history"
        horizons = {
            str(days): {
                "status": horizon_status,
                "as_of": latest_date,
            }
            for days in HORIZONS
        }
        status = horizon_status
        as_of = latest_date
        current_rate = None

    return {
        "metal": metal,
        "market_context": market_context(market_rows, market_by_metal, today),
        "status": status,
        "store_labels": [store["label"] for store, _ in live_items],
        "stores_included": len(live_items),
        "as_of": as_of,
        "current_rate": current_rate,
        "horizons": horizons,
        "method": "Median rate across fresh stores; recent drift and volatility with spot/FX-linked beta when enough history exists.",
        "disclaimer": "Experimental statistical estimate, not financial advice. Historical patterns may not persist.",
    }
