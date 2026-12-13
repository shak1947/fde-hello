{# Singular dbt test: fails if any portfolio company has missing or non-positive annual revenue #}
SELECT
    ticker,
    company_name,
    fy_revenue_usd
FROM {{ ref('ch03_portfolio_live') }}
WHERE fy_revenue_usd IS NULL
   OR fy_revenue_usd <= 0
