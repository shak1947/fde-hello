"""
Challenge 02: Mock PE Infrastructure API Server
------------------------------------------------
Simulates two realistic private equity finance systems over HTTP REST:
  1. Investran (Fund GL / Capital Activity):  /investran/v1/*
  2. PortCo ERP / Ops (NetSuite / iLEVEL):    /portco/v1/*

Realistic FDE quirks included:
  - API Key authentication (header: X-API-Key)
  - Pagination (page, page_size, has_more, total_count)
  - Incremental cursor filter (updated_since=YYYY-MM-DD)
  - Simulated 429 Too Many Requests rate-limit hiccups (with Retry-After header)
  - Mismatched entity IDs across systems (Investran deal_id vs NetSuite subsidiary_id vs SEC CIK)

Run locally in one VS Code terminal:
    python -m uvicorn mock_investran_api:app --reload --port 8000

Interactive API docs (no Postman needed):
    http://localhost:8000/docs
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

API_KEY = os.getenv("MOCK_API_KEY", "pe-fde-lab-key-2026")
SIMULATE_RATE_LIMIT = os.getenv("SIMULATE_RATE_LIMIT", "true").lower() == "true"
RATE_LIMIT_EVERY_N = int(os.getenv("RATE_LIMIT_EVERY_N", "5"))

app = FastAPI(
    title="PE Finance Mock Infrastructure (Investran + PortCo Ops)",
    description=(
        "Simulated Private Equity Fund GL (Investran) and Portfolio Company Ops (NetSuite/iLEVEL) "
        "REST APIs. Designed to pair with LIVE financial statement data from the SEC EDGAR API."
    ),
    version="1.0.0",
)

# Simple in-memory request counter to trigger deterministic 429 rate-limit tests
_request_counter = 0


# ---------------------------------------------------------------------------
# Realistic PE Dataset (paired with 5 real SEC-reporting industrial/services companies)
# Notice the deliberate entity-ID mismatch:
#   - Investran uses deal_id (INV-101..105) + legal holding company name + ticker
#   - NetSuite Ops uses subsidiary_id (NS-SUB-01..05) + ticker
#   - SEC EDGAR uses 10-digit CIK (0000815556, etc.)
# ---------------------------------------------------------------------------

FUNDS: list[dict[str, Any]] = [
    {
        "fund_id": "FUND-IV",
        "fund_name": "Summit Peak Capital Partners IV, L.P.",
        "vintage_year": 2020,
        "currency": "USD",
        "committed_capital_usd": 2_500_000_000.00,
        "status": "INVESTING_AND_HARVESTING",
        "updated_at": "2025-12-31",
    },
    {
        "fund_id": "FUND-V",
        "fund_name": "Summit Peak Capital Partners V, L.P.",
        "vintage_year": 2022,
        "currency": "USD",
        "committed_capital_usd": 3_200_000_000.00,
        "status": "INVESTING",
        "updated_at": "2025-12-31",
    },
]

DEALS: list[dict[str, Any]] = [
    {
        "deal_id": "INV-101",
        "fund_id": "FUND-IV",
        "investran_entity_name": "Fastenal Holdings Acquisition Corp.",
        "ticker_ref": "FAST",
        "sector": "Industrial Distribution",
        "acquisition_date": "2020-06-15",
        "ownership_pct": 0.125,
        "deal_lead": "M. Chen",
        "status": "ACTIVE",
        "updated_at": "2025-12-31",
    },
    {
        "deal_id": "INV-102",
        "fund_id": "FUND-IV",
        "investran_entity_name": "Rollins Services MidCo LLC",
        "ticker_ref": "ROL",
        "sector": "Commercial & Residential Services",
        "acquisition_date": "2021-03-01",
        "ownership_pct": 0.180,
        "deal_lead": "S. Patel",
        "status": "ACTIVE",
        "updated_at": "2025-12-31",
    },
    {
        "deal_id": "INV-103",
        "fund_id": "FUND-IV",
        "investran_entity_name": "Pool Distribution Partners LP",
        "ticker_ref": "POOL",
        "sector": "Specialty Distribution",
        "acquisition_date": "2021-09-20",
        "ownership_pct": 0.220,
        "deal_lead": "R. Alvarez",
        "status": "ACTIVE",
        "updated_at": "2025-12-31",
    },
    {
        "deal_id": "INV-104",
        "fund_id": "FUND-V",
        "investran_entity_name": "Graco Fluid Systems TopCo Inc.",
        "ticker_ref": "GGG",
        "sector": "Precision Manufacturing",
        "acquisition_date": "2022-05-10",
        "ownership_pct": 0.250,
        "deal_lead": "M. Chen",
        "status": "ACTIVE",
        "updated_at": "2025-12-31",
    },
    {
        "deal_id": "INV-105",
        "fund_id": "FUND-V",
        "investran_entity_name": "Watsco Climate Solutions BidCo",
        "ticker_ref": "WSO",
        "sector": "HVAC Distribution",
        "acquisition_date": "2023-02-14",
        "ownership_pct": 0.150,
        "deal_lead": "J. Brooks",
        "status": "ACTIVE",
        "updated_at": "2025-12-31",
    },
]

# Cashflows from Fund perspective:
#   Negative = Capital Call / Equity Investment (money OUT of fund into PortCo)
#   Positive = Distribution / Dividend Recap / Partial Realization (money BACK to fund)
CASHFLOWS: list[dict[str, Any]] = [
    # INV-101 (FAST) - Paid in: $420M, Distributions: $195M
    {"cf_id": "CF-0001", "deal_id": "INV-101", "fund_id": "FUND-IV", "cf_date": "2020-06-15", "cf_type": "CAPITAL_CALL", "amount_usd": -350_000_000.00, "memo": "Initial platform buyout equity", "updated_at": "2020-06-16"},
    {"cf_id": "CF-0002", "deal_id": "INV-101", "fund_id": "FUND-IV", "cf_date": "2021-11-10", "cf_type": "ADD_ON_EQUITY", "amount_usd": -70_000_000.00, "memo": "Midwest bolt-on acquisition", "updated_at": "2021-11-12"},
    {"cf_id": "CF-0003", "deal_id": "INV-101", "fund_id": "FUND-IV", "cf_date": "2022-12-15", "cf_type": "DIVIDEND_RECAP", "amount_usd": 65_000_000.00, "memo": "Annual cash sweep dividend", "updated_at": "2022-12-16"},
    {"cf_id": "CF-0004", "deal_id": "INV-101", "fund_id": "FUND-IV", "cf_date": "2023-12-15", "cf_type": "DIVIDEND_RECAP", "amount_usd": 55_000_000.00, "memo": "Annual cash sweep dividend", "updated_at": "2023-12-16"},
    {"cf_id": "CF-0005", "deal_id": "INV-101", "fund_id": "FUND-IV", "cf_date": "2024-12-18", "cf_type": "PARTIAL_EXIT", "amount_usd": 75_000_000.00, "memo": "Secondary block sale", "updated_at": "2024-12-20"},

    # INV-102 (ROL) - Paid in: $310M, Distributions: $120M
    {"cf_id": "CF-0006", "deal_id": "INV-102", "fund_id": "FUND-IV", "cf_date": "2021-03-01", "cf_type": "CAPITAL_CALL", "amount_usd": -260_000_000.00, "memo": "Initial platform buyout equity", "updated_at": "2021-03-02"},
    {"cf_id": "CF-0007", "deal_id": "INV-102", "fund_id": "FUND-IV", "cf_date": "2022-07-22", "cf_type": "ADD_ON_EQUITY", "amount_usd": -50_000_000.00, "memo": "Regional pest-control roll-up", "updated_at": "2022-07-23"},
    {"cf_id": "CF-0008", "deal_id": "INV-102", "fund_id": "FUND-IV", "cf_date": "2023-09-30", "cf_type": "DIVIDEND_RECAP", "amount_usd": 45_000_000.00, "memo": "Recapitalization distribution", "updated_at": "2023-10-01"},
    {"cf_id": "CF-0009", "deal_id": "INV-102", "fund_id": "FUND-IV", "cf_date": "2024-11-15", "cf_type": "DIVIDEND_RECAP", "amount_usd": 75_000_000.00, "memo": "Refinancing dividend", "updated_at": "2024-11-16"},

    # INV-103 (POOL) - Paid in: $280M, Distributions: $40M (more cyclical / softer post-2022)
    {"cf_id": "CF-0010", "deal_id": "INV-103", "fund_id": "FUND-IV", "cf_date": "2021-09-20", "cf_type": "CAPITAL_CALL", "amount_usd": -280_000_000.00, "memo": "Initial platform buyout equity", "updated_at": "2021-09-21"},
    {"cf_id": "CF-0011", "deal_id": "INV-103", "fund_id": "FUND-IV", "cf_date": "2023-06-30", "cf_type": "DIVIDEND_RECAP", "amount_usd": 40_000_000.00, "memo": "Excess cash distribution", "updated_at": "2023-07-01"},

    # INV-104 (GGG) - Paid in: $390M, Distributions: $85M
    {"cf_id": "CF-0012", "deal_id": "INV-104", "fund_id": "FUND-V", "cf_date": "2022-05-10", "cf_type": "CAPITAL_CALL", "amount_usd": -340_000_000.00, "memo": "Initial buyout equity", "updated_at": "2022-05-11"},
    {"cf_id": "CF-0013", "deal_id": "INV-104", "fund_id": "FUND-V", "cf_date": "2023-10-05", "cf_type": "ADD_ON_EQUITY", "amount_usd": -50_000_000.00, "memo": "European automation add-on", "updated_at": "2023-10-06"},
    {"cf_id": "CF-0014", "deal_id": "INV-104", "fund_id": "FUND-V", "cf_date": "2024-12-10", "cf_type": "DIVIDEND_RECAP", "amount_usd": 85_000_000.00, "memo": "Dividend recapitalization", "updated_at": "2024-12-11"},

    # INV-105 (WSO) - Paid in: $250M, Distributions: $30M
    {"cf_id": "CF-0015", "deal_id": "INV-105", "fund_id": "FUND-V", "cf_date": "2023-02-14", "cf_type": "CAPITAL_CALL", "amount_usd": -250_000_000.00, "memo": "Initial buyout equity", "updated_at": "2023-02-15"},
    {"cf_id": "CF-0016", "deal_id": "INV-105", "fund_id": "FUND-V", "cf_date": "2024-09-20", "cf_type": "DIVIDEND_RECAP", "amount_usd": 30_000_000.00, "memo": "Operating cash distribution", "updated_at": "2024-09-21"},
]

# Quarterly Fair Market Value (NAV) marks in Investran
VALUATIONS: list[dict[str, Any]] = [
    {"val_id": "VAL-2024Q4-101", "deal_id": "INV-101", "as_of_date": "2024-12-31", "nav_usd": 740_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 16.5, "updated_at": "2025-02-15"},
    {"val_id": "VAL-2024Q4-102", "deal_id": "INV-102", "as_of_date": "2024-12-31", "nav_usd": 565_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 18.0, "updated_at": "2025-02-15"},
    {"val_id": "VAL-2024Q4-103", "deal_id": "INV-103", "as_of_date": "2024-12-31", "nav_usd": 295_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 13.0, "updated_at": "2025-02-15"},
    {"val_id": "VAL-2024Q4-104", "deal_id": "INV-104", "as_of_date": "2024-12-31", "nav_usd": 520_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 15.5, "updated_at": "2025-02-15"},
    {"val_id": "VAL-2024Q4-105", "deal_id": "INV-105", "as_of_date": "2024-12-31", "nav_usd": 360_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 14.5, "updated_at": "2025-02-15"},

    {"val_id": "VAL-2025Q4-101", "deal_id": "INV-101", "as_of_date": "2025-12-31", "nav_usd": 815_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 17.0, "updated_at": "2026-02-15"},
    {"val_id": "VAL-2025Q4-102", "deal_id": "INV-102", "as_of_date": "2025-12-31", "nav_usd": 630_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 18.5, "updated_at": "2026-02-15"},
    {"val_id": "VAL-2025Q4-103", "deal_id": "INV-103", "as_of_date": "2025-12-31", "nav_usd": 310_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 13.5, "updated_at": "2026-02-15"},
    {"val_id": "VAL-2025Q4-104", "deal_id": "INV-104", "as_of_date": "2025-12-31", "nav_usd": 590_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 16.0, "updated_at": "2026-02-15"},
    {"val_id": "VAL-2025Q4-105", "deal_id": "INV-105", "as_of_date": "2025-12-31", "nav_usd": 410_000_000.00, "valuation_method": "EV_EBITDA_MULTIPLE", "ebitda_multiple": 15.0, "updated_at": "2026-02-15"},
]

# Mock PortCo Operational / HR Metrics (NetSuite / iLEVEL feed)
# Notice it uses subsidiary_id (NOT Investran deal_id, NOT SEC CIK)
PORTCO_OPS: list[dict[str, Any]] = [
    {"subsidiary_id": "NS-SUB-01", "ticker_code": "FAST", "reporting_period": "2024-12-31", "employee_count": 23702, "active_locations": 3628, "hq_state": "MN", "ceo_name": "Daniel Florness", "erp_system": "NetSuite", "updated_at": "2025-02-20"},
    {"subsidiary_id": "NS-SUB-02", "ticker_code": "ROL",  "reporting_period": "2024-12-31", "employee_count": 20334, "active_locations": 800,  "hq_state": "GA", "ceo_name": "Jerry Gahlhoff",  "erp_system": "NetSuite", "updated_at": "2025-02-20"},
    {"subsidiary_id": "NS-SUB-03", "ticker_code": "POOL", "reporting_period": "2024-12-31", "employee_count": 6000,  "active_locations": 448,  "hq_state": "LA", "ceo_name": "Peter Arvan",     "erp_system": "NetSuite", "updated_at": "2025-02-20"},
    {"subsidiary_id": "NS-SUB-04", "ticker_code": "GGG",  "reporting_period": "2024-12-31", "employee_count": 4000,  "active_locations": 32,   "hq_state": "MN", "ceo_name": "Mark Sheahan",    "erp_system": "SAP S/4HANA", "updated_at": "2025-02-20"},
    {"subsidiary_id": "NS-SUB-05", "ticker_code": "WSO",  "reporting_period": "2024-12-31", "employee_count": 7250,  "active_locations": 691,  "hq_state": "FL", "ceo_name": "Albert Nahmad",   "erp_system": "NetSuite", "updated_at": "2025-02-20"},
]


# ---------------------------------------------------------------------------
# Middleware / Helpers: Auth + Simulated 429 Rate Limit + Pagination
# ---------------------------------------------------------------------------

def _verify_auth_and_rate_limit(x_api_key: Optional[str]) -> None:
    global _request_counter
    if x_api_key != API_KEY:
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-API-Key header. Expected mock PE API key.",
        )
    _request_counter += 1
    if SIMULATE_RATE_LIMIT and RATE_LIMIT_EVERY_N > 0 and (_request_counter % RATE_LIMIT_EVERY_N == 0):
        raise HTTPException(
            status_code=429,
            detail="Simulated rate limit exceeded (429). Orchestrator should retry with backoff.",
            headers={"Retry-After": "1"},
        )


def _paginate(
    rows: list[dict[str, Any]],
    page: int,
    page_size: int,
    updated_since: Optional[date] = None,
) -> dict[str, Any]:
    filtered = rows
    if updated_since is not None:
        cutoff = updated_since.isoformat()
        filtered = [r for r in rows if r.get("updated_at", "") >= cutoff]

    total = len(filtered)
    start = (page - 1) * page_size
    end = start + page_size
    items = filtered[start:end]
    return {
        "page": page,
        "page_size": page_size,
        "total_count": total,
        "has_more": end < total,
        "data": items,
    }


@app.get("/health", tags=["System"])
def health() -> dict[str, Any]:
    """Unauthenticated health check for orchestration readiness probes."""
    return {
        "status": "ok",
        "service": "pe-finance-mock-api",
        "simulate_rate_limit": SIMULATE_RATE_LIMIT,
        "rate_limit_every_n": RATE_LIMIT_EVERY_N,
    }


# ---------------------------------------------------------------------------
# System 1: Mock Investran (Fund GL & Capital Activity)
# ---------------------------------------------------------------------------

@app.get("/investran/v1/funds", tags=["Investran (Fund GL)"])
def list_funds(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    updated_since: Optional[date] = Query(None, description="Incremental filter YYYY-MM-DD"),
    x_api_key: Optional[str] = Header(None),
) -> dict[str, Any]:
    _verify_auth_and_rate_limit(x_api_key)
    return _paginate(FUNDS, page, page_size, updated_since)


@app.get("/investran/v1/deals", tags=["Investran (Fund GL)"])
def list_deals(
    page: int = Query(1, ge=1),
    page_size: int = Query(3, ge=1, le=100, description="Small default page_size to force pagination"),
    updated_since: Optional[date] = Query(None),
    x_api_key: Optional[str] = Header(None),
) -> dict[str, Any]:
    _verify_auth_and_rate_limit(x_api_key)
    return _paginate(DEALS, page, page_size, updated_since)


@app.get("/investran/v1/cashflows", tags=["Investran (Fund GL)"])
def list_cashflows(
    page: int = Query(1, ge=1),
    page_size: int = Query(5, ge=1, le=100),
    updated_since: Optional[date] = Query(None),
    x_api_key: Optional[str] = Header(None),
) -> dict[str, Any]:
    _verify_auth_and_rate_limit(x_api_key)
    return _paginate(CASHFLOWS, page, page_size, updated_since)


@app.get("/investran/v1/valuations", tags=["Investran (Fund GL)"])
def list_valuations(
    page: int = Query(1, ge=1),
    page_size: int = Query(5, ge=1, le=100),
    updated_since: Optional[date] = Query(None),
    x_api_key: Optional[str] = Header(None),
) -> dict[str, Any]:
    _verify_auth_and_rate_limit(x_api_key)
    return _paginate(VALUATIONS, page, page_size, updated_since)


# ---------------------------------------------------------------------------
# System 2: Mock PortCo Ops / NetSuite HR Feed
# ---------------------------------------------------------------------------

@app.get("/portco/v1/ops_metrics", tags=["PortCo Ops (NetSuite / iLEVEL)"])
def list_portco_ops(
    page: int = Query(1, ge=1),
    page_size: int = Query(3, ge=1, le=100),
    updated_since: Optional[date] = Query(None),
    x_api_key: Optional[str] = Header(None),
) -> dict[str, Any]:
    _verify_auth_and_rate_limit(x_api_key)
    return _paginate(PORTCO_OPS, page, page_size, updated_since)
