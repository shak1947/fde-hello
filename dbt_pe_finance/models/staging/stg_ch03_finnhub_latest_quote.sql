WITH ordered AS (
    SELECT
        *,
        LAG(price_usd) OVER (PARTITION BY ticker ORDER BY captured_at_utc) AS prev_tick_price_usd,
        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY captured_at_utc DESC) AS rn
    FROM {{ source('raw', 'ch03_finnhub_quotes') }}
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
WHERE rn = 1
