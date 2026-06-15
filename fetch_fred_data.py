"""
B.I.A.S — FETCH HISTORICAL DATA FROM FRED API
==============================================
Fetches real historical economic data from the Federal Reserve (FRED)
and uploads directly to your Supabase database.

FREE data going back to 1960 for US indicators.

SETUP:
1. pip install requests pandas supabase python-dotenv
2. Get free FRED API key: https://fred.stlouisfed.org/docs/api/api_key.html
3. Create .env file with your keys (see bottom of this file)
4. Run: python fetch_fred_data.py
"""

import os
import requests
import pandas as pd
from datetime import datetime, date
from dotenv import load_dotenv

load_dotenv()

# ── YOUR KEYS (add these to .env file) ────────────────────────
FRED_API_KEY    = os.getenv("FRED_API_KEY", "YOUR_FRED_KEY_HERE")
SUPABASE_URL    = os.getenv("SUPABASE_URL", "https://xxxx.supabase.co")
SUPABASE_KEY    = os.getenv("SUPABASE_ANON_KEY", "YOUR_SUPABASE_ANON_KEY")

# ── FRED SERIES TO FETCH ───────────────────────────────────────
# Each entry: (series_id, series_name, country, currency, indicator, unit, impact)
FRED_SERIES = [
    # US Data
    ("CPIAUCSL",  "US CPI All Urban Consumers",         "US", "USD", "CPI",          "%",     "High"),
    ("CPILFESL",  "US Core CPI (ex Food & Energy)",     "US", "USD", "CORE_CPI",     "%",     "High"),
    ("PCEPI",     "US PCE Price Index",                 "US", "USD", "PCE",          "%",     "High"),
    ("PCEPILFE",  "US Core PCE Price Index",            "US", "USD", "CORE_PCE",     "%",     "High"),
    ("PAYEMS",    "US Nonfarm Payrolls",                "US", "USD", "NFP",          "K",     "High"),
    ("UNRATE",    "US Unemployment Rate",               "US", "USD", "UNEMPLOYMENT", "%",     "High"),
    ("GDP",       "US Gross Domestic Product",          "US", "USD", "GDP",          "B USD", "High"),
    ("GDPC1",     "US Real GDP",                       "US", "USD", "REAL_GDP",     "B USD", "High"),
    ("FEDFUNDS",  "Federal Funds Effective Rate",       "US", "USD", "FED_RATE",     "%",     "High"),
    ("DGS10",     "10-Year Treasury Yield",             "US", "USD", "TREASURY_10Y", "%",     "High"),
    ("RSAFS",     "US Advance Retail Sales",            "US", "USD", "RETAIL_SALES", "B USD", "Medium"),
    ("UMCSENT",   "US Consumer Sentiment (UMich)",      "US", "USD", "CONSUMER_SENT","Index", "Medium"),
    ("INDPRO",    "US Industrial Production Index",     "US", "USD", "INDUSTRIAL",   "Index", "Medium"),
    ("HOUST",     "US Housing Starts",                  "US", "USD", "HOUSING",      "K",     "Medium"),
    ("DEXUSEU",   "EUR/USD Exchange Rate",              "EU", "EUR", "FX_RATE",      "USD",   "Low"),
    ("DEXUSUK",   "GBP/USD Exchange Rate",              "UK", "GBP", "FX_RATE",      "USD",   "Low"),
    ("DEXJPUS",   "USD/JPY Exchange Rate",              "JP", "JPY", "FX_RATE",      "JPY",   "Low"),
    ("DEXUSAL",   "AUD/USD Exchange Rate",              "AU", "AUD", "FX_RATE",      "USD",   "Low"),
    ("DEXCAUS",   "CAD/USD Exchange Rate",              "CA", "CAD", "FX_RATE",      "USD",   "Low"),
    # Commodity prices (affect commodity currencies)
    ("WTISPLC",   "WTI Crude Oil Price",                "GL", "OIL", "WTI_CRUDE",    "USD",   "High"),
    ("GOLDAMGBD228NLBM", "Gold Price (London AM Fix)",  "GL", "XAU", "GOLD_PRICE",   "USD",   "High"),
]

# ── HELPER FUNCTIONS ───────────────────────────────────────────

def fetch_fred_series(series_id, start_date="2000-01-01"):
    """Fetch a single FRED data series."""
    url = "https://api.stlouisfed.org/fred/series/observations"
    params = {
        "series_id":       series_id,
        "api_key":         FRED_API_KEY,
        "file_type":       "json",
        "observation_start": start_date,
        "sort_order":      "asc",
    }
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    observations = data.get("observations", [])
    rows = []
    for obs in observations:
        try:
            val = float(obs["value"])
            rows.append({"date": obs["date"], "value": val})
        except (ValueError, KeyError):
            pass  # skip missing values
    return rows


def calculate_yoy_change(df, value_col="value"):
    """Calculate year-over-year % change."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date")
    df["yoy_change"] = df[value_col].pct_change(12) * 100  # 12 months for monthly data
    return df


def calculate_surprise(actual, forecast):
    """Calculate surprise and surprise percentage."""
    if forecast is None or forecast == 0:
        return None, None
    surprise = actual - forecast
    surprise_pct = (surprise / abs(forecast)) * 100
    return round(surprise, 4), round(surprise_pct, 2)


def get_bias_signal(indicator, surprise):
    """Determine bullish/bearish signal for the currency based on indicator and surprise."""
    if surprise is None:
        return "Neutral"
    bullish_indicators  = ["CPI", "CORE_CPI", "NFP", "GDP", "REAL_GDP", "RETAIL_SALES", "INDUSTRIAL"]
    bearish_on_high     = []  # indicators where higher = bearish (e.g. unemployment)
    neutral_indicators  = ["FX_RATE", "TREASURY_10Y"]
    if indicator == "UNEMPLOYMENT":
        return "Bearish" if surprise > 0 else ("Bullish" if surprise < 0 else "Neutral")
    if indicator in bullish_indicators:
        return "Bullish" if surprise > 0 else ("Bearish" if surprise < 0 else "Neutral")
    return "Neutral"


def upload_to_supabase(table, rows):
    """Upload rows to Supabase table via REST API."""
    if not rows:
        print(f"  No rows to upload for {table}")
        return
    url     = f"{SUPABASE_URL}/rest/v1/{table}"
    headers = {
        "apikey":        SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type":  "application/json",
        "Prefer":        "resolution=merge-duplicates",  # upsert — won't duplicate
    }
    # Upload in batches of 500
    batch_size = 500
    total_uploaded = 0
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i+batch_size]
        r = requests.post(url, json=batch, headers=headers, timeout=60)
        if r.status_code in [200, 201]:
            total_uploaded += len(batch)
            print(f"  Uploaded batch {i//batch_size + 1}: {len(batch)} rows")
        else:
            print(f"  ERROR uploading batch: {r.status_code} — {r.text[:200]}")
    print(f"  Total uploaded: {total_uploaded} rows")


def save_to_csv(rows, filename):
    """Also save to CSV as backup."""
    df = pd.DataFrame(rows)
    df.to_csv(f"data/{filename}", index=False)
    print(f"  Saved to data/{filename}")


# ── MAIN FETCH FUNCTIONS ───────────────────────────────────────

def fetch_and_store_fred_series():
    """Fetch all FRED series and store in fred_series table."""
    print("\n=== FETCHING FRED SERIES DATA ===")
    all_rows = []
    for series_id, name, country, currency, indicator, unit, impact in FRED_SERIES:
        print(f"Fetching {series_id} — {name}...")
        try:
            raw = fetch_fred_series(series_id)
            for obs in raw:
                all_rows.append({
                    "series_id":   series_id,
                    "series_name": name,
                    "country":     country,
                    "currency":    currency,
                    "indicator":   indicator,
                    "data_date":   obs["date"],
                    "value":       obs["value"],
                    "unit":        unit,
                    "frequency":   "Monthly",
                })
            print(f"  Got {len(raw)} observations")
        except Exception as e:
            print(f"  ERROR: {e}")
    print(f"\nTotal observations: {len(all_rows)}")
    upload_to_supabase("fred_series", all_rows)
    save_to_csv(all_rows, "fred_series.csv")


def fetch_and_store_us_cpi():
    """Fetch US CPI and store as economic_releases with YoY change."""
    print("\n=== FETCHING US CPI ===")
    raw = fetch_fred_series("CPIAUCSL")
    df  = pd.DataFrame(raw)
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date")
    df["yoy_pct"] = df["value"].pct_change(12) * 100
    df["mom_pct"] = df["value"].pct_change(1) * 100
    rows = []
    for _, row in df.iterrows():
        if pd.isna(row["yoy_pct"]):
            continue
        rows.append({
            "country":      "US",
            "currency":     "USD",
            "indicator":    "CPI",
            "release_date": str(row["date"].date()),
            "period_label": row["date"].strftime("%b %Y"),
            "actual":       round(row["yoy_pct"], 3),
            "previous":     None,
            "unit":         "% YoY",
            "impact":       "High",
        })
    print(f"Prepared {len(rows)} CPI rows")
    upload_to_supabase("economic_releases", rows)
    save_to_csv(rows, "us_cpi.csv")


def fetch_and_store_us_nfp():
    """Fetch US Nonfarm Payrolls and store as economic_releases."""
    print("\n=== FETCHING US NFP ===")
    raw = fetch_fred_series("PAYEMS")
    df  = pd.DataFrame(raw)
    df["date"]   = pd.to_datetime(df["date"])
    df           = df.sort_values("date")
    df["change"] = df["value"].diff() * 1000  # PAYEMS is in thousands, convert to actual jobs

    rows = []
    for _, row in df.iterrows():
        if pd.isna(row["change"]):
            continue
        rows.append({
            "country":      "US",
            "currency":     "USD",
            "indicator":    "NFP",
            "release_date": str(row["date"].date()),
            "period_label": row["date"].strftime("%b %Y"),
            "actual":       round(row["change"] / 1000, 1),  # back to thousands
            "unit":         "K jobs",
            "impact":       "High",
            "bias_signal":  "Bullish" if row["change"] > 0 else "Bearish",
        })
    print(f"Prepared {len(rows)} NFP rows")
    upload_to_supabase("economic_releases", rows)
    save_to_csv(rows, "us_nfp.csv")


def fetch_and_store_fed_rate():
    """Fetch Fed Funds Rate history."""
    print("\n=== FETCHING FED FUNDS RATE ===")
    raw = fetch_fred_series("FEDFUNDS")
    df  = pd.DataFrame(raw)
    df["date"]   = pd.to_datetime(df["date"])
    df           = df.sort_values("date")
    df["change"] = df["value"].diff()

    rows = []
    prev_rate = None
    for _, row in df.iterrows():
        change_bps = round(row["change"] * 100) if not pd.isna(row["change"]) else 0
        if abs(change_bps) >= 10:  # Only record actual decisions (not noise)
            decision = "Hike" if change_bps > 0 else "Cut"
            tone = "Hawkish" if change_bps > 0 else "Dovish"
            rows.append({
                "central_bank":   "Fed",
                "currency":       "USD",
                "decision_date":  str(row["date"].date()),
                "rate_before":    round(prev_rate, 3) if prev_rate else None,
                "rate_after":     round(row["value"], 3),
                "change_bps":     change_bps,
                "decision":       decision,
                "statement_tone": tone,
            })
        prev_rate = row["value"]

    print(f"Prepared {len(rows)} Fed rate decision rows")
    upload_to_supabase("central_bank_decisions", rows)
    save_to_csv(rows, "fed_rate_decisions.csv")


def fetch_and_store_gdp():
    """Fetch US GDP quarterly data."""
    print("\n=== FETCHING US GDP ===")
    raw = fetch_fred_series("GDPC1")  # Real GDP, quarterly
    df  = pd.DataFrame(raw)
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date")
    df["qoq_pct"] = df["value"].pct_change(1) * 100   # Quarter over quarter
    df["yoy_pct"] = df["value"].pct_change(4) * 100   # Year over year

    rows = []
    for _, row in df.iterrows():
        if pd.isna(row["qoq_pct"]):
            continue
        q = (row["date"].month - 1) // 3 + 1
        rows.append({
            "country":      "US",
            "currency":     "USD",
            "indicator":    "GDP",
            "release_date": str(row["date"].date()),
            "period_label": f"Q{q} {row['date'].year}",
            "actual":       round(row["qoq_pct"], 3),
            "unit":         "% QoQ",
            "impact":       "High",
            "bias_signal":  "Bullish" if row["qoq_pct"] > 0 else "Bearish",
        })
    print(f"Prepared {len(rows)} GDP rows")
    upload_to_supabase("economic_releases", rows)
    save_to_csv(rows, "us_gdp.csv")


# ── RUN ALL FETCHES ────────────────────────────────────────────

def main():
    print("B.I.A.S Historical Database — FRED Data Fetcher")
    print("=" * 50)

    # Create output folder
    os.makedirs("data", exist_ok=True)

    print("\nStarting data fetch from FRED API...")
    print(f"FRED Key: {'SET' if FRED_API_KEY != 'YOUR_FRED_KEY_HERE' else 'NOT SET — get free key at fred.stlouisfed.org'}")
    print(f"Supabase: {'SET' if 'supabase.co' in SUPABASE_URL else 'NOT SET'}")

    if FRED_API_KEY == "YOUR_FRED_KEY_HERE":
        print("\nERROR: Set your FRED API key in .env file first!")
        print("Get free key at: https://fred.stlouisfed.org/docs/api/api_key.html")
        return

    fetch_and_store_fred_series()   # All raw series
    fetch_and_store_us_cpi()        # CPI formatted as economic releases
    fetch_and_store_us_nfp()        # NFP formatted as economic releases
    fetch_and_store_fed_rate()      # Fed rate decisions
    fetch_and_store_gdp()           # GDP quarterly

    print("\n" + "=" * 50)
    print("DONE. All data fetched and uploaded to Supabase.")
    print("CSV backups saved to the data/ folder.")
    print("\nNext: Run fetch_cot_data.py for COT positioning history.")


if __name__ == "__main__":
    main()


# ── .env FILE TEMPLATE ────────────────────────────────────────
"""
Create a file called .env in the same folder as this script.
Copy and paste these lines into it, replacing with your real values:

FRED_API_KEY=abcdef1234567890abcdef1234567890
SUPABASE_URL=https://xxxxxxxxxxxx.supabase.co
SUPABASE_ANON_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...

How to get your keys:
- FRED: https://fred.stlouisfed.org/docs/api/api_key.html  (free, instant)
- Supabase URL + Key: Supabase project → Settings → API → Project URL and anon key
"""
