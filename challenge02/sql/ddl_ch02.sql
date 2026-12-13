-- =====================================================================
-- Challenge 02: PE Portfolio Orchestration — Snowflake RAW DDL
-- Uses the existing FDE_WH warehouse and FDE_LAB database from Challenge 01.
-- =====================================================================

USE WAREHOUSE FDE_WH;
USE DATABASE FDE_LAB;

CREATE SCHEMA IF NOT EXISTS FDE_LAB.RAW;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.STAGING;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.MART;

-- 1. Pipeline Observability: Every orchestrator run logs here
CREATE TABLE IF NOT EXISTS RAW.ORCHESTRATION_RUN_LOG (
    run_id              VARCHAR(40)   NOT NULL,
    started_at_utc      TIMESTAMP_NTZ NOT NULL,
    finished_at_utc     TIMESTAMP_NTZ,
    status              VARCHAR(20)   NOT NULL,  -- RUNNING | SUCCESS | FAILED
    sec_rows_loaded     NUMBER(10,0),
    investran_rows      NUMBER(10,0),
    portco_ops_rows     NUMBER(10,0),
    retry_429_count     NUMBER(10,0),
    error_message       VARCHAR(2000)
);

-- 2. Source A: LIVE SEC EDGAR API (PortCo Audited Financials)
CREATE TABLE IF NOT EXISTS RAW.SEC_PORTCO_FINANCIALS (
    cik                 VARCHAR(10)   NOT NULL,
    ticker              VARCHAR(10)   NOT NULL,
    sec_entity_name     VARCHAR(200),
    sic_description     VARCHAR(200),
    fiscal_year         NUMBER(4,0)   NOT NULL,
    period_end_date     DATE,
    form_type           VARCHAR(10),
    revenue_usd         NUMBER(20,2),
    operating_income_usd NUMBER(20,2),
    net_income_usd      NUMBER(20,2),
    cash_usd            NUMBER(20,2),
    long_term_debt_usd  NUMBER(20,2),
    total_assets_usd    NUMBER(20,2),
    extracted_at_utc    TIMESTAMP_NTZ,
    run_id              VARCHAR(40)
);

-- 3. Source B: Mock Investran API (Fund Accounting GL)
CREATE TABLE IF NOT EXISTS RAW.INVESTRAN_FUNDS (
    fund_id               VARCHAR(20)  NOT NULL,
    fund_name             VARCHAR(200),
    vintage_year          NUMBER(4,0),
    currency              VARCHAR(10),
    committed_capital_usd NUMBER(20,2),
    status                VARCHAR(40),
    updated_at            DATE,
    extracted_at_utc      TIMESTAMP_NTZ,
    run_id                VARCHAR(40)
);

CREATE TABLE IF NOT EXISTS RAW.INVESTRAN_DEALS (
    deal_id               VARCHAR(20)  NOT NULL,
    fund_id               VARCHAR(20)  NOT NULL,
    investran_entity_name VARCHAR(200),
    ticker_ref            VARCHAR(10),
    sector                VARCHAR(100),
    acquisition_date      DATE,
    ownership_pct         NUMBER(8,4),
    deal_lead             VARCHAR(100),
    status                VARCHAR(30),
    updated_at            DATE,
    extracted_at_utc      TIMESTAMP_NTZ,
    run_id                VARCHAR(40)
);

CREATE TABLE IF NOT EXISTS RAW.INVESTRAN_CASHFLOWS (
    cf_id               VARCHAR(20)  NOT NULL,
    deal_id             VARCHAR(20)  NOT NULL,
    fund_id             VARCHAR(20)  NOT NULL,
    cf_date             DATE,
    cf_type             VARCHAR(40),
    amount_usd          NUMBER(20,2), -- negative = paid-in capital, positive = distribution
    memo                VARCHAR(300),
    updated_at          DATE,
    extracted_at_utc    TIMESTAMP_NTZ,
    run_id              VARCHAR(40)
);

CREATE TABLE IF NOT EXISTS RAW.INVESTRAN_VALUATIONS (
    val_id              VARCHAR(30)  NOT NULL,
    deal_id             VARCHAR(20)  NOT NULL,
    as_of_date          DATE,
    nav_usd             NUMBER(20,2),
    valuation_method    VARCHAR(60),
    ebitda_multiple     NUMBER(8,2),
    updated_at          DATE,
    extracted_at_utc    TIMESTAMP_NTZ,
    run_id              VARCHAR(40)
);

-- 4. Source C: Mock PortCo Ops API (NetSuite / iLEVEL HR & Operational Feed)
CREATE TABLE IF NOT EXISTS RAW.PORTCO_OPS_METRICS (
    subsidiary_id       VARCHAR(20)  NOT NULL,
    ticker_code         VARCHAR(10),
    reporting_period    DATE,
    employee_count      NUMBER(10,0),
    active_locations    NUMBER(10,0),
    hq_state            VARCHAR(10),
    ceo_name            VARCHAR(100),
    erp_system          VARCHAR(50),
    updated_at          DATE,
    extracted_at_utc    TIMESTAMP_NTZ,
    run_id              VARCHAR(40)
);
