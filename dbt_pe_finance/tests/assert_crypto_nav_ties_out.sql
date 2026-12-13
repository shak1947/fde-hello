{# Singular dbt test: fails if Live NAV != units * spot (to the penny) or MOIC <= 0 #}
SELECT
    product_id,
    live_nav_usd,
    ROUND(units_held * live_spot_usd, 2) AS expected_nav_usd,
    moic
FROM {{ ref('ch03_crypto_treasury_live') }}
WHERE ABS(live_nav_usd - ROUND(units_held * live_spot_usd, 2)) >= 0.01
   OR moic <= 0
