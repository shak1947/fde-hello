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
FROM {{ ref('stg_ch03_sec_latest') }} s
LEFT JOIN {{ source('raw', 'ch03_finnhub_profiles') }} p   ON s.ticker = p.ticker
LEFT JOIN {{ ref('stg_ch03_finnhub_latest_quote') }} q     ON s.ticker = q.ticker
LEFT JOIN {{ ref('stg_ch03_news_summary') }} n             ON s.ticker = n.ticker
LEFT JOIN {{ ref('stg_ch03_filings_summary') }} f          ON s.ticker = f.ticker
ORDER BY s.fy_revenue_usd DESC
