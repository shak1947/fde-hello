-- =====================================================================
-- Challenge 03: STAGING & MART SQL (Live 24h Portfolio + Change Monitor)
-- Automatically readable by Power BI (BI_MART_READER via FUTURE grants).
-- =====================================================================
USE ROLE SNOWFLAKE_INTELLIGENCE_ADMIN;
USE WAREHOUSE FDE_WH;
USE DATABASE FDE_LAB;

CREATE OR REPLACE TABLE STAGING.CH03_SEC_LATEST AS
SELECT *
FROM RAW.SEC_PORTCO_FINANCIALS
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY CIK
    ORDER BY FISCAL_YEAR DESC,
             PERIOD_END_DATE DESC NULLS LAST,
             EXTRACTED_AT_UTC DESC NULLS LAST
) = 1;

-- 1. STAGING: Latest Annual (10-K) & Latest Quarterly (10-Q) SEC Financials per Ticker
CREATE OR REPLACE TABLE STAGING.CH03_SEC_LATEST AS
WITH annual AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY period_end_date DESC, filed_date DESC) AS rn
    FROM RAW.CH03_SEC_FINANCIALS
    WHERE fiscal_period = 'FY'
),
quarterly AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY period_end_date DESC, filed_date DESC) AS rn
    FROM RAW.CH03_SEC_FINANCIALS
    WHERE fiscal_period IN ('Q1', 'Q2', 'Q3', 'Q4')
)
SELECT
    a.cik,
    a.ticker,
    a.entity_name,
    a.fiscal_year                                            AS latest_fy,
    a.period_end_date                                        AS fy_end_date,
    a.revenue_usd                                            AS fy_revenue_usd,
    a.operating_income_usd                                   AS fy_operating_income_usd,
    a.net_income_usd                                         AS fy_net_income_usd,
    ROUND(DIV0(a.operating_income_usd, a.revenue_usd)*100,2) AS fy_op_margin_pct,
    q.fiscal_period                                          AS latest_qtr_period,
    q.period_end_date                                        AS latest_qtr_end_date,
    q.revenue_usd                                            AS latest_qtr_revenue_usd,
    q.net_income_usd                                         AS latest_qtr_net_income_usd
FROM annual a
LEFT JOIN quarterly q
       ON a.ticker = q.ticker AND q.rn = 1
WHERE a.rn = 1;

-- 2. STAGING: Latest Finnhub Quote & Tick-over-Tick Price Delta
CREATE OR REPLACE TABLE STAGING.CH03_FINNHUB_LATEST_QUOTE AS
WITH ordered AS (
    SELECT
        *,
        LAG(price_usd) OVER (PARTITION BY ticker ORDER BY captured_at_utc) AS prev_tick_price_usd,
        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY captured_at_utc DESC) AS rn
    FROM RAW.CH03_FINNHUB_QUOTES
)
SELECT
    ticker,
    price_usd,
    prev_tick_price_usd,
    ROUND(price_usd - COALESCE(prev_tick_price_usd, price_usd), 4) AS tick_delta_usd,
    change_pct                                                      AS day_change_pct,
    day_high_usd,
    day_low_usd,
    captured_at_utc                                                 AS quote_captured_utc
FROM ordered
WHERE rn = 1;

-- 3. STAGING: Latest News Headline & 24h News Count per Ticker
CREATE OR REPLACE TABLE STAGING.CH03_NEWS_SUMMARY AS
WITH ranked AS (
    SELECT
        ticker,
        headline,
        published_at_utc,
        source_name,
        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY published_at_utc DESC) AS rn
    FROM RAW.CH03_FINNHUB_NEWS
),
counts AS (
    SELECT
        ticker,
        COUNT(*) AS total_news_items,
        SUM(CASE WHEN published_at_utc >= DATEADD('hour', -24, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ) THEN 1 ELSE 0 END) AS news_last_24h
    FROM RAW.CH03_FINNHUB_NEWS
    GROUP BY ticker
)
SELECT
    c.ticker,
    c.total_news_items,
    c.news_last_24h,
    r.headline         AS latest_headline,
    r.published_at_utc AS latest_news_utc,
    r.source_name      AS latest_news_source
FROM counts c
LEFT JOIN ranked r
       ON c.ticker = r.ticker AND r.rn = 1;

-- 4. STAGING: Latest SEC Filing Activity per Ticker
CREATE OR REPLACE TABLE STAGING.CH03_FILINGS_SUMMARY AS
WITH ranked AS (
    SELECT
        ticker,
        form_type,
        filing_date,
        primary_doc_desc,
        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY filing_date DESC, accession_number DESC) AS rn
    FROM RAW.CH03_SEC_FILINGS
),
counts AS (
    SELECT ticker, COUNT(*) AS recent_filings_count
    FROM RAW.CH03_SEC_FILINGS
    GROUP BY ticker
)
SELECT
    c.ticker,
    c.recent_filings_count,
    r.form_type   AS latest_sec_form,
    r.filing_date AS latest_sec_filing_date
FROM counts c
LEFT JOIN ranked r
       ON c.ticker = r.ticker AND r.rn = 1;

-- 5. MART: Live 15-Company Portfolio View (SEC 10-K/10-Q + Finnhub Live Quotes & 24/7 News)
CREATE OR REPLACE TABLE MART.CH03_PORTFOLIO_LIVE AS
SELECT
    s.cik,
    s.ticker,
    COALESCE(p.company_name, s.entity_name)   AS company_name,
    p.finnhub_industry                        AS industry,
    p.market_cap_musd,
    q.price_usd                               AS live_price_usd,
    q.tick_delta_usd,
    q.day_change_pct,
    q.quote_captured_utc,
    s.latest_fy,
    s.fy_revenue_usd,
    s.fy_operating_income_usd,
    s.fy_op_margin_pct,
    s.fy_net_income_usd,
    s.latest_qtr_period,
    s.latest_qtr_end_date,
    s.latest_qtr_revenue_usd,
    f.latest_sec_form,
    f.latest_sec_filing_date,
    f.recent_filings_count,
    COALESCE(n.news_last_24h, 0)              AS news_last_24h,
    n.latest_headline,
    n.latest_news_utc,
    CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ AS _refreshed_at_utc
FROM STAGING.CH03_SEC_LATEST s
LEFT JOIN RAW.CH03_FINNHUB_PROFILES p       ON s.ticker = p.ticker
LEFT JOIN STAGING.CH03_FINNHUB_LATEST_QUOTE q ON s.ticker = q.ticker
LEFT JOIN STAGING.CH03_NEWS_SUMMARY n       ON s.ticker = n.ticker
LEFT JOIN STAGING.CH03_FILINGS_SUMMARY f    ON s.ticker = f.ticker
ORDER BY s.fy_revenue_usd DESC;

-- 6. MART: 24/7 Live Crypto Treasury Sleeve (Coinbase BTC & ETH Mark-to-Market)
CREATE OR REPLACE TABLE MART.CH03_CRYPTO_TREASURY_LIVE AS
WITH positions AS (
    SELECT 'BTC-USD' AS product_id, 250.0   AS units_held, 62000.00 AS avg_cost_usd
    UNION ALL
    SELECT 'ETH-USD' AS product_id, 4000.0  AS units_held, 2400.00  AS avg_cost_usd
),
ordered AS (
    SELECT
        *,
        LAG(spot_price_usd) OVER (PARTITION BY product_id ORDER BY captured_at_utc) AS prev_tick_usd,
        ROW_NUMBER() OVER (PARTITION BY product_id ORDER BY captured_at_utc DESC)   AS rn,
        COUNT(*) OVER (PARTITION BY product_id)                                     AS total_ticks_captured
    FROM RAW.CH03_COINBASE_TICKS
)
SELECT
    o.product_id,
    p.units_held,
    p.avg_cost_usd,
    ROUND(p.units_held * p.avg_cost_usd, 2)                              AS cost_basis_usd,
    o.spot_price_usd                                                     AS live_spot_usd,
    o.prev_tick_usd,
    ROUND(o.spot_price_usd - COALESCE(o.prev_tick_usd, o.spot_price_usd), 2) AS tick_change_usd,
    o.spread_bps,
    o.open_24h_usd,
    o.high_24h_usd,
    o.low_24h_usd,
    o.volume_24h,
    ROUND(DIV0(o.spot_price_usd - o.open_24h_usd, o.open_24h_usd)*100, 2) AS change_24h_pct,
    ROUND(p.units_held * o.spot_price_usd, 2)                            AS live_nav_usd,
    ROUND((p.units_held * o.spot_price_usd) - (p.units_held * p.avg_cost_usd), 2) AS unrealized_pnl_usd,
    ROUND(DIV0(p.units_held * o.spot_price_usd, p.units_held * p.avg_cost_usd), 2) AS moic,
    o.total_ticks_captured,
    o.captured_at_utc                                                    AS last_tick_utc,
    CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ          AS _refreshed_at_utc
FROM ordered o
JOIN positions p ON o.product_id = p.product_id
WHERE o.rn = 1;

-- 7. MART: Time-Series Crypto Ticks (for 24h Live Line Charts in Power BI)
CREATE OR REPLACE VIEW MART.CH03_CRYPTO_HISTORY_24H AS
SELECT
    product_id,
    captured_at_utc,
    spot_price_usd,
    spread_bps,
    volume_24h,
    run_id
FROM RAW.CH03_COINBASE_TICKS
WHERE captured_at_utc >= DATEADD('hour', -24, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ);

-- 8. MART: 24-Hour Ingestion Change Monitor (shows live delta per run!)
CREATE OR REPLACE VIEW MART.CH03_CHANGE_MONITOR AS
SELECT
    run_id,
    started_at_utc,
    finished_at_utc,
    duration_sec,
    status,
    sec_fin_merged,
    sec_filings_merged,
    finnhub_quotes_added,
    finnhub_news_merged,
    coinbase_ticks_added,
    retry_429_count,
    error_message
FROM RAW.CH03_RUN_LOG
ORDER BY started_at_utc DESC;

-- 9. MART: 1-Row Pipeline Health & Watermark Status Banner
CREATE OR REPLACE VIEW MART.CH03_PIPELINE_HEALTH AS
WITH latest AS (
    SELECT * FROM RAW.CH03_RUN_LOG ORDER BY started_at_utc DESC LIMIT 1
)
SELECT
    latest.run_id                                             AS latest_run_id,
    latest.status                                             AS latest_status,
    latest.finished_at_utc                                    AS last_refreshed_utc,
    DATEDIFF('minute', latest.finished_at_utc, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ) AS data_age_minutes,
    (SELECT COUNT(*) FROM RAW.CH03_RUN_LOG WHERE started_at_utc >= DATEADD('hour', -24, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ)) AS runs_last_24h,
    (SELECT COUNT(*) FROM RAW.CH03_COINBASE_TICKS)            AS total_crypto_ticks,
    (SELECT COUNT(*) FROM RAW.CH03_SEC_FINANCIALS)            AS total_sec_financial_rows,
    (SELECT COUNT(*) FROM RAW.CH03_FINNHUB_NEWS)              AS total_news_rows,
    CASE WHEN latest.status = 'SUCCESS' THEN 'HEALTHY' ELSE 'ACTION_REQUIRED' END AS overall_health
FROM latest;
