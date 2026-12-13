-- =====================================================================
-- Challenge 02: PE Portfolio Orchestration — STAGING & MART SQL
-- Combines:
--   1. LIVE SEC EDGAR financials (PortCo P&L + Balance Sheet)
--   2. Mock Investran Fund GL (Capital Invested, Distributions, NAV)
--   3. Mock PortCo Ops / NetSuite (Headcount, Locations, ERP)
-- =====================================================================

USE WAREHOUSE FDE_WH;
USE DATABASE FDE_LAB;

-- 1. STAGING: Entity Crosswalk (resolves Investran deal_id <-> NetSuite subsidiary_id <-> SEC CIK)
CREATE OR REPLACE TABLE STAGING.ENTITY_CROSSWALK AS
SELECT
    d.deal_id,
    d.fund_id,
    d.investran_entity_name,
    d.ticker_ref                                       AS canonical_ticker,
    o.subsidiary_id,
    s.cik                                              AS sec_cik,
    s.sec_entity_name
FROM RAW.INVESTRAN_DEALS d
LEFT JOIN RAW.PORTCO_OPS_METRICS o
       ON UPPER(TRIM(d.ticker_ref)) = UPPER(TRIM(o.ticker_code))
LEFT JOIN (
    SELECT DISTINCT cik, ticker, sec_entity_name
    FROM RAW.SEC_PORTCO_FINANCIALS
) s
       ON UPPER(TRIM(d.ticker_ref)) = UPPER(TRIM(s.ticker));

-- 2. STAGING: Latest Annual PortCo Financials from SEC EDGAR
CREATE OR REPLACE TABLE STAGING.STG_PORTCO_LATEST_FINANCIALS AS
WITH ranked AS (
    SELECT
        *,
        ROW_NUMBER() OVER (PARTITION BY cik ORDER BY fiscal_year DESC, period_end_date DESC) AS rn
    FROM RAW.SEC_PORTCO_FINANCIALS
)
SELECT
    cik,
    ticker,
    sec_entity_name,
    sic_description,
    fiscal_year,
    period_end_date,
    revenue_usd,
    operating_income_usd,
    net_income_usd,
    cash_usd,
    long_term_debt_usd,
    total_assets_usd,
    ROUND(DIV0(operating_income_usd, revenue_usd) * 100, 2) AS operating_margin_pct,
    ROUND(DIV0(net_income_usd, revenue_usd) * 100, 2)       AS net_margin_pct
FROM ranked
WHERE rn = 1;

-- 3. STAGING: Investran Fund Cashflow Rollup + Latest NAV per Deal
CREATE OR REPLACE TABLE STAGING.STG_INVESTRAN_RETURNS AS
WITH cf_agg AS (
    SELECT
        deal_id,
        SUM(CASE WHEN amount_usd < 0 THEN ABS(amount_usd) ELSE 0 END) AS paid_in_capital_usd,
        SUM(CASE WHEN amount_usd > 0 THEN amount_usd      ELSE 0 END) AS distributions_usd,
        COUNT(*)                                                      AS cashflow_event_count,
        MIN(cf_date)                                                  AS first_cashflow_date,
        MAX(cf_date)                                                  AS last_cashflow_date
    FROM RAW.INVESTRAN_CASHFLOWS
    GROUP BY deal_id
),
latest_nav AS (
    SELECT
        deal_id,
        as_of_date       AS nav_as_of_date,
        nav_usd,
        ebitda_multiple  AS valuation_multiple
    FROM (
        SELECT *, ROW_NUMBER() OVER (PARTITION BY deal_id ORDER BY as_of_date DESC) AS rn
        FROM RAW.INVESTRAN_VALUATIONS
    )
    WHERE rn = 1
)
SELECT
    c.deal_id,
    c.paid_in_capital_usd,
    c.distributions_usd,
    COALESCE(n.nav_usd, 0)                                        AS current_nav_usd,
    c.distributions_usd + COALESCE(n.nav_usd, 0)                  AS total_value_usd,
    (c.distributions_usd + COALESCE(n.nav_usd, 0)) - c.paid_in_capital_usd AS net_gain_usd,
    ROUND(DIV0(c.distributions_usd, c.paid_in_capital_usd), 2)    AS dpi,
    ROUND(DIV0(COALESCE(n.nav_usd, 0), c.paid_in_capital_usd), 2) AS rvpi,
    ROUND(DIV0(c.distributions_usd + COALESCE(n.nav_usd, 0), c.paid_in_capital_usd), 2) AS moic_tvpi,
    n.nav_as_of_date,
    n.valuation_multiple,
    c.cashflow_event_count
FROM cf_agg c
LEFT JOIN latest_nav n
       ON c.deal_id = n.deal_id;

-- 4. MART: Executive PE Portfolio Company Performance Table
CREATE OR REPLACE TABLE MART.PORTCO_PERFORMANCE AS
SELECT
    -- Identification & Deal Profile
    d.deal_id,
    f.fund_id,
    f.fund_name,
    f.vintage_year,
    x.canonical_ticker                                         AS ticker,
    COALESCE(fin.sec_entity_name, d.investran_entity_name)     AS portco_name,
    d.investran_entity_name                                    AS investran_legal_entity,
    x.subsidiary_id                                            AS netsuite_subsidiary_id,
    x.sec_cik,
    d.sector,
    d.deal_lead,
    d.acquisition_date,
    ROUND(DATEDIFF('day', d.acquisition_date, CURRENT_DATE()) / 365.25, 1) AS hold_period_years,
    d.ownership_pct,

    -- Internal PE Fund Returns (Investran)
    r.paid_in_capital_usd,
    r.distributions_usd,
    r.current_nav_usd,
    r.total_value_usd,
    r.net_gain_usd,
    r.dpi,
    r.rvpi,
    r.moic_tvpi,
    r.valuation_multiple,
    r.nav_as_of_date,

    -- PortCo Audited Profitability (LIVE SEC EDGAR)
    fin.fiscal_year                                            AS latest_fiscal_year,
    fin.revenue_usd,
    fin.operating_income_usd,
    fin.operating_margin_pct,
    fin.net_income_usd,
    fin.net_margin_pct,
    fin.cash_usd,
    fin.long_term_debt_usd,

    -- PortCo Operational / HR Metrics (NetSuite / Ops)
    ops.employee_count,
    ops.active_locations,
    ops.hq_state,
    ops.erp_system,
    ROUND(DIV0(fin.revenue_usd, ops.employee_count), 0)        AS revenue_per_employee_usd,
    ROUND(DIV0(fin.operating_income_usd, ops.employee_count), 0) AS op_income_per_employee_usd,

    -- Pipeline Lineage & Freshness Metadata
    d.run_id                                                   AS _run_id,
    CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ AS _refreshed_at_utc
FROM RAW.INVESTRAN_DEALS d
LEFT JOIN RAW.INVESTRAN_FUNDS f
       ON d.fund_id = f.fund_id
LEFT JOIN STAGING.ENTITY_CROSSWALK x
       ON d.deal_id = x.deal_id
LEFT JOIN STAGING.STG_INVESTRAN_RETURNS r
       ON d.deal_id = r.deal_id
LEFT JOIN STAGING.STG_PORTCO_LATEST_FINANCIALS fin
       ON x.sec_cik = fin.cik
LEFT JOIN RAW.PORTCO_OPS_METRICS ops
       ON x.subsidiary_id = ops.subsidiary_id
ORDER BY r.moic_tvpi DESC;

-- 5. MART: Fund-Level Rollup Summary
CREATE OR REPLACE TABLE MART.FUND_SUMMARY AS
SELECT
    fund_id,
    fund_name,
    vintage_year,
    COUNT(DISTINCT deal_id)                                     AS portco_count,
    SUM(paid_in_capital_usd)                                    AS total_invested_usd,
    SUM(distributions_usd)                                      AS total_distributions_usd,
    SUM(current_nav_usd)                                        AS total_nav_usd,
    SUM(total_value_usd)                                        AS total_value_usd,
    SUM(net_gain_usd)                                           AS total_net_gain_usd,
    ROUND(DIV0(SUM(distributions_usd), SUM(paid_in_capital_usd)), 2) AS fund_dpi,
    ROUND(DIV0(SUM(current_nav_usd), SUM(paid_in_capital_usd)), 2)   AS fund_rvpi,
    ROUND(DIV0(SUM(total_value_usd), SUM(paid_in_capital_usd)), 2)   AS fund_tvpi_moic,
    SUM(employee_count)                                         AS total_portfolio_employees,
    SUM(revenue_usd)                                            AS combined_portco_revenue_usd,
    MAX(_run_id)                                                AS _run_id,
    MAX(_refreshed_at_utc)                                      AS _refreshed_at_utc
FROM MART.PORTCO_PERFORMANCE
GROUP BY fund_id, fund_name, vintage_year
ORDER BY vintage_year;

-- 6. RECONCILIATION / DATA QUALITY AUDIT VIEW (FDE Manager Control Check)
CREATE OR REPLACE VIEW STAGING.RECONCILIATION_CHECKS AS
SELECT
    'UNMAPPED_SEC_ENTITIES' AS check_name,
    COUNT(*)                AS exception_count,
    CASE WHEN COUNT(*) = 0 THEN 'PASS' ELSE 'FAIL' END AS status
FROM STAGING.ENTITY_CROSSWALK
WHERE sec_cik IS NULL

UNION ALL

SELECT
    'UNMAPPED_NETSUITE_ENTITIES' AS check_name,
    COUNT(*)                     AS exception_count,
    CASE WHEN COUNT(*) = 0 THEN 'PASS' ELSE 'FAIL' END AS status
FROM STAGING.ENTITY_CROSSWALK
WHERE subsidiary_id IS NULL

UNION ALL

SELECT
    'PAID_IN_TIEOUT_DIFF_USD' AS check_name,
    ABS(
        (SELECT SUM(ABS(amount_usd)) FROM RAW.INVESTRAN_CASHFLOWS WHERE amount_usd < 0)
        - (SELECT SUM(paid_in_capital_usd) FROM MART.PORTCO_PERFORMANCE)
    ) AS exception_count,
    CASE
        WHEN ABS(
            (SELECT SUM(ABS(amount_usd)) FROM RAW.INVESTRAN_CASHFLOWS WHERE amount_usd < 0)
            - (SELECT SUM(paid_in_capital_usd) FROM MART.PORTCO_PERFORMANCE)
        ) < 0.01 THEN 'PASS'
        ELSE 'FAIL'
    END AS status;

-- 7. MART: Dashboard Freshness & Controls Banner (1-row status for CFO / Admin)
CREATE OR REPLACE VIEW MART.PIPELINE_HEALTH AS
WITH latest_run AS (
    SELECT *
    FROM RAW.ORCHESTRATION_RUN_LOG
    ORDER BY started_at_utc DESC
    LIMIT 1
),
controls AS (
    SELECT
        COUNT(*) AS total_checks,
        SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END) AS failed_checks
    FROM STAGING.RECONCILIATION_CHECKS
)
SELECT
    r.run_id                                                   AS latest_run_id,
    r.status                                                   AS pipeline_status,
    r.started_at_utc,
    r.finished_at_utc                                          AS last_refreshed_utc,
    DATEDIFF('minute', r.finished_at_utc, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ) AS data_age_minutes,
    r.retry_429_count,
    c.total_checks,
    c.failed_checks,
    CASE WHEN r.status = 'SUCCESS' AND c.failed_checks = 0 THEN 'HEALTHY' ELSE 'ACTION_REQUIRED' END AS overall_health
FROM latest_run r
CROSS JOIN controls c;
