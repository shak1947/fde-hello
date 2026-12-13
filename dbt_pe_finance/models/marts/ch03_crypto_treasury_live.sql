WITH positions AS (
    SELECT 'BTC-USD' AS product_id, 250.0  AS units_held, 62000.00 AS avg_cost_usd
    UNION ALL
    SELECT 'ETH-USD' AS product_id, 4000.0 AS units_held, 2400.00  AS avg_cost_usd
),
ordered AS (
    SELECT
        *,
        LAG(spot_price_usd) OVER (PARTITION BY product_id ORDER BY captured_at_utc) AS prev_tick_usd,
        ROW_NUMBER() OVER (PARTITION BY product_id ORDER BY captured_at_utc DESC)   AS rn,
        COUNT(*) OVER (PARTITION BY product_id)                                     AS total_ticks_captured
    FROM {{ source('raw', 'ch03_coinbase_ticks') }}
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
WHERE o.rn = 1
