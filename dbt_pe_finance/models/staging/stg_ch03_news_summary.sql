WITH ranked AS (
    SELECT
        ticker,
        headline,
        published_at_utc,
        source_name,
        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY published_at_utc DESC) AS rn
    FROM {{ source('raw', 'ch03_finnhub_news') }}
),
counts AS (
    SELECT
        ticker,
        COUNT(*) AS total_news_items,
        SUM(CASE WHEN published_at_utc >= DATEADD('hour', -24, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ) THEN 1 ELSE 0 END) AS news_last_24h
    FROM {{ source('raw', 'ch03_finnhub_news') }}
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
       ON c.ticker = r.ticker AND r.rn = 1
