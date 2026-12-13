# Power BI Build Guide: PE Portfolio Performance

Mirrors [streamlit_pe_app.py](streamlit_pe_app.py) in Power BI Desktop.
Source: Snowflake `FDE_LAB.MART` (warehouse `FDE_WH`).

## 1. Connect

1. Get Data → Snowflake.
2. Server: your account URL, e.g. `xy12345.us-east-1.snowflakecomputing.com`.
3. Warehouse: `FDE_WH`. Advanced options: Database `FDE_LAB`, Role `BI_MART_READER` (if the field appears).
4. Authentication:
   - Build/testing: Microsoft account or browser SSO with your own user (needs SELECT on `FDE_LAB.MART`).
   - Publish/scheduled refresh: username `PBI_READER`, password = PAT secret from [setup_powerbi_user.sql](sql/setup_powerbi_user.sql). Keep to the read-only role rule.
5. Navigator: tick `MART.PORTCO_PERFORMANCE`, `MART.FUND_SUMMARY`, `MART.PIPELINE_HEALTH` → Load.

## 2. Model

- Relationship: `FUND_SUMMARY[FUND_ID]` (one) → `PORTCO_PERFORMANCE[FUND_ID]` (many), single direction from the fund table.
- `PIPELINE_HEALTH`: no relationships.
- Storage mode: Import.

## 3. DAX Measures

```dax
Capital Invested      = SUM ( PORTCO_PERFORMANCE[PAID_IN_CAPITAL_USD] )
Cash Returned         = SUM ( PORTCO_PERFORMANCE[DISTRIBUTIONS_USD] )
Current NAV           = SUM ( PORTCO_PERFORMANCE[CURRENT_NAV_USD] )
Total Employees       = SUM ( PORTCO_PERFORMANCE[EMPLOYEE_COUNT] )
Portfolio MOIC / TVPI = DIVIDE ( [Cash Returned] + [Current NAV], [Capital Invested], 0 )
Portfolio DPI         = DIVIDE ( [Cash Returned], [Capital Invested], 0 )

Health Banner =
VAR h = MAX ( PIPELINE_HEALTH[OVERALL_HEALTH] )
RETURN
    "Status: " & h
    & "  |  Last refreshed (UTC): " & FORMAT ( MAX ( PIPELINE_HEALTH[LAST_REFRESHED_UTC] ), "yyyy-mm-dd hh:mm" )
    & "  |  Age: " & MAX ( PIPELINE_HEALTH[DATA_AGE_MINUTES] ) & " min"
    & "  |  Failed controls: " & MAX ( PIPELINE_HEALTH[FAILED_CHECKS] ) & "/" & MAX ( PIPELINE_HEALTH[TOTAL_CHECKS] )
    & "  |  Run: " & MAX ( PIPELINE_HEALTH[LATEST_RUN_ID] )

Health Color = IF ( MAX ( PIPELINE_HEALTH[OVERALL_HEALTH] ) = "HEALTHY", "#2E7D32", "#C62828" )
```

Names use "Portfolio" for DPI and MOIC because a measure can't share a name with a column in the same table.

## 4. Report Layout (top to bottom)

1. **Title** text box: "Private Equity Portfolio Performance".
2. **Card**: `Health Banner`. Format → Background → fx → Based on field → `Health Color`.
3. **Slicer**: `FUND_SUMMARY[FUND_ID]`, dropdown, "Select all" on.
4. **Six cards**: Capital Invested, Cash Returned, Current NAV, Portfolio MOIC / TVPI, Portfolio DPI, Total Employees. Money cards format: `$#,0,,"M"`. Ratio cards format: `0.00"x"`.
5. **Clustered bar**: Axis `TICKER`, values `MOIC_TVPI`, `DPI`. Title "Fund Return Multiple (MOIC by PortCo)". Summarization: Don't summarize. Sort by `MOIC_TVPI` descending.
6. **Clustered bar**: Axis `TICKER`, values `OPERATING_MARGIN_PCT`, `NET_MARGIN_PCT`. Title "PortCo Operating Margin %". Summarization: Don't summarize.
7. **Table** columns, in order: `DEAL_ID`, `FUND_ID`, `TICKER`, `PORTCO_NAME`, `SECTOR`, `ACQUISITION_DATE`, `HOLD_PERIOD_YEARS`, `EMPLOYEE_COUNT`, `REVENUE_USD`, `OPERATING_MARGIN_PCT`, `PAID_IN_CAPITAL_USD`, `DISTRIBUTIONS_USD`, `CURRENT_NAV_USD`, `DPI`, `MOIC_TVPI`, `REVENUE_PER_EMPLOYEE_USD`, `_REFRESHED_AT_UTC`. All columns: Don't summarize.

## 5. Publish and Refresh

- Publish to a workspace, then set a Snowflake cloud connection with `PBI_READER` and the PAT.
- Schedule refresh. The PAT expires in 30 days (`DAYS_TO_EXPIRY = 30`); rotate it and update the connection before then.

## 6. Known Issues in setup_powerbi_user.sql

- The PAT `ADD` statement appears twice (lines 33–35 and 38–40). The second run fails because `pbi_desktop_pat` already exists. Run it once.
- `ROTATE` (line 42) invalidates the earlier secret. Use the newest one.
- `LAB_DEV_NET_POLICY` allows `0.0.0.0/0`. Restrict to your office IP before anything beyond the lab.
