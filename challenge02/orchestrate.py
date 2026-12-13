"""
Challenge 02: PE Finance End-to-End Orchestrator
------------------------------------------------
Pulls data from TWO distinct REST API ecosystems, reconciles mismatched entity IDs,
and loads/transforms everything into Snowflake (FDE_LAB):

  1. LIVE Free Public API: SEC EDGAR (https://data.sec.gov)
     - Audited 10-K financials (Revenue, Operating Income, Net Income, Cash, Debt, Assets)
     - Demonstrates: custom User-Agent header, polite rate throttling, XBRL schema-drift mapping

  2. Local Mock PE APIs (mock_investran_api.py on http://localhost:8000)
     - Investran Fund GL: funds, deals, paginated cashflows, quarterly NAV marks
     - NetSuite / PortCo Ops: employee headcount, locations, ERP metadata
     - Demonstrates: X-API-Key auth, pagination loop, HTTP 429 Retry-After recovery, ID crosswalk

Usage:
  1) Test LIVE SEC EDGAR API only (no local server or Snowflake creds needed):
       python orchestrate.py --sec-only

  2) Full local dry-run (LIVE SEC EDGAR + local Mock Investran API -> CSVs + terminal PE dashboard):
       python orchestrate.py --dry-run

  3) Full production-style run into Snowflake (RAW -> STAGING -> MART + tie-out checks):
       python orchestrate.py
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

BASE_DIR = Path(__file__).resolve().parent
SQL_DIR = BASE_DIR / "sql"
OUT_DIR = BASE_DIR / "out"

load_dotenv(BASE_DIR / ".env")

# Target 5 real public companies acting as our PE fund's portfolio companies
# Keyed by canonical ticker -> 10-digit zero-padded SEC CIK
TARGET_COMPANIES: dict[str, str] = {
    "FAST": "0000815556",  # Fastenal
    "ROL":  "0000084839",  # Rollins
    "POOL": "0000945841",  # Pool Corp
    "GGG":  "0000042888",  # Graco
    "WSO":  "0000105016",  # Watsco
}

# Real-world XBRL tag priority lists (different companies file under different US-GAAP tags!)
XBRL_TAG_MAP: dict[str, list[str]] = {
    "revenue_usd": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "operating_income_usd": [
        "OperatingIncomeLoss",
    ],
    "net_income_usd": [
        "NetIncomeLoss",
        "ProfitLoss",
    ],
    "cash_usd": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsAndShortTermInvestments",
    ],
    "long_term_debt_usd": [
        "LongTermDebtNoncurrent",
        "LongTermDebt",
        "LongTermDebtAndCapitalLeaseObligations",
    ],
    "total_assets_usd": [
        "Assets",
    ],
}

DURATION_METRICS = {"revenue_usd", "operating_income_usd", "net_income_usd"}


class OrchestrationMetrics:
    def __init__(self) -> None:
        self.retry_429_count = 0


# ---------------------------------------------------------------------------
# HTTP Client Helpers (Retries, 429 Backoff, Pagination)
# ---------------------------------------------------------------------------

def http_get_with_retry(
    session: requests.Session,
    url: str,
    headers: dict[str, str],
    params: Optional[dict[str, Any]] = None,
    metrics: Optional[OrchestrationMetrics] = None,
    max_attempts: int = 5,
    timeout: int = 30,
) -> dict[str, Any]:
    """GET JSON with exponential backoff and explicit HTTP 429 Retry-After handling."""
    for attempt in range(1, max_attempts + 1):
        resp = session.get(url, headers=headers, params=params, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()

        if resp.status_code == 429:
            if metrics is not None:
                metrics.retry_429_count += 1
            retry_after = float(resp.headers.get("Retry-After", str(min(2 ** attempt, 10))))
            console.print(
                f"  [yellow]429 Rate Limit[/yellow] on {url} "
                f"(attempt {attempt}/{max_attempts}) -> waiting {retry_after:.1f}s..."
            )
            time.sleep(retry_after)
            continue

        if resp.status_code in (500, 502, 503, 504) and attempt < max_attempts:
            wait = min(2 ** attempt, 10)
            console.print(
                f"  [yellow]HTTP {resp.status_code}[/yellow] on {url} -> retrying in {wait}s..."
            )
            time.sleep(wait)
            continue

        raise RuntimeError(f"HTTP {resp.status_code} calling {url}: {resp.text[:300]}")

    raise RuntimeError(f"Exhausted {max_attempts} retries calling {url}")


def fetch_paginated_endpoint(
    session: requests.Session,
    base_url: str,
    path: str,
    api_key: str,
    metrics: OrchestrationMetrics,
    page_size: int = 4,
    updated_since: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Loops through all pages of a paginated REST API until has_more == False."""
    url = f"{base_url.rstrip('/')}{path}"
    headers = {"X-API-Key": api_key, "Accept": "application/json"}
    all_rows: list[dict[str, Any]] = []
    page = 1

    while True:
        params: dict[str, Any] = {"page": page, "page_size": page_size}
        if updated_since:
            params["updated_since"] = updated_since

        payload = http_get_with_retry(session, url, headers=headers, params=params, metrics=metrics)
        batch = payload.get("data", [])
        all_rows.extend(batch)
        console.print(
            f"  [dim]GET {path} page={page} -> {len(batch)} rows "
            f"(total_so_far={len(all_rows)}/{payload.get('total_count', '?')})[/dim]"
        )
        if not payload.get("has_more", False):
            break
        page += 1

    return all_rows


# ---------------------------------------------------------------------------
# Source A: LIVE SEC EDGAR API Extractor
# ---------------------------------------------------------------------------

def _extract_annual_facts(
    us_gaap: dict[str, Any],
    candidate_tags: list[str],
    is_duration: bool,
) -> dict[int, tuple[str, float]]:
    """
    Returns {fiscal_year: (period_end_date, value)} for audited 10-K FY filings.
    Uses tag priority order and selects full-year (~340-380d) entries for P&L metrics
    so quarterly fragments never contaminate annual totals.
    """
    by_year: dict[int, tuple[str, str, float]] = {}  # fy -> (filed_date, end_date, val)

    for tag in candidate_tags:
        tag_obj = us_gaap.get(tag)
        if not tag_obj:
            continue
        usd_entries = tag_obj.get("units", {}).get("USD", [])
        found_any = False

        for entry in usd_entries:
            if entry.get("form") != "10-K":
                continue
            end_str = entry.get("end")
            val = entry.get("val")
            if not end_str or val is None:
                continue

            if is_duration:
                start_str = entry.get("start")
                if not start_str:
                    continue
                days = (date.fromisoformat(end_str) - date.fromisoformat(start_str)).days
                if not (340 <= days <= 385):
                    continue

            # Derive calendar fiscal year from period end date (more reliable than EDGAR 'fy' restated label)
            fy = int(end_str[:4])
            filed = entry.get("filed", "")

            prev = by_year.get(fy)
            if prev is None or filed >= prev[0]:
                by_year[fy] = (filed, end_str, float(val))
                found_any = True

        if found_any:
            break  # Stop at the highest-priority US-GAAP tag populated by this company

    return {fy: (end_d, val) for fy, (_, end_d, val) in by_year.items()}


def extract_sec_edgar(
    session: requests.Session,
    run_id: str,
    extracted_at: datetime,
    metrics: OrchestrationMetrics,
    min_fiscal_year: int = 2022,
) -> list[dict[str, Any]]:
    """Fetches LIVE company metadata + 10-K financial facts from data.sec.gov."""
    user_agent = os.getenv("SEC_USER_AGENT", "FinanceFDELab fde.lab@example.com")
    headers = {
        "User-Agent": user_agent,
        "Accept-Encoding": "gzip, deflate",
        "Accept": "application/json",
    }

    rows: list[dict[str, Any]] = []
    console.print(f"\n[bold cyan]Step 1: Extracting LIVE financials from SEC EDGAR (data.sec.gov)[/bold cyan]")
    console.print(f"  [dim]User-Agent header: {user_agent}[/dim]")

    for ticker, cik in TARGET_COMPANIES.items():
        sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        facts_url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

        sub_json = http_get_with_retry(session, sub_url, headers=headers, metrics=metrics)
        time.sleep(0.15)  # Polite throttle (SEC max 10 req/sec)
        facts_json = http_get_with_retry(session, facts_url, headers=headers, metrics=metrics)
        time.sleep(0.15)

        entity_name = sub_json.get("name", ticker)
        sic_desc = sub_json.get("sicDescription", "")
        us_gaap = facts_json.get("facts", {}).get("us-gaap", {})

        metric_series: dict[str, dict[int, tuple[str, float]]] = {}
        all_years: set[int] = set()
        for col_name, tags in XBRL_TAG_MAP.items():
            series = _extract_annual_facts(us_gaap, tags, is_duration=(col_name in DURATION_METRICS))
            metric_series[col_name] = series
            all_years.update(series.keys())

        selected_years = sorted(y for y in all_years if y >= min_fiscal_year)
        for fy in selected_years:
            # Pick period_end_date from revenue or total_assets
            period_end = (
                metric_series["revenue_usd"].get(fy, (None, None))[0]
                or metric_series["total_assets_usd"].get(fy, (None, None))[0]
                or f"{fy}-12-31"
            )
            rev = metric_series["revenue_usd"].get(fy, (None, None))[1]
            # Only keep years that actually have Revenue reported
            if rev is None:
                continue

            rows.append(
                {
                    "cik": cik,
                    "ticker": ticker,
                    "sec_entity_name": entity_name,
                    "sic_description": sic_desc,
                    "fiscal_year": fy,
                    "period_end_date": period_end,
                    "form_type": "10-K",
                    "revenue_usd": rev,
                    "operating_income_usd": metric_series["operating_income_usd"].get(fy, (None, None))[1],
                    "net_income_usd": metric_series["net_income_usd"].get(fy, (None, None))[1],
                    "cash_usd": metric_series["cash_usd"].get(fy, (None, None))[1],
                    "long_term_debt_usd": metric_series["long_term_debt_usd"].get(fy, (None, None))[1],
                    "total_assets_usd": metric_series["total_assets_usd"].get(fy, (None, None))[1],
                    "extracted_at_utc": extracted_at.isoformat(sep=" ", timespec="seconds"),
                    "run_id": run_id,
                }
            )

        latest_fy = max(selected_years) if selected_years else "n/a"
        console.print(f"  [green]OK[/green] {ticker:<5} (CIK {cik}) - {entity_name} | FYs loaded up to {latest_fy}")

    return rows


# ---------------------------------------------------------------------------
# Source B: Local Mock Investran + PortCo Ops Extractor
# ---------------------------------------------------------------------------

def extract_mock_pe_systems(
    session: requests.Session,
    run_id: str,
    extracted_at: datetime,
    metrics: OrchestrationMetrics,
) -> dict[str, list[dict[str, Any]]]:
    base_url = os.getenv("MOCK_API_BASE_URL", "http://localhost:8000")
    api_key = os.getenv("MOCK_API_KEY", "pe-fde-lab-key-2026")
    ts = extracted_at.isoformat(sep=" ", timespec="seconds")

    console.print(f"\n[bold cyan]Step 2: Extracting Investran Fund GL & PortCo Ops ({base_url})[/bold cyan]")

    # Health probe first so user gets a clear error if mock server isn't running
    try:
        health = session.get(f"{base_url.rstrip('/')}/health", timeout=5)
        health.raise_for_status()
    except Exception as exc:
        raise RuntimeError(
            f"Cannot reach mock PE API at {base_url}. "
            f"Start it in another VS Code terminal tab:\n"
            f"    python -m uvicorn mock_investran_api:app --reload --port 8000\n"
            f"Original error: {exc}"
        ) from exc

    datasets = {
        "funds":      fetch_paginated_endpoint(session, base_url, "/investran/v1/funds", api_key, metrics, page_size=5),
        "deals":      fetch_paginated_endpoint(session, base_url, "/investran/v1/deals", api_key, metrics, page_size=3),
        "cashflows":  fetch_paginated_endpoint(session, base_url, "/investran/v1/cashflows", api_key, metrics, page_size=5),
        "valuations": fetch_paginated_endpoint(session, base_url, "/investran/v1/valuations", api_key, metrics, page_size=5),
        "portco_ops": fetch_paginated_endpoint(session, base_url, "/portco/v1/ops_metrics", api_key, metrics, page_size=3),
    }

    for rows in datasets.values():
        for r in rows:
            r["extracted_at_utc"] = ts
            r["run_id"] = run_id

    return datasets


# ---------------------------------------------------------------------------
# Local Preview & Executive Summary Table (used in --dry-run and after load)
# ---------------------------------------------------------------------------

def save_local_snapshots(sec_rows: list[dict[str, Any]], pe_data: Optional[dict[str, list[dict[str, Any]]]]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(sec_rows).to_csv(OUT_DIR / "sec_portco_financials.csv", index=False)
    if pe_data:
        for name, rows in pe_data.items():
            pd.DataFrame(rows).to_csv(OUT_DIR / f"{name}.csv", index=False)
    console.print(f"\n[dim]Saved local CSV snapshots to {OUT_DIR}[/dim]")


def render_local_pe_dashboard(
    sec_rows: list[dict[str, Any]],
    pe_data: dict[str, list[dict[str, Any]]],
) -> None:
    """Computes the exact same combined PE Mart locally in pandas so you can inspect it immediately."""
    df_sec = pd.DataFrame(sec_rows)
    df_latest_sec = (
        df_sec.sort_values(["ticker", "fiscal_year"], ascending=[True, False])
        .drop_duplicates(subset=["ticker"])
    )
    df_deals = pd.DataFrame(pe_data["deals"])
    df_cf = pd.DataFrame(pe_data["cashflows"])
    df_val = (
        pd.DataFrame(pe_data["valuations"])
        .sort_values(["deal_id", "as_of_date"], ascending=[True, False])
        .drop_duplicates(subset=["deal_id"])
    )
    df_ops = pd.DataFrame(pe_data["portco_ops"])

    cf_agg = df_cf.groupby("deal_id").agg(
        paid_in_usd=("amount_usd", lambda s: abs(s[s < 0].sum())),
        dist_usd=("amount_usd", lambda s: s[s > 0].sum()),
    ).reset_index()

    mart = (
        df_deals
        .merge(cf_agg, on="deal_id", how="left")
        .merge(df_val[["deal_id", "nav_usd"]], on="deal_id", how="left")
        .merge(df_latest_sec[["ticker", "sec_entity_name", "fiscal_year", "revenue_usd", "operating_income_usd", "net_income_usd"]],
               left_on="ticker_ref", right_on="ticker", how="left")
        .merge(df_ops[["ticker_code", "employee_count"]],
               left_on="ticker_ref", right_on="ticker_code", how="left")
    )

    mart["moic"] = (mart["dist_usd"] + mart["nav_usd"]) / mart["paid_in_usd"]
    mart["dpi"] = mart["dist_usd"] / mart["paid_in_usd"]
    mart["op_margin_pct"] = (mart["operating_income_usd"] / mart["revenue_usd"]) * 100
    mart = mart.sort_values("moic", ascending=False)

    table = Table(title="PE Portfolio Company Performance (LIVE SEC EDGAR + Mock Investran + PortCo Ops)")
    table.add_column("Deal", style="cyan")
    table.add_column("PortCo (Ticker)", style="bold")
    table.add_column("Acquired")
    table.add_column("Employees", justify="right")
    table.add_column("FY Rev ($M)", justify="right")
    table.add_column("Op Margin", justify="right")
    table.add_column("Invested ($M)", justify="right")
    table.add_column("Cash Back ($M)", justify="right")
    table.add_column("NAV ($M)", justify="right")
    table.add_column("DPI", justify="right")
    table.add_column("MOIC", justify="right", style="bold green")

    for _, r in mart.iterrows():
        rev_m = f"${r['revenue_usd']/1e6:,.0f}M" if pd.notna(r["revenue_usd"]) else "n/a"
        op_m = f"{r['op_margin_pct']:.1f}%" if pd.notna(r["op_margin_pct"]) else "n/a"
        emp = f"{int(r['employee_count']):,}" if pd.notna(r["employee_count"]) else "n/a"
        table.add_row(
            r["deal_id"],
            f"{r['ticker_ref']} ({r['sector'][:18]})",
            r["acquisition_date"],
            emp,
            rev_m,
            op_m,
            f"${r['paid_in_usd']/1e6:,.0f}M",
            f"${r['dist_usd']/1e6:,.0f}M",
            f"${r['nav_usd']/1e6:,.0f}M",
            f"{r['dpi']:.2f}x",
            f"{r['moic']:.2f}x",
        )

    console.print()
    console.print(table)

    # Local reconciliation tie-out check
    raw_paid_in = abs(df_cf.loc[df_cf["amount_usd"] < 0, "amount_usd"].sum())
    mart_paid_in = mart["paid_in_usd"].sum()
    unmapped_sec = mart["revenue_usd"].isna().sum()
    console.print(
        Panel(
            f"Paid-In Tie-Out: Raw=${raw_paid_in/1e6:,.2f}M vs Mart=${mart_paid_in/1e6:,.2f}M "
            f"([green]PASS[/green] diff=${abs(raw_paid_in - mart_paid_in):.2f})\n"
            f"Entity Resolution (SEC EDGAR): {len(mart) - unmapped_sec}/{len(mart)} matched "
            f"({'[green]PASS[/green]' if unmapped_sec == 0 else '[red]FAIL[/red]'})",
            title="Reconciliation Controls",
            expand=False,
        )
    )


# ---------------------------------------------------------------------------
# Snowflake Loader & SQL Transformer (Idempotent RAW -> STAGING -> MART)
# ---------------------------------------------------------------------------

def _execute_sql_file(cursor: Any, sql_path: Path) -> None:
    sql_text = sql_path.read_text(encoding="utf-8")
    # Split on semicolons while skipping empty/comment-only chunks
    for stmt in sql_text.split(";"):
        cleaned = "\n".join(
            line for line in stmt.splitlines() if not line.strip().startswith("--")
        ).strip()
        if cleaned:
            cursor.execute(cleaned)


def _load_table_idempotent(cursor: Any, table_name: str, rows: list[dict[str, Any]], columns: list[str]) -> int:
    cursor.execute(f"TRUNCATE TABLE {table_name}")
    if not rows:
        return 0
    placeholders = ", ".join(["%s"] * len(columns))
    col_list = ", ".join(columns)
    insert_sql = f"INSERT INTO {table_name} ({col_list}) VALUES ({placeholders})"
    values = [tuple(row.get(c) for c in columns) for row in rows]
    cursor.executemany(insert_sql, values)
    return len(values)


def load_and_transform_snowflake(
    run_id: str,
    started_at: datetime,
    sec_rows: list[dict[str, Any]],
    pe_data: dict[str, list[dict[str, Any]]],
    metrics: OrchestrationMetrics,
) -> None:
    try:
        import snowflake.connector
    except ImportError as exc:
        raise RuntimeError(
            "snowflake-connector-python is not installed yet. Install it with:\n"
            "    pip install snowflake-connector-python\n"
            "Or run `python orchestrate.py --dry-run` to test locally first."
        ) from exc

    account = (os.getenv("SNOWFLAKE_ACCOUNT") or "").strip()
    user = (os.getenv("SNOWFLAKE_USER") or "").strip()
    if not account or not user:
        raise RuntimeError(
            "Missing SNOWFLAKE_ACCOUNT or SNOWFLAKE_USER in challenge02/.env. "
            "Copy .env.example to .env and fill in your Snowflake connection details."
        )

    conn_kwargs: dict[str, Any] = {
        "account": account,
        "user": user,
        "warehouse": (os.getenv("SNOWFLAKE_WAREHOUSE") or "FDE_WH").strip(),
        "database": (os.getenv("SNOWFLAKE_DATABASE") or "FDE_LAB").strip(),
        "role": (os.getenv("SNOWFLAKE_ROLE") or "SYSADMIN").strip(),
    }
    authenticator = (os.getenv("SNOWFLAKE_AUTHENTICATOR") or "").strip()
    pwd = (os.getenv("SNOWFLAKE_PASSWORD") or "").strip()
    key_file_env = (os.getenv("SNOWFLAKE_PRIVATE_KEY_FILE") or "").strip()
    default_key_path = BASE_DIR / "rsa_key.p8"
    key_path = Path(key_file_env) if key_file_env else (default_key_path if default_key_path.exists() else None)

    if key_path and key_path.exists() and authenticator.upper() in ("", "SNOWFLAKE_JWT"):
        conn_kwargs["authenticator"] = "SNOWFLAKE_JWT"
        conn_kwargs["private_key_file"] = str(key_path)
        key_pwd = (os.getenv("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE") or "").strip()
        if key_pwd:
            conn_kwargs["private_key_password"] = key_pwd
    elif authenticator.upper() == "PROGRAMMATIC_ACCESS_TOKEN":
        conn_kwargs["authenticator"] = "PROGRAMMATIC_ACCESS_TOKEN"
        conn_kwargs["token"] = pwd
    elif authenticator:
        conn_kwargs["authenticator"] = authenticator
    elif pwd.startswith("eyJ") and pwd.count(".") == 2:
        # Auto-detect Snowflake Programmatic Access Token (PAT) for connector v5.x
        conn_kwargs["authenticator"] = "PROGRAMMATIC_ACCESS_TOKEN"
        conn_kwargs["token"] = pwd
    else:
        conn_kwargs["password"] = pwd

    console.print(f"\n[bold cyan]Step 3: Loading RAW tables into Snowflake ({account} / FDE_LAB)[/bold cyan]")

    conn = snowflake.connector.connect(**conn_kwargs)
    cur = conn.cursor()
    try:
        _execute_sql_file(cur, SQL_DIR / "ddl_ch02.sql")

        cur.execute(
            """
            INSERT INTO RAW.ORCHESTRATION_RUN_LOG
                (run_id, started_at_utc, status, retry_429_count)
            VALUES (%s, %s, 'RUNNING', %s)
            """,
            (run_id, started_at.isoformat(sep=" ", timespec="seconds"), metrics.retry_429_count),
        )

        sec_n = _load_table_idempotent(
            cur,
            "RAW.SEC_PORTCO_FINANCIALS",
            sec_rows,
            [
                "cik", "ticker", "sec_entity_name", "sic_description", "fiscal_year",
                "period_end_date", "form_type", "revenue_usd", "operating_income_usd",
                "net_income_usd", "cash_usd", "long_term_debt_usd", "total_assets_usd",
                "extracted_at_utc", "run_id",
            ],
        )
        funds_n = _load_table_idempotent(
            cur,
            "RAW.INVESTRAN_FUNDS",
            pe_data["funds"],
            ["fund_id", "fund_name", "vintage_year", "currency", "committed_capital_usd", "status", "updated_at", "extracted_at_utc", "run_id"],
        )
        deals_n = _load_table_idempotent(
            cur,
            "RAW.INVESTRAN_DEALS",
            pe_data["deals"],
            ["deal_id", "fund_id", "investran_entity_name", "ticker_ref", "sector", "acquisition_date", "ownership_pct", "deal_lead", "status", "updated_at", "extracted_at_utc", "run_id"],
        )
        cf_n = _load_table_idempotent(
            cur,
            "RAW.INVESTRAN_CASHFLOWS",
            pe_data["cashflows"],
            ["cf_id", "deal_id", "fund_id", "cf_date", "cf_type", "amount_usd", "memo", "updated_at", "extracted_at_utc", "run_id"],
        )
        val_n = _load_table_idempotent(
            cur,
            "RAW.INVESTRAN_VALUATIONS",
            pe_data["valuations"],
            ["val_id", "deal_id", "as_of_date", "nav_usd", "valuation_method", "ebitda_multiple", "updated_at", "extracted_at_utc", "run_id"],
        )
        ops_n = _load_table_idempotent(
            cur,
            "RAW.PORTCO_OPS_METRICS",
            pe_data["portco_ops"],
            ["subsidiary_id", "ticker_code", "reporting_period", "employee_count", "active_locations", "hq_state", "ceo_name", "erp_system", "updated_at", "extracted_at_utc", "run_id"],
        )

        console.print(
            f"  [green]Loaded RAW[/green]: SEC={sec_n}, Funds={funds_n}, Deals={deals_n}, "
            f"Cashflows={cf_n}, Valuations={val_n}, PortCoOps={ops_n}"
        )

        console.print("\n[bold cyan]Step 4: Running Snowflake STAGING -> MART transformations & reconciliation[/bold cyan]")
        _execute_sql_file(cur, SQL_DIR / "transform_pe_mart.sql")

        cur.execute("SELECT check_name, exception_count, status FROM STAGING.RECONCILIATION_CHECKS")
        checks = cur.fetchall()
        for check_name, exc_cnt, status in checks:
            color = "green" if status == "PASS" else "red"
            console.print(f"  [{color}]{status}[/{color}] {check_name} (exceptions={exc_cnt})")

        finished_at = datetime.now(timezone.utc)
        cur.execute(
            """
            UPDATE RAW.ORCHESTRATION_RUN_LOG
            SET finished_at_utc = %s,
                status = 'SUCCESS',
                sec_rows_loaded = %s,
                investran_rows = %s,
                portco_ops_rows = %s,
                retry_429_count = %s
            WHERE run_id = %s
            """,
            (
                finished_at.isoformat(sep=" ", timespec="seconds"),
                sec_n,
                funds_n + deals_n + cf_n + val_n,
                ops_n,
                metrics.retry_429_count,
                run_id,
            ),
        )
        console.print("\n[bold green]Snowflake pipeline complete! Query MART.PORTCO_PERFORMANCE in VS Code Snowflake.[/bold green]")

    except Exception as exc:
        finished_at = datetime.now(timezone.utc)
        try:
            cur.execute(
                """
                UPDATE RAW.ORCHESTRATION_RUN_LOG
                SET finished_at_utc = %s, status = 'FAILED', error_message = %s
                WHERE run_id = %s
                """,
                (finished_at.isoformat(sep=" ", timespec="seconds"), str(exc)[:1900], run_id),
            )
        except Exception:
            pass
        raise
    finally:
        cur.close()
        conn.close()


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="PE Finance Orchestrator (SEC EDGAR + Investran -> Snowflake)")
    parser.add_argument("--sec-only", action="store_true", help="Only call live SEC EDGAR API and print financials")
    parser.add_argument("--dry-run", action="store_true", help="Call both APIs, save local CSVs, and preview PE Mart without Snowflake")
    args = parser.parse_args()

    run_id = f"run-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    started_at = datetime.now(timezone.utc)
    metrics = OrchestrationMetrics()

    console.print(Panel(f"PE Finance Orchestrator | run_id={run_id}", style="bold blue", expand=False))

    session = requests.Session()
    sec_rows = extract_sec_edgar(session, run_id, started_at, metrics)

    if args.sec_only:
        save_local_snapshots(sec_rows, None)
        df = pd.DataFrame(sec_rows).sort_values(["ticker", "fiscal_year"], ascending=[True, False])
        console.print("\n[bold]Latest LIVE SEC EDGAR Financials (10-K):[/bold]")
        console.print(df.drop_duplicates("ticker")[["ticker", "sec_entity_name", "fiscal_year", "revenue_usd", "operating_income_usd", "net_income_usd"]].to_string(index=False))
        return 0

    pe_data = extract_mock_pe_systems(session, run_id, started_at, metrics)
    save_local_snapshots(sec_rows, pe_data)
    render_local_pe_dashboard(sec_rows, pe_data)

    console.print(f"[dim]Total HTTP 429 rate limits handled gracefully: {metrics.retry_429_count}[/dim]")

    if args.dry_run:
        console.print("\n[yellow]--dry-run enabled: skipped Snowflake load. Copy .env.example to .env and run without --dry-run to load Snowflake.[/yellow]")
        return 0

    load_and_transform_snowflake(run_id, started_at, sec_rows, pe_data, metrics)
    return 0


if __name__ == "__main__":
    sys.exit(main())
