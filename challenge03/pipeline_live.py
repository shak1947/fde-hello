"""
Challenge 03: 24-Hour Live Multi-Feed Incremental Pipeline (Zero Mock Server)
-----------------------------------------------------------------------------
Real public REST APIs with live changing data -> Snowflake Incremental MERGE -> Power BI:

  1. Expanded SEC EDGAR (data.sec.gov, no key):
       - 15 companies: annual 10-K + quarterly 10-Q financials back to 2019
       - Live recent filings stream (8-K, Form 4, 10-Q, 10-K)
  2. Finnhub (finnhub.io, free key in .env):
       - Live equity quotes (mark-to-market) + 24/7 company news + profiles
  3. Coinbase (api.coinbase.com + api.exchange.coinbase.com, no key):
       - 24/7 live BTC-USD & ETH-USD spot/buy/sell/spread + 24h volume/OHLC

Patterns demonstrated:
  - True Snowflake incremental MERGE (updates restatements, deduplicates news/filings)
  - Source-time watermarks + lookback buffer (RAW.CH03_WATERMARKS)
  - Fast tick vs. slow feed cadence (crypto/quotes every run, heavy SEC XBRL hourly)
  - Built-in 24-hour continuous loop OR GitHub Actions cloud cron

Usage:
  python pipeline_live.py --dry-run                           # test APIs locally
  python pipeline_live.py                                     # single run into Snowflake
  python pipeline_live.py --loop --interval-minutes 10 --hours 24  # 24h live run
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

BASE_DIR = Path(__file__).resolve().parent
CH02_DIR = BASE_DIR.parent / "challenge02"
SQL_DIR = BASE_DIR / "sql"

# Load challenge03/.env first, then fall back to challenge02/.env for Snowflake creds
load_dotenv(BASE_DIR / ".env")
load_dotenv(CH02_DIR / ".env", override=False)

# 15 Real Public Companies (PE-style compounders + liquid large-caps for rich 24/7 news & filings)
COMPANIES: dict[str, str] = {
    "FAST": "0000815556",  # Fastenal (Industrial Distribution)
    "ROL":  "0000084839",  # Rollins (Commercial Services)
    "POOL": "0000945841",  # Pool Corp (Specialty Distribution)
    "GGG":  "0000042888",  # Graco (Precision Manufacturing)
    "WSO":  "0000105016",  # Watsco (HVAC Distribution)
    "CTAS": "0000723254",  # Cintas (Business Services)
    "ORLY": "0000898173",  # O'Reilly Auto Parts (Retail Distribution)
    "IDXX": "0000874716",  # IDEXX Labs (Healthcare Diagnostics)
    "HD":   "0000354950",  # Home Depot (Home Improvement)
    "COST": "0000909832",  # Costco (Consumer Staples)
    "MSFT": "0000789019",  # Microsoft (Enterprise Software)
    "AAPL": "0000320193",  # Apple (Consumer Tech)
    "V":    "0001403161",  # Visa (Payments)
    "UNH":  "0000731766",  # UnitedHealth (Healthcare)
    "JPM":  "0000019617",  # JPMorgan Chase (Financials)
}

CRYPTO_PAIRS = ["BTC-USD", "ETH-USD"]

XBRL_TAGS: dict[str, list[str]] = {
    "revenue_usd": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "InterestAndDividendIncomeOperating",
    ],
    "operating_income_usd": ["OperatingIncomeLoss"],
    "net_income_usd": ["NetIncomeLoss", "ProfitLoss"],
    "cash_usd": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsAndShortTermInvestments"],
    "total_assets_usd": ["Assets"],
}
DURATION_COLS = {"revenue_usd", "operating_income_usd", "net_income_usd"}


class RunMetrics:
    def __init__(self) -> None:
        self.retry_429_count = 0


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def http_get_json(
    session: requests.Session,
    url: str,
    headers: Optional[dict[str, str]] = None,
    params: Optional[dict[str, Any]] = None,
    metrics: Optional[RunMetrics] = None,
    max_attempts: int = 4,
    timeout: int = 25,
) -> Any:
    for attempt in range(1, max_attempts + 1):
        resp = session.get(url, headers=headers, params=params, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code == 429:
            if metrics:
                metrics.retry_429_count += 1
            wait = float(resp.headers.get("Retry-After", str(min(2 ** attempt, 15))))
            console.print(f"  [yellow]429 Rate Limit[/yellow] {url} -> sleeping {wait:.1f}s")
            time.sleep(wait)
            continue
        if resp.status_code in (500, 502, 503, 504) and attempt < max_attempts:
            time.sleep(min(2 ** attempt, 10))
            continue
        raise RuntimeError(f"HTTP {resp.status_code} on {url}: {resp.text[:200]}")
    raise RuntimeError(f"Exhausted retries calling {url}")


# ---------------------------------------------------------------------------
# FEED 1: Expanded SEC EDGAR (15 companies, 10-K + 10-Q + recent filings)
# ---------------------------------------------------------------------------

def _extract_sec_periods(
    us_gaap: dict[str, Any],
    tags: list[str],
    is_duration: bool,
    min_year: int = 2019,
) -> dict[tuple[str, str, str], tuple[str, int, float]]:
    """
    Returns {(form_type, period_end_date, fiscal_period): (filed_date, fiscal_year, value)}
    Extracts BOTH annual 10-K (340-385d) AND single-quarter 10-Q (75-105d) so YTD values don't mix.
    """
    found: dict[tuple[str, str, str], tuple[str, int, float]] = {}
    for tag in tags:
        entries = us_gaap.get(tag, {}).get("units", {}).get("USD", [])
        if not entries:
            continue
        hit = False
        for e in entries:
            form = e.get("form", "")
            if form not in ("10-K", "10-Q", "10-K/A", "10-Q/A"):
                continue
            end_str = e.get("end")
            val = e.get("val")
            if not end_str or val is None:
                continue
            fy = int(end_str[:4])
            if fy < min_year:
                continue

            is_annual = form.startswith("10-K")
            if is_duration:
                start_str = e.get("start")
                if not start_str:
                    continue
                days = (date.fromisoformat(end_str) - date.fromisoformat(start_str)).days
                if is_annual and not (340 <= days <= 385):
                    continue
                if not is_annual and not (75 <= days <= 108):
                    continue

            fp = "FY" if is_annual else (e.get("fp") or "Q")
            if not is_annual and fp not in ("Q1", "Q2", "Q3", "Q4"):
                month = int(end_str[5:7])
                fp = f"Q{(month - 1) // 3 + 1}"

            filed = e.get("filed", "")
            key = (form[:4], end_str, fp)  # normalize 10-K/A onto 10-K key so amendments UPDATE!
            prev = found.get(key)
            if prev is None or filed >= prev[0]:
                found[key] = (filed, fy, float(val))
                hit = True
        if hit:
            break
    return found


def extract_sec_edgar(
    session: requests.Session,
    run_id: str,
    now_ts: str,
    metrics: RunMetrics,
    max_filings_per_company: int = 35,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ua = os.getenv("SEC_USER_AGENT", "FinanceFDELab fde.lab@example.com")
    headers = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate", "Accept": "application/json"}

    fin_rows: list[dict[str, Any]] = []
    filing_rows: list[dict[str, Any]] = []

    console.print(f"\n[bold cyan]Feed 1: SEC EDGAR (15 companies: 10-K + 10-Q + live filings)[/bold cyan]")

    for ticker, cik in COMPANIES.items():
        sub = http_get_json(session, f"https://data.sec.gov/submissions/CIK{cik}.json", headers=headers, metrics=metrics)
        time.sleep(0.13)
        facts = http_get_json(session, f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", headers=headers, metrics=metrics)
        time.sleep(0.13)

        entity_name = sub.get("name", ticker)
        us_gaap = facts.get("facts", {}).get("us-gaap", {})

        # 1A: Multi-period 10-K & 10-Q financials
        series = {
            col: _extract_sec_periods(us_gaap, tags, is_duration=(col in DURATION_COLS))
            for col, tags in XBRL_TAGS.items()
        }
        all_keys = set()
        for s in series.values():
            all_keys.update(s.keys())

        co_fin_count = 0
        for form_type, period_end, fp in sorted(all_keys):
            rev_entry = series["revenue_usd"].get((form_type, period_end, fp))
            if rev_entry is None:
                continue
            filed_date, fy, rev_val = rev_entry
            fin_rows.append({
                "cik": cik,
                "ticker": ticker,
                "entity_name": entity_name,
                "form_type": form_type,
                "fiscal_year": fy,
                "fiscal_period": fp,
                "period_end_date": period_end,
                "filed_date": filed_date or None,
                "revenue_usd": rev_val,
                "operating_income_usd": series["operating_income_usd"].get((form_type, period_end, fp), (None, None, None))[2],
                "net_income_usd": series["net_income_usd"].get((form_type, period_end, fp), (None, None, None))[2],
                "cash_usd": series["cash_usd"].get((form_type, period_end, fp), (None, None, None))[2],
                "total_assets_usd": series["total_assets_usd"].get((form_type, period_end, fp), (None, None, None))[2],
                "run_id": run_id,
                "loaded_at_utc": now_ts,
            })
            co_fin_count += 1

        # 1B: Recent live filings stream (8-K, Form 4, 10-Q, 10-K, etc.)
        recent = sub.get("filings", {}).get("recent", {})
        accs = recent.get("accessionNumber", [])[:max_filings_per_company]
        forms = recent.get("form", [])
        fdates = recent.get("filingDate", [])
        rdates = recent.get("reportDate", [])
        descs = recent.get("primaryDocDescription", [])
        for i, acc in enumerate(accs):
            filing_rows.append({
                "accession_number": acc,
                "cik": cik,
                "ticker": ticker,
                "form_type": forms[i] if i < len(forms) else None,
                "filing_date": fdates[i] if i < len(fdates) and fdates[i] else None,
                "report_date": rdates[i] if i < len(rdates) and rdates[i] else None,
                "primary_doc_desc": (descs[i] if i < len(descs) else "")[:290],
                "run_id": run_id,
                "loaded_at_utc": now_ts,
            })

        console.print(f"  [green]OK[/green] {ticker:<5} | {co_fin_count:>2} 10-K/10-Q periods | {len(accs)} recent filings")

    return fin_rows, filing_rows


# ---------------------------------------------------------------------------
# FEED 2: Finnhub (Live Quotes + 24/7 Company News + Profiles)
# ---------------------------------------------------------------------------

def extract_finnhub(
    session: requests.Session,
    run_id: str,
    now_ts: str,
    metrics: RunMetrics,
    news_from_date: str,
    fetch_profiles: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    api_key = (os.getenv("FINNHUB_API_KEY") or "").strip()
    if not api_key:
        console.print("\n[yellow]Feed 2: Finnhub skipped (set FINNHUB_API_KEY in challenge03/.env to enable).[/yellow]")
        return [], [], []

    console.print(f"\n[bold cyan]Feed 2: Finnhub (live quotes + 24/7 news since {news_from_date})[/bold cyan]")
    headers = {"X-Finnhub-Token": api_key}
    today_str = date.today().isoformat()

    quotes: list[dict[str, Any]] = []
    news: list[dict[str, Any]] = []
    profiles: list[dict[str, Any]] = []

    for ticker in COMPANIES:
        # 2A: Live Quote
        q = http_get_json(session, "https://finnhub.io/api/v1/quote", headers=headers, params={"symbol": ticker}, metrics=metrics)
        if q and q.get("c"):
            qts = datetime.fromtimestamp(q["t"], tz=timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds") if q.get("t") else now_ts
            quotes.append({
                "tick_id": f"{run_id}-{ticker}",
                "ticker": ticker,
                "price_usd": q.get("c"),
                "change_usd": q.get("d"),
                "change_pct": q.get("dp"),
                "day_high_usd": q.get("h"),
                "day_low_usd": q.get("l"),
                "open_usd": q.get("o"),
                "prev_close_usd": q.get("pc"),
                "quote_ts_utc": qts,
                "captured_at_utc": now_ts,
                "run_id": run_id,
            })
        time.sleep(0.35)  # Stay well below 60 req/min free limit

        # 2B: Live 24/7 Company News (incremental with lookback buffer)
        n_items = http_get_json(
            session,
            "https://finnhub.io/api/v1/company-news",
            headers=headers,
            params={"symbol": ticker, "from": news_from_date, "to": today_str},
            metrics=metrics,
        )
        for item in (n_items or [])[:15]:
            if not item.get("id"):
                continue
            pub_ts = datetime.fromtimestamp(item["datetime"], tz=timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds") if item.get("datetime") else now_ts
            news.append({
                "news_id": int(item["id"]),
                "ticker": ticker,
                "published_at_utc": pub_ts,
                "source_name": (item.get("source") or "")[:95],
                "headline": (item.get("headline") or "")[:490],
                "category": (item.get("category") or "")[:45],
                "url": (item.get("url") or "")[:990],
                "run_id": run_id,
                "loaded_at_utc": now_ts,
            })
        time.sleep(0.35)

        # 2C: Company Profile (first run or hourly)
        if fetch_profiles:
            p = http_get_json(session, "https://finnhub.io/api/v1/stock/profile2", headers=headers, params={"symbol": ticker}, metrics=metrics)
            if p and p.get("name"):
                profiles.append({
                    "ticker": ticker,
                    "company_name": (p.get("name") or "")[:195],
                    "finnhub_industry": (p.get("finnhubIndustry") or "")[:95],
                    "country": (p.get("country") or "")[:18],
                    "market_cap_musd": p.get("marketCapitalization"),
                    "shares_out_m": p.get("shareOutstanding"),
                    "ipo_date": p.get("ipo") or None,
                    "run_id": run_id,
                    "loaded_at_utc": now_ts,
                })
            time.sleep(0.35)

    console.print(f"  [green]OK[/green] Finnhub: {len(quotes)} live quotes | {len(news)} news items | {len(profiles)} profiles")
    return quotes, news, profiles


# ---------------------------------------------------------------------------
# FEED 3: Coinbase 24/7 Live Crypto (BTC-USD & ETH-USD, no API key)
# ---------------------------------------------------------------------------

def extract_coinbase(
    session: requests.Session,
    run_id: str,
    now_ts: str,
    metrics: RunMetrics,
) -> list[dict[str, Any]]:
    console.print(f"\n[bold cyan]Feed 3: Coinbase 24/7 Live Ticks (BTC-USD & ETH-USD)[/bold cyan]")
    ticks: list[dict[str, Any]] = []

    for pair in CRYPTO_PAIRS:
        spot = float(http_get_json(session, f"https://api.coinbase.com/v2/prices/{pair}/spot", metrics=metrics)["data"]["amount"])
        buy = float(http_get_json(session, f"https://api.coinbase.com/v2/prices/{pair}/buy", metrics=metrics)["data"]["amount"])
        sell = float(http_get_json(session, f"https://api.coinbase.com/v2/prices/{pair}/sell", metrics=metrics)["data"]["amount"])
        spread_bps = round(((buy - sell) / spot) * 10_000, 2) if spot else 0.0

        # 24h OHLC + Volume from Coinbase Exchange public stats endpoint
        stats = http_get_json(session, f"https://api.exchange.coinbase.com/products/{pair}/stats", metrics=metrics)
        ticks.append({
            "tick_id": f"{run_id}-{pair}",
            "product_id": pair,
            "spot_price_usd": spot,
            "buy_price_usd": buy,
            "sell_price_usd": sell,
            "spread_bps": spread_bps,
            "open_24h_usd": float(stats["open"]),
            "high_24h_usd": float(stats["high"]),
            "low_24h_usd": float(stats["low"]),
            "volume_24h": float(stats["volume"]),
            "captured_at_utc": now_ts,
            "run_id": run_id,
        })
        console.print(f"  [green]OK[/green] {pair:<7} spot=${spot:,.2f} | spread={spread_bps:.1f} bps | 24h vol={float(stats['volume']):,.1f}")

    return ticks


# ---------------------------------------------------------------------------
# Snowflake Incremental MERGE & Watermark Helpers
# ---------------------------------------------------------------------------

def _connect_snowflake():
    import snowflake.connector

    account = (os.getenv("SNOWFLAKE_ACCOUNT") or "").strip()
    user = (os.getenv("SNOWFLAKE_USER") or "").strip()
    if not account or not user:
        raise RuntimeError("Missing SNOWFLAKE_ACCOUNT or SNOWFLAKE_USER in .env")

    key_env = (os.getenv("SNOWFLAKE_PRIVATE_KEY_FILE") or "").strip()
    candidates = [Path(key_env)] if key_env else [BASE_DIR / "rsa_key.p8", CH02_DIR / "rsa_key.p8"]
    key_path = next((p for p in candidates if p.exists()), None)
    if not key_path:
        raise RuntimeError("Could not find rsa_key.p8 in challenge03/ or challenge02/.")

    return snowflake.connector.connect(
        account=account,
        user=user,
        authenticator="SNOWFLAKE_JWT",
        private_key_file=str(key_path),
        warehouse=(os.getenv("SNOWFLAKE_WAREHOUSE") or "FDE_WH").strip(),
        database=(os.getenv("SNOWFLAKE_DATABASE") or "FDE_LAB").strip(),
        role=(os.getenv("SNOWFLAKE_ROLE") or "SNOWFLAKE_INTELLIGENCE_ADMIN").strip(),
    )


def _exec_sql_file(cur: Any, path: Path) -> None:
    for stmt in path.read_text(encoding="utf-8").split(";"):
        cleaned = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        if cleaned:
            cur.execute(cleaned)


def _get_watermark(cur: Any, source_name: str, default_days_ago: int = 3) -> tuple[str, int]:
    cur.execute(
        "SELECT last_watermark, lookback_days FROM RAW.CH03_WATERMARKS WHERE source_name = %s",
        (source_name,),
    )
    row = cur.fetchone()
    if row and row[0]:
        return str(row[0]), int(row[1] or 1)
    return (date.today() - timedelta(days=default_days_ago)).isoformat(), 1


def _upsert_watermark(cur: Any, source_name: str, new_wm: str, lookback_days: int, run_id: str, now_ts: str) -> None:
    cur.execute(
        """
        MERGE INTO RAW.CH03_WATERMARKS t
        USING (SELECT %s AS source_name, %s AS last_watermark, %s AS lookback_days, %s AS last_run_id, %s AS updated_at_utc) s
        ON t.source_name = s.source_name
        WHEN MATCHED THEN UPDATE SET
            last_watermark = s.last_watermark,
            lookback_days = s.lookback_days,
            last_run_id = s.last_run_id,
            updated_at_utc = s.updated_at_utc
        WHEN NOT MATCHED THEN INSERT (source_name, last_watermark, lookback_days, last_run_id, updated_at_utc)
        VALUES (s.source_name, s.last_watermark, s.lookback_days, s.last_run_id, s.updated_at_utc)
        """,
        (source_name, new_wm, lookback_days, run_id, now_ts),
    )


def _merge_rows(
    cur: Any,
    target_table: str,
    rows: list[dict[str, Any]],
    columns: list[str],
    key_columns: list[str],
) -> int:
    """True Snowflake Incremental MERGE via TEMP staging table (updates changed rows, inserts new rows)."""
    if not rows:
        return 0
    tmp_name = f"TMP_{target_table.split('.')[-1]}_{uuid.uuid4().hex[:6].upper()}"
    cur.execute(f"CREATE TEMPORARY TABLE {tmp_name} LIKE {target_table}")

    placeholders = ", ".join(["%s"] * len(columns))
    col_list = ", ".join(columns)
    cur.executemany(
        f"INSERT INTO {tmp_name} ({col_list}) VALUES ({placeholders})",
        [tuple(r.get(c) for c in columns) for r in rows],
    )

    # Deduplicate source batch on key columns before MERGE (prevents Snowflake duplicate-merge errors!)
    key_list = ", ".join(key_columns)
    on_clause = " AND ".join(f"t.{k} = s.{k}" for k in key_columns)
    non_keys = [c for c in columns if c not in key_columns]
    update_clause = ", ".join(f"t.{c} = s.{c}" for c in non_keys)
    src_cols = ", ".join(f"s.{c}" for c in columns)

    merge_sql = f"""
        MERGE INTO {target_table} t
        USING (
            SELECT * FROM {tmp_name}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY {key_list} ORDER BY 1) = 1
        ) s
        ON {on_clause}
        WHEN MATCHED THEN UPDATE SET {update_clause}
        WHEN NOT MATCHED THEN INSERT ({col_list}) VALUES ({src_cols})
    """
    cur.execute(merge_sql)
    cur.execute(f"DROP TABLE IF EXISTS {tmp_name}")
    return len(rows)


def _append_rows(cur: Any, target_table: str, rows: list[dict[str, Any]], columns: list[str]) -> int:
    if not rows:
        return 0
    placeholders = ", ".join(["%s"] * len(columns))
    col_list = ", ".join(columns)
    cur.executemany(
        f"INSERT INTO {target_table} ({col_list}) VALUES ({placeholders})",
        [tuple(r.get(c) for c in columns) for r in rows],
    )
    return len(rows)


# ---------------------------------------------------------------------------
# Single Run Orchestration
# ---------------------------------------------------------------------------

def run_once(
    dry_run: bool = False,
    include_sec: bool = True,
    fetch_profiles: bool = True,
    raw_only: bool = False,
) -> None:
    run_id = f"ch03-{utc_now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}"
    t0 = time.time()
    started = utc_now()
    now_ts = started.isoformat(sep=" ", timespec="seconds")
    metrics = RunMetrics()

    console.print(Panel(f"Challenge 03 Live Pipeline | {run_id} | SEC={'ON' if include_sec else 'SKIP'}", style="bold blue", expand=False))

    session = requests.Session()
    conn = None
    cur = None

    # Default lookback window for Finnhub news (overridden from Snowflake watermark if live)
    news_from = (date.today() - timedelta(days=2)).isoformat()

    if not dry_run:
        conn = _connect_snowflake()
        cur = conn.cursor()
        _exec_sql_file(cur, SQL_DIR / "ddl_ch03.sql")
        cur.execute(
            "INSERT INTO RAW.CH03_RUN_LOG (run_id, started_at_utc, status, retry_429_count) VALUES (%s, %s, 'RUNNING', 0)",
            (run_id, now_ts),
        )
        wm_date, lookback = _get_watermark(cur, "FINNHUB_NEWS", default_days_ago=3)
        news_from = (date.fromisoformat(wm_date[:10]) - timedelta(days=lookback)).isoformat()

    try:
        sec_fin, sec_filings = extract_sec_edgar(session, run_id, now_ts, metrics) if include_sec else ([], [])
        fh_quotes, fh_news, fh_profiles = extract_finnhub(session, run_id, now_ts, metrics, news_from_date=news_from, fetch_profiles=fetch_profiles)
        cb_ticks = extract_coinbase(session, run_id, now_ts, metrics)

        if dry_run:
            tbl = Table(title="Dry-Run Summary (Live Public APIs)")
            tbl.add_column("Feed", style="cyan")
            tbl.add_column("Rows Extracted", justify="right", style="green")
            tbl.add_row("SEC EDGAR 10-K/10-Q Financials", str(len(sec_fin)))
            tbl.add_row("SEC EDGAR Recent Filings", str(len(sec_filings)))
            tbl.add_row("Finnhub Live Quotes", str(len(fh_quotes)))
            tbl.add_row("Finnhub 24/7 News", str(len(fh_news)))
            tbl.add_row("Coinbase BTC/ETH Live Ticks", str(len(cb_ticks)))
            console.print(tbl)
            return

        console.print("\n[bold cyan]Loading into Snowflake via Incremental MERGE + Append...[/bold cyan]")
        sec_fin_n = _merge_rows(
            cur, "RAW.CH03_SEC_FINANCIALS", sec_fin,
            ["cik", "ticker", "entity_name", "form_type", "fiscal_year", "fiscal_period", "period_end_date",
             "filed_date", "revenue_usd", "operating_income_usd", "net_income_usd", "cash_usd", "total_assets_usd",
             "run_id", "loaded_at_utc"],
            key_columns=["cik", "form_type", "period_end_date", "fiscal_period"],
        )
        sec_fil_n = _merge_rows(
            cur, "RAW.CH03_SEC_FILINGS", sec_filings,
            ["accession_number", "cik", "ticker", "form_type", "filing_date", "report_date",
             "primary_doc_desc", "run_id", "loaded_at_utc"],
            key_columns=["accession_number"],
        )
        fh_q_n = _append_rows(
            cur, "RAW.CH03_FINNHUB_QUOTES", fh_quotes,
            ["tick_id", "ticker", "price_usd", "change_usd", "change_pct", "day_high_usd", "day_low_usd",
             "open_usd", "prev_close_usd", "quote_ts_utc", "captured_at_utc", "run_id"],
        )
        fh_n_n = _merge_rows(
            cur, "RAW.CH03_FINNHUB_NEWS", fh_news,
            ["news_id", "ticker", "published_at_utc", "source_name", "headline", "category", "url", "run_id", "loaded_at_utc"],
            key_columns=["news_id"],
        )
        _merge_rows(
            cur, "RAW.CH03_FINNHUB_PROFILES", fh_profiles,
            ["ticker", "company_name", "finnhub_industry", "country", "market_cap_musd", "shares_out_m",
             "ipo_date", "run_id", "loaded_at_utc"],
            key_columns=["ticker"],
        )
        cb_n = _append_rows(
            cur, "RAW.CH03_COINBASE_TICKS", cb_ticks,
            ["tick_id", "product_id", "spot_price_usd", "buy_price_usd", "sell_price_usd", "spread_bps",
             "open_24h_usd", "high_24h_usd", "low_24h_usd", "volume_24h", "captured_at_utc", "run_id"],
        )

        # Advance watermarks using MAX(source timestamp), NOT local clock!
        if fh_news:
            max_news_dt = max(r["published_at_utc"][:10] for r in fh_news if r.get("published_at_utc"))
            _upsert_watermark(cur, "FINNHUB_NEWS", max_news_dt, lookback_days=1, run_id=run_id, now_ts=now_ts)
        if sec_filings:
            max_sec_dt = max((r["filing_date"] for r in sec_filings if r.get("filing_date")), default=date.today().isoformat())
            _upsert_watermark(cur, "SEC_EDGAR", max_sec_dt, lookback_days=3, run_id=run_id, now_ts=now_ts)
        _upsert_watermark(cur, "COINBASE_TICKS", now_ts, lookback_days=0, run_id=run_id, now_ts=now_ts)

        if not raw_only:
            _exec_sql_file(cur, SQL_DIR / "transform_ch03.sql")
        else:
            console.print("  [dim]--raw-only set: skipping raw SQL transforms (handled by dbt run).[/dim]")

        dur = round(time.time() - t0, 2)
        fin_ts = utc_now().isoformat(sep=" ", timespec="seconds")
        cur.execute(
            """
            UPDATE RAW.CH03_RUN_LOG
            SET finished_at_utc = %s, duration_sec = %s, status = 'SUCCESS',
                sec_fin_merged = %s, sec_filings_merged = %s,
                finnhub_quotes_added = %s, finnhub_news_merged = %s,
                coinbase_ticks_added = %s, retry_429_count = %s
            WHERE run_id = %s
            """,
            (fin_ts, dur, sec_fin_n, sec_fil_n, fh_q_n, fh_n_n, cb_n, metrics.retry_429_count, run_id),
        )
        console.print(
            f"[bold green]SUCCESS ({dur}s)[/bold green] SEC_Fin={sec_fin_n} | SEC_Fil={sec_fil_n} "
            f"| Quotes={fh_q_n} | News={fh_n_n} | Crypto={cb_n}"
        )

    except Exception as exc:
        if cur:
            try:
                cur.execute(
                    "UPDATE RAW.CH03_RUN_LOG SET finished_at_utc=%s, status='FAILED', error_message=%s WHERE run_id=%s",
                    (utc_now().isoformat(sep=" ", timespec="seconds"), str(exc)[:1900], run_id),
                )
            except Exception:
                pass
        raise
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Challenge 03: 24h Live Multi-Feed Pipeline")
    parser.add_argument("--dry-run", action="store_true", help="Extract live APIs without writing to Snowflake")
    parser.add_argument("--skip-sec", action="store_true", help="Fast tick: only run Finnhub + Coinbase")
    parser.add_argument("--raw-only", action="store_true", help="Load RAW tables only (let dbt handle STAGING -> MART)")
    parser.add_argument("--loop", action="store_true", help="Run continuously on a schedule")
    parser.add_argument("--interval-minutes", type=float, default=10.0, help="Minutes between runs in --loop mode")
    parser.add_argument("--hours", type=float, default=24.0, help="Total duration in hours for --loop mode")
    args = parser.parse_args()

    if not args.loop:
        run_once(dry_run=args.dry_run, include_sec=not args.skip_sec, fetch_profiles=True, raw_only=args.raw_only)
        return 0

    end_time = time.time() + (args.hours * 3600)
    last_sec_run = 0.0
    iteration = 0

    console.print(Panel(f"Starting {args.hours}h Live Loop (every {args.interval_minutes} min) — Press Ctrl+C to stop", style="bold green"))
    while time.time() < end_time:
        iteration += 1
        # Run heavy SEC EDGAR + profiles on iteration 1 and every 60 minutes; fast quotes/crypto every tick
        do_sec = (not args.skip_sec) and (iteration == 1 or (time.time() - last_sec_run) >= 3600)
        try:
            run_once(dry_run=args.dry_run, include_sec=do_sec, fetch_profiles=do_sec)
            if do_sec:
                last_sec_run = time.time()
        except Exception as exc:
            console.print(f"[red]Run #{iteration} failed (loop continues): {exc}[/red]")

        remaining = end_time - time.time()
        if remaining <= 0:
            break
        sleep_sec = min(args.interval_minutes * 60, remaining)
        console.print(f"[dim]Sleeping {sleep_sec/60:.1f} min until next tick...[/dim]")
        time.sleep(sleep_sec)

    console.print("[bold green]24-hour live loop finished![/bold green]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
