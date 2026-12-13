{{
    config(
        materialized='incremental',
        incremental_strategy='merge',
        unique_key='tick_id'
    )
}}

{# True dbt incremental MERGE with 15-minute lookback buffer (prevents watermark boundary gaps) #}
SELECT
    tick_id,
    product_id,
    spot_price_usd,
    buy_price_usd,
    sell_price_usd,
    spread_bps,
    volume_24h,
    captured_at_utc,
    run_id
FROM {{ source('raw', 'ch03_coinbase_ticks') }}

{% if is_incremental() %}
WHERE captured_at_utc >= DATEADD('minute', -15, (SELECT COALESCE(MAX(captured_at_utc), '1900-01-01'::TIMESTAMP_NTZ) FROM {{ this }}))
{% endif %}
