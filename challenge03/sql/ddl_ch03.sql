-- =====================================================================
-- Challenge 03: 24-Hour Live Multi-Feed Incremental Pipeline — RAW DDL
-- Feeds:
--   1. Expanded SEC EDGAR (15 companies: 10-K + 10-Q + live 8-K/Form 4)
--   2. Finnhub (live quotes + 24/7 company news + profiles)
--   3. Coinbase (24/7 live BTC-USD & ETH-USD ticks + 24h stats)
-- =====================================================================

USE WAREHOUSE FDE_WH;
USE DATABASE FDE_LAB;

CREATE SCHEMA IF NOT EXISTS FDE_LAB.RAW;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.STAGING;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.MART;

-- 1. Watermark Control Table (tracks incremental cursors + lookback buffers)
CREATE TABLE IF NOT EXISTS RAW.CH03_WATERMARKS (
    source_name        VARCHAR(60)   NOT NULL,
    last_watermark     VARCHAR(40),
    lookback_days      NUMBER(5,0)   DEFAULT 1,
    last_run_id        VARCHAR(50),
    updated_at_utc     TIMESTAMP_NTZ
);

-- 2. Run Observability Log (tracks inserts/updates/changes per run over 24h)
CREATE TABLE IF NOT EXISTS RAW.CH03_RUN_LOG (
    run_id                VARCHAR(50)   NOT NULL,
    started_at_utc        TIMESTAMP_NTZ NOT NULL,
    finished_at_utc       TIMESTAMP_NTZ,
    duration_sec          NUMBER(10,2),
    status                VARCHAR(20)   NOT NULL,
    sec_fin_merged        NUMBER(10,0),
    sec_filings_merged    NUMBER(10,0),
    finnhub_quotes_added  NUMBER(10,0),
    finnhub_news_merged   NUMBER(10,0),
    coinbase_ticks_added  NUMBER(10,0),
    retry_429_count       NUMBER(10,0),
    error_message         VARCHAR(2000)
);

-- 3. Feed 1A: Expanded SEC EDGAR Financials (10-K + 10-Q, multi-year, merged by key)
CREATE TABLE IF NOT EXISTS RAW.CH03_SEC_FINANCIALS (
    cik                   VARCHAR(10)   NOT NULL,
    ticker                VARCHAR(10)   NOT NULL,
    entity_name           VARCHAR(200),
    form_type             VARCHAR(10)   NOT NULL,  -- 10-K, 10-Q, 10-K/A, 10-Q/A
    fiscal_year           NUMBER(4,0)   NOT NULL,
    fiscal_period         VARCHAR(10)   NOT NULL,  -- FY, Q1, Q2, Q3, Q4
    period_end_date       DATE          NOT NULL,
    filed_date            DATE,
    revenue_usd           NUMBER(20,2),
    operating_income_usd  NUMBER(20,2),
    net_income_usd        NUMBER(20,2),
    cash_usd              NUMBER(20,2),
    total_assets_usd      NUMBER(20,2),
    run_id                VARCHAR(50),
    loaded_at_utc         TIMESTAMP_NTZ
);

-- 4. Feed 1B: Live SEC Filings Stream (8-K, Form 4, 10-Q, 10-K — merged by accession_number)
CREATE TABLE IF NOT EXISTS RAW.CH03_SEC_FILINGS (
    accession_number      VARCHAR(40)   NOT NULL,
    cik                   VARCHAR(10)   NOT NULL,
    ticker                VARCHAR(10)   NOT NULL,
    form_type             VARCHAR(20),
    filing_date           DATE,
    report_date           DATE,
    primary_doc_desc      VARCHAR(300),
    run_id                VARCHAR(50),
    loaded_at_utc         TIMESTAMP_NTZ
);

-- 5. Feed 2A: Finnhub Live Equity Quotes (time-series append every run)
CREATE TABLE IF NOT EXISTS RAW.CH03_FINNHUB_QUOTES (
    tick_id               VARCHAR(60)   NOT NULL,
    ticker                VARCHAR(10)   NOT NULL,
    price_usd             NUMBER(18,4),
    change_usd            NUMBER(18,4),
    change_pct            NUMBER(10,4),
    day_high_usd          NUMBER(18,4),
    day_low_usd           NUMBER(18,4),
    open_usd              NUMBER(18,4),
    prev_close_usd        NUMBER(18,4),
    quote_ts_utc          TIMESTAMP_NTZ,
    captured_at_utc       TIMESTAMP_NTZ NOT NULL,
    run_id                VARCHAR(50)
);

-- 6. Feed 2B: Finnhub Live Company News (24/7 changing feed, merged by news_id)
CREATE TABLE IF NOT EXISTS RAW.CH03_FINNHUB_NEWS (
    news_id               NUMBER(20,0)  NOT NULL,
    ticker                VARCHAR(10)   NOT NULL,
    published_at_utc      TIMESTAMP_NTZ,
    source_name           VARCHAR(100),
    headline              VARCHAR(500),
    category              VARCHAR(50),
    url                   VARCHAR(1000),
    run_id                VARCHAR(50),
    loaded_at_utc         TIMESTAMP_NTZ
);

-- 7. Feed 2C: Finnhub Company Profiles (merged by ticker)
CREATE TABLE IF NOT EXISTS RAW.CH03_FINNHUB_PROFILES (
    ticker                VARCHAR(10)   NOT NULL,
    company_name          VARCHAR(200),
    finnhub_industry      VARCHAR(100),
    country               VARCHAR(20),
    market_cap_musd       NUMBER(20,2),
    shares_out_m          NUMBER(20,4),
    ipo_date              DATE,
    run_id                VARCHAR(50),
    loaded_at_utc         TIMESTAMP_NTZ
);

-- 8. Feed 3: Coinbase 24/7 Live Crypto Ticks (BTC-USD & ETH-USD, time-series append)
CREATE TABLE IF NOT EXISTS RAW.CH03_COINBASE_TICKS (
    tick_id               VARCHAR(60)   NOT NULL,
    product_id            VARCHAR(20)   NOT NULL,  -- BTC-USD, ETH-USD
    spot_price_usd        NUMBER(18,4),
    buy_price_usd         NUMBER(18,4),
    sell_price_usd        NUMBER(18,4),
    spread_bps            NUMBER(10,2),
    open_24h_usd          NUMBER(18,4),
    high_24h_usd          NUMBER(18,4),
    low_24h_usd           NUMBER(18,4),
    volume_24h            NUMBER(20,6),
    captured_at_utc       TIMESTAMP_NTZ NOT NULL,
    run_id                VARCHAR(50)
);
