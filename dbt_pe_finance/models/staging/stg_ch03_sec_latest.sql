WITH annual AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY period_end_date DESC, filed_date DESC) AS rn
    FROM {{ source('raw', 'ch03_sec_financials') }}
    WHERE fiscal_period = 'FY'
),
quarterly AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY period_end_date DESC, filed_date DESC) AS rn
    FROM {{ source('raw', 'ch03_sec_financials') }}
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
WHERE a.rn = 1
