{{ config(materialized='view') }}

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
FROM {{ source('raw', 'ch03_run_log') }}
ORDER BY started_at_utc DESC
