{{ config(materialized='view') }}

WITH latest AS (
    SELECT * FROM {{ source('raw', 'ch03_run_log') }}
    ORDER BY started_at_utc DESC
    LIMIT 1
)
SELECT
    latest.run_id                                             AS latest_run_id,
    latest.status                                             AS latest_status,
    latest.finished_at_utc                                    AS last_refreshed_utc,
    DATEDIFF('minute', latest.finished_at_utc, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ) AS data_age_minutes,
    (SELECT COUNT(*) FROM {{ source('raw', 'ch03_run_log') }} WHERE started_at_utc >= DATEADD('hour', -24, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ)) AS runs_last_24h,
    (SELECT COUNT(*) FROM {{ source('raw', 'ch03_coinbase_ticks') }}) AS total_crypto_ticks,
    (SELECT COUNT(*) FROM {{ source('raw', 'ch03_sec_financials') }}) AS total_sec_financial_rows,
    (SELECT COUNT(*) FROM {{ source('raw', 'ch03_finnhub_news') }})   AS total_news_rows,
    CASE WHEN latest.status = 'SUCCESS' THEN 'HEALTHY' ELSE 'ACTION_REQUIRED' END AS overall_health
FROM latest
