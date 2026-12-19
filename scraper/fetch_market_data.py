"""Save public spot-metal and USD/INR snapshots for the experimental forecast."""
import csv
import os
from datetime import datetime, timedelta, timezone

import requests
import stores

FIELDS = [
    "fetched_at",
    "gold_usd_per_oz",
    "gold_updated_at",
    "silver_usd_per_oz",
    "silver_updated_at",
    "usd_inr",
    "fx_updated_at",
]
IST = timezone(timedelta(hours=5, minutes=30))
HEADERS = {"User-Agent": "GoldPricesTracker/1.0"}


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=20)
    response.raise_for_status()
    return response.json()


def positive_number(value, name):
    result = float(value)
    if result <= 0:
        raise ValueError(f"{name} must be positive, got {value!r}")
    return result


def fetch_snapshot():
    gold = get_json("https://api.gold-api.com/price/XAU")
    silver = get_json("https://api.gold-api.com/price/XAG")
    fx = get_json("https://open.er-api.com/v6/latest/USD")
    if gold.get("symbol") != "XAU" or not gold.get("updatedAt"):
        raise RuntimeError("Gold spot response is missing XAU symbol or update timestamp")
    if silver.get("symbol") != "XAG" or not silver.get("updatedAt"):
        raise RuntimeError("Silver spot response is missing XAG symbol or update timestamp")
    if fx.get("result") != "success":
        raise RuntimeError(f"USD/INR provider returned {fx.get('result')!r}")
    rates = fx.get("rates") or {}
    if "INR" not in rates or not fx.get("time_last_update_utc"):
        raise RuntimeError("USD/INR rate or update timestamp missing from exchange-rate response")
    return {
        "fetched_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "gold_usd_per_oz": positive_number(gold.get("price"), "gold spot"),
        "gold_updated_at": gold["updatedAt"],
        "silver_usd_per_oz": positive_number(silver.get("price"), "silver spot"),
        "silver_updated_at": silver["updatedAt"],
        "usd_inr": positive_number(rates["INR"], "USD/INR"),
        "fx_updated_at": fx["time_last_update_utc"],
    }


def main():
    snapshot = fetch_snapshot()
    path = stores.MARKET_HISTORY_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = []
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    rows.append(snapshot)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(
        "[market] saved "
        f"gold=${snapshot['gold_usd_per_oz']:.2f}/oz, "
        f"silver=${snapshot['silver_usd_per_oz']:.3f}/oz, "
        f"USD/INR={snapshot['usd_inr']:.4f}"
    )


if __name__ == "__main__":
    main()
