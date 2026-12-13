# Challenge 02: PE Finance API Orchestration (FDE Manager Lab)

A simplified, **one-VS-Code-window** lab that simulates how a Forward Deployed Engineer (FDE) orchestrates Private Equity finance data across external + internal REST APIs into **Snowflake (`FDE_LAB`)**.

---

## Architecture (2 API Sources → 1 Orchestrator → Snowflake)

```
  [LIVE Public REST API]                 [Local Mock REST APIs - 1 file]
  SEC EDGAR (data.sec.gov)               mock_investran_api.py (localhost:8000)
  - Audited 10-K Financials              - /investran/v1/* (Funds, Deals, Cashflows, NAV)
  - Custom User-Agent header             - /portco/v1/ops_metrics (Headcount, Locations, ERP)
  - Real XBRL tag drift                  - X-API-Key auth, Pagination, 429 Rate Limit
             \                                       /
              \--------- orchestrate.py ------------/
                                |
                                v
                     Snowflake (FDE_LAB)
        RAW -> STAGING (Crosswalk + Tie-outs) -> MART
          - MART.PORTCO_PERFORMANCE (MOIC, DPI, RVPI, Margin, Rev/Employee)
          - MART.FUND_SUMMARY
          - STAGING.RECONCILIATION_CHECKS
          - RAW.ORCHESTRATION_RUN_LOG
```

---

## Quick Start (All Inside One VS Code Window)

### Step 1 — Test the LIVE Public Financial REST API (Zero Setup)
Run this in the VS Code integrated terminal (`Ctrl + ~`):
```powershell
cd c:\Users\shake\finance_fde_lab\challenge02
python orchestrate.py --sec-only
```
This calls **SEC EDGAR (`data.sec.gov`)** live — no login or credit card required — and extracts real audited 10-K financials for 5 industrial/services companies (`FAST`, `ROL`, `POOL`, `GGG`, `WSO`).

### Step 2 — Start the Mock Investran + PortCo Ops API Server
Open a **second terminal tab** in VS Code (`+` button in the terminal panel):
```powershell
cd c:\Users\shake\finance_fde_lab\challenge02
python -m uvicorn mock_investran_api:app --reload --port 8000
```
- Optional: open `http://localhost:8000/docs` in your browser to inspect and click-test every endpoint (Swagger UI — no Postman needed).

### Step 3 — Run Full Orchestration Dry-Run (Both APIs + PE Dashboard)
Back in your first terminal tab:
```powershell
python orchestrate.py --dry-run
```
Watch the terminal output:
- Pulls live SEC EDGAR financials
- Loops through paginated Investran & PortCo Ops endpoints
- Automatically recovers from simulated **`429 Rate Limit`** responses
- Saves CSV snapshots to `challenge02/out/`
- Prints the combined **PE Portfolio Company Performance** table + **Reconciliation Controls**

### Step 4 — Load Directly into Snowflake (`FDE_LAB`)
1. Install the Snowflake Python connector once:
   ```powershell
   pip install snowflake-connector-python
   ```
2. Copy `.env.example` to `.env` and fill in your Snowflake account/user (and password or `SNOWFLAKE_AUTHENTICATOR=externalbrowser`).
3. Run the live pipeline:
   ```powershell
   python orchestrate.py
   ```
4. Query your finished tables right inside the VS Code Snowflake extension:
   ```sql
   SELECT * FROM FDE_LAB.MART.PORTCO_PERFORMANCE;
   SELECT * FROM FDE_LAB.MART.FUND_SUMMARY;
   SELECT * FROM FDE_LAB.STAGING.RECONCILIATION_CHECKS;
   SELECT * FROM FDE_LAB.RAW.ORCHESTRATION_RUN_LOG ORDER BY started_at_utc DESC;
   ```

---

## FDE Manager Design Review Checklist

When managing FDEs building PE/finance pipelines, use this lab's exact failure modes as your review rubric:

| Control Area | What This Lab Demonstrates | Question to Ask Your FDE |
|---|---|---|
| **Entity Resolution** | Investran uses `INV-101`, NetSuite uses `NS-SUB-01`, SEC uses `0000815556` | *"Where does the entity crosswalk live, who owns updates when we close a new deal, and how do we alert on unmapped entities?"* |
| **API Resilience** | `429 Too Many Requests` with `Retry-After` + paginated loops | *"What happens if NetSuite throttles us mid-page at 2 AM? Do we lose half the month's journals?"* |
| **Schema / Tag Drift** | Different companies use different US-GAAP XBRL revenue tags | *"How do we catch it when a PortCo renames a GL account or API field?"* |
| **Idempotency** | Re-running `orchestrate.py` twice produces identical totals | *"If Airflow/Prefect retries this job 3 times, do capital calls triple-count?"* |
| **Financial Tie-Out** | `STAGING.RECONCILIATION_CHECKS` asserts `RAW` paid-in == `MART` paid-in | *"Show me the automated tie-out proving our dashboard matches Investran to the penny."* |
| **Observability** | `RAW.ORCHESTRATION_RUN_LOG` tracks run_id, row counts, 429 retries, status | *"When the CFO asks 'is this morning's data fresh?', where do we check in 10 seconds?"* |
