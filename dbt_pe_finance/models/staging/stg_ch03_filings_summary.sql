WITH ranked AS (
    SELECT
        ticker,
        form_type,
        filing_date,
        primary_doc_desc,
        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY filing_date DESC, accession_number DESC) AS rn
    FROM {{ source('raw', 'ch03_sec_filings') }}
),
counts AS (
    SELECT ticker, COUNT(*) AS recent_filings_count
    FROM {{ source('raw', 'ch03_sec_filings') }}
    GROUP BY ticker
)
SELECT
    c.ticker,
    c.recent_filings_count,
    r.form_type   AS latest_sec_form,
    r.filing_date AS latest_sec_filing_date
FROM counts c
LEFT JOIN ranked r
       ON c.ticker = r.ticker AND r.rn = 1
