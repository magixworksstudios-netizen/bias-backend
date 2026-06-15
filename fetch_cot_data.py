"""
B.I.A.S — FETCH COT DATA FROM CFTC
====================================
Fetches real Commitment of Traders data from the CFTC (US regulator).
Free data going back to 2004 for all major currency futures.

Published every Friday for prior Tuesday positions.

SETUP:
1. pip install requests pandas supabase python-dotenv
2. Run: python fetch_cot_data.py
"""

import os
import io
import zipfile
import requests
import pandas as pd
from dotenv import load_dotenv

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL", "https://xxxx.supabase.co")
SUPABASE_KEY = os.getenv("SUPABASE_ANON_KEY", "YOUR_KEY")

# ── CURRENCY FUTURES CONTRACT NAMES ───────────────────────────
# These are the exact names as they appear in CFTC COT reports
CURRENCY_MAP = {
    "EURO FX - CHICAGO MERCANTILE EXCHANGE":                  "EUR",
    "BRITISH POUND STERLING - CHICAGO MERCANTILE EXCHANGE":   "GBP",
    "JAPANESE YEN - CHICAGO MERCANTILE EXCHANGE":             "JPY",
    "SWISS FRANC - CHICAGO MERCANTILE EXCHANGE":              "CHF",
    "CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE":          "CAD",
    "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE":        "AUD",
    "NEW ZEALAND DOLLAR - CHICAGO MERCANTILE EXCHANGE":       "NZD",
    "U.S. DOLLAR INDEX - ICE FUTURES U.S.":                   "USD",
}

# ── CFTC HISTORICAL DATA URLS ──────────────────────────────────
# Annual ZIP files from CFTC — free, no API key needed
def get_cftc_url(year):
    return f"https://www.cftc.gov/files/dea/history/fut_fin_txt_{year}.zip"

def get_cftc_current_url():
    return "https://www.cftc.gov/dea/newcot/FinFutWk.txt"

# ── FETCH ONE YEAR OF COT DATA ─────────────────────────────────
def fetch_cot_year(year):
    """Download and parse one year of COT data from CFTC."""
    url = get_cftc_url(year)
    print(f"  Downloading {year} from CFTC...")
    try:
        r = requests.get(url, timeout=60)
        r.raise_for_status()
    except Exception as e:
        print(f"  ERROR downloading {year}: {e}")
        return pd.DataFrame()

    # Unzip in memory
    try:
        z = zipfile.ZipFile(io.BytesIO(r.content))
        txt_files = [f for f in z.namelist() if f.endswith(".txt")]
        if not txt_files:
            print(f"  No TXT files found in {year} ZIP")
            return pd.DataFrame()
        with z.open(txt_files[0]) as f:
            df = pd.read_csv(f, low_memory=False)
        print(f"  Got {len(df)} rows for {year}")
        return df
    except Exception as e:
        print(f"  ERROR parsing {year}: {e}")
        return pd.DataFrame()


def fetch_cot_current():
    """Fetch current week COT data."""
    print("  Downloading current week COT data...")
    try:
        r = requests.get(get_cftc_current_url(), timeout=30)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text), low_memory=False)
        print(f"  Got {len(df)} rows (current week)")
        return df
    except Exception as e:
        print(f"  ERROR: {e}")
        return pd.DataFrame()


def parse_cot_dataframe(df):
    """Extract currency futures rows and calculate positioning percentages."""
    if df.empty:
        return []

    # Standardise column names
    df.columns = [c.strip().upper().replace(" ", "_") for c in df.columns]

    # Filter to only currency futures
    if "MARKET_AND_EXCHANGE_NAMES" not in df.columns:
        # Try alternative column names
        name_col = next((c for c in df.columns if "MARKET" in c and "NAME" in c), None)
        if not name_col:
            print("  Could not find market name column")
            return []
        df = df.rename(columns={name_col: "MARKET_AND_EXCHANGE_NAMES"})

    df = df[df["MARKET_AND_EXCHANGE_NAMES"].str.upper().isin(CURRENCY_MAP.keys())]
    if df.empty:
        return []

    rows = []
    for _, row in df.iterrows():
        market_name = str(row.get("MARKET_AND_EXCHANGE_NAMES", "")).upper()
        currency    = CURRENCY_MAP.get(market_name)
        if not currency:
            continue

        # Get report date
        report_date_str = str(row.get("AS_OF_DATE_IN_FORM_YYMMDD", row.get("REPORT_DATE_AS_YYYY_MM_DD", "")))
        try:
            if len(report_date_str) == 6:
                dt = pd.to_datetime(report_date_str, format="%y%m%d")
            else:
                dt = pd.to_datetime(report_date_str)
            report_date = str(dt.date())
        except Exception:
            continue

        # Extract contract numbers
        def safe_int(val):
            try: return int(float(str(val).replace(",", "")))
            except: return 0

        # Column names vary by year — try multiple possibilities
        nc_long  = safe_int(row.get("NONCOMM_POSITIONS_LONG_ALL",  row.get("NONCOMM_LONG",  0)))
        nc_short = safe_int(row.get("NONCOMM_POSITIONS_SHORT_ALL", row.get("NONCOMM_SHORT", 0)))
        nr_long  = safe_int(row.get("NONREPT_POSITIONS_LONG_ALL",  row.get("NONREPT_LONG",  0)))
        nr_short = safe_int(row.get("NONREPT_POSITIONS_SHORT_ALL", row.get("NONREPT_SHORT", 0)))
        c_long   = safe_int(row.get("COMM_POSITIONS_LONG_ALL",     row.get("COMM_LONG",     0)))
        c_short  = safe_int(row.get("COMM_POSITIONS_SHORT_ALL",    row.get("COMM_SHORT",    0)))
        oi       = safe_int(row.get("OPEN_INTEREST_ALL",           row.get("OPEN_INTEREST", 0)))

        # Calculate percentages
        total_nc = nc_long + nc_short
        total_nr = nr_long + nr_short
        inst_long_pct   = round((nc_long  / total_nc * 100) if total_nc > 0 else 0, 2)
        inst_short_pct  = round((nc_short / total_nc * 100) if total_nc > 0 else 0, 2)
        retail_long_pct = round((nr_long  / total_nr * 100) if total_nr > 0 else 0, 2)
        retail_short_pct= round((nr_short / total_nr * 100) if total_nr > 0 else 0, 2)
        net_inst        = nc_long - nc_short

        # Determine bias
        if inst_long_pct > 60:
            bias = "Bullish"
            strength = "Strong" if inst_long_pct > 70 else "Moderate"
        elif inst_long_pct < 40:
            bias = "Bearish"
            strength = "Strong" if inst_long_pct < 30 else "Moderate"
        else:
            bias = "Neutral"
            strength = "Weak"

        # Extreme positioning
        if inst_long_pct > 80 or inst_long_pct < 20:
            strength = "Extreme"

        # Contrarian signal: retail heavily opposing institutions
        contrarian = (retail_long_pct > 60 and inst_long_pct < 40) or \
                     (retail_short_pct > 60 and inst_short_pct < 40)

        rows.append({
            "currency":          currency,
            "report_date":       report_date,
            "noncomm_long":      nc_long,
            "noncomm_short":     nc_short,
            "nonrep_long":       nr_long,
            "nonrep_short":      nr_short,
            "comm_long":         c_long,
            "comm_short":        c_short,
            "open_interest":     oi,
            "inst_long_pct":     inst_long_pct,
            "inst_short_pct":    inst_short_pct,
            "retail_long_pct":   retail_long_pct,
            "retail_short_pct":  retail_short_pct,
            "net_inst_contracts": net_inst,
            "bias":              bias,
            "bias_strength":     strength,
            "contrarian_signal": contrarian,
        })

    return rows


def upload_to_supabase(rows):
    """Upload COT rows to Supabase."""
    if not rows:
        print("  No rows to upload")
        return
    url     = f"{SUPABASE_URL}/rest/v1/cot_positioning"
    headers = {
        "apikey":        SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type":  "application/json",
        "Prefer":        "resolution=merge-duplicates",
    }
    batch_size = 500
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i+batch_size]
        r     = requests.post(url, json=batch, headers=headers, timeout=60)
        if r.status_code in [200, 201]:
            print(f"  Uploaded {len(batch)} rows (batch {i//batch_size+1})")
        else:
            print(f"  ERROR: {r.status_code} — {r.text[:200]}")


def calculate_weekly_changes(all_rows):
    """Add weekly_change column by comparing to prior week."""
    df = pd.DataFrame(all_rows)
    if df.empty:
        return all_rows
    df["report_date"] = pd.to_datetime(df["report_date"])
    df = df.sort_values(["currency", "report_date"])
    df["weekly_change"] = df.groupby("currency")["net_inst_contracts"].diff().fillna(0).astype(int)
    df["report_date"]   = df["report_date"].dt.strftime("%Y-%m-%d")
    return df.to_dict("records")


def main():
    print("B.I.A.S Historical Database — CFTC COT Data Fetcher")
    print("=" * 50)
    print("Fetching COT data 2004 → present (free from CFTC)")
    print("No API key needed for CFTC data.\n")

    os.makedirs("data", exist_ok=True)

    all_rows = []
    current_year = 2025

    # Fetch each year
    for year in range(2004, current_year + 1):
        df = fetch_cot_year(year)
        if not df.empty:
            rows = parse_cot_dataframe(df)
            all_rows.extend(rows)
            print(f"  Parsed {len(rows)} currency rows for {year}")

    # Also fetch current week
    df_current = fetch_cot_current()
    if not df_current.empty:
        rows = parse_cot_dataframe(df_current)
        all_rows.extend(rows)
        print(f"  Parsed {len(rows)} rows from current week")

    print(f"\nTotal COT rows: {len(all_rows)}")

    # Calculate weekly changes
    print("Calculating weekly changes...")
    all_rows = calculate_weekly_changes(all_rows)

    # Remove duplicates
    seen = set()
    unique_rows = []
    for row in all_rows:
        key = (row["currency"], row["report_date"])
        if key not in seen:
            seen.add(key)
            unique_rows.append(row)
    print(f"Unique rows after dedup: {len(unique_rows)}")

    # Save CSV backup
    df_out = pd.DataFrame(unique_rows)
    df_out.to_csv("data/cot_positioning.csv", index=False)
    print("Saved to data/cot_positioning.csv")

    # Upload to Supabase
    if SUPABASE_URL != "https://xxxx.supabase.co":
        print("\nUploading to Supabase...")
        upload_to_supabase(unique_rows)
        print("Done.")
    else:
        print("\nSupabase not configured — data saved to CSV only.")
        print("Set SUPABASE_URL and SUPABASE_ANON_KEY in .env to upload.")

    print("\n" + "=" * 50)
    print(f"COT data complete: {len(unique_rows)} weekly records")
    print("Covers 8 currencies (USD EUR GBP JPY AUD CAD CHF NZD) from 2004")


if __name__ == "__main__":
    main()
