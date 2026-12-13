-- =====================================================================
-- Challenge 01: Trial balance tie-out
-- Run in a Snowflake worksheet (or SnowSQL) under a role that can
-- create databases and warehouses (SYSADMIN is typical).
-- =====================================================================

-- 0. OPTIONAL, needs ACCOUNTADMIN: cap monthly spend on the warehouse.
-- CREATE RESOURCE MONITOR IF NOT EXISTS FDE_LAB_MONITOR
--   WITH CREDIT_QUOTA = 20 FREQUENCY = MONTHLY START_TIMESTAMP = IMMEDIATELY
--   TRIGGERS ON 80 PERCENT DO NOTIFY ON 100 PERCENT DO SUSPEND;

-- 1. Warehouse: XS, suspends after 60s idle, starts suspended.
CREATE WAREHOUSE IF NOT EXISTS FDE_WH
  WAREHOUSE_SIZE = XSMALL
  AUTO_SUSPEND = 60
  AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE;
-- ALTER WAREHOUSE FDE_WH SET RESOURCE_MONITOR = FDE_LAB_MONITOR;  -- if you created it

-- 2. Database and layers (RAW -> STAGING -> MART mirrors a client build).
--    ANSWER_KEY holds the injected errors. Do not query it until finished.
CREATE DATABASE IF NOT EXISTS FDE_LAB;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.RAW;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.STAGING;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.MART;
CREATE SCHEMA IF NOT EXISTS FDE_LAB.ANSWER_KEY;

USE WAREHOUSE FDE_WH;
USE DATABASE FDE_LAB;

-- 3. RAW tables: mirror an ERP export, all text-typed where the source is messy.
--    Lab-only: OR REPLACE wipes existing data so the challenge can be rerun.
CREATE OR REPLACE TABLE RAW.COA (
  account_number   VARCHAR(10),
  account_name     VARCHAR(100),
  account_type     VARCHAR(20),
  normal_balance   VARCHAR(6)
);

CREATE OR REPLACE TABLE RAW.JOURNAL_ENTRY (
  je_id          VARCHAR(20),
  entry_date     DATE,
  period_code    VARCHAR(7),      -- 'YYYY-MM', the period the ledger says it belongs to
  description    VARCHAR(200),
  source         VARCHAR(10),     -- AUTO / MANUAL
  preparer       VARCHAR(50)
);

CREATE OR REPLACE TABLE RAW.JOURNAL_LINE (
  je_id           VARCHAR(20),
  line_no         NUMBER(4),
  account_number  VARCHAR(10),
  debit           NUMBER(18,2),
  credit          NUMBER(18,2),
  memo            VARCHAR(100)
);

CREATE OR REPLACE TABLE RAW.TRIAL_BALANCE (
  period_code     VARCHAR(7),
  account_number  VARCHAR(10),
  net_activity    NUMBER(18,2)    -- debit minus credit, as reported by the ERP
);

-- 4. File format and stages.
CREATE OR REPLACE FILE FORMAT RAW.CSV_FF
  TYPE = CSV
  SKIP_HEADER = 1
  FIELD_OPTIONALLY_ENCLOSED_BY = '"'
  EMPTY_FIELD_AS_NULL = TRUE;

CREATE OR REPLACE STAGE RAW.CH01_STAGE FILE_FORMAT = RAW.CSV_FF;

-- 5. Load the student inputs (run PUT from SnowSQL first; see README steps in chat).
--    PUT file://C:/Users/shake/finance_fde_lab/challenge01/out/*.csv @RAW.CH01_STAGE AUTO_COMPRESS=TRUE;
COPY INTO RAW.COA            FROM @RAW.CH01_STAGE PATTERN = '.*coa.*'             ON_ERROR = 'ABORT_STATEMENT';
COPY INTO RAW.JOURNAL_ENTRY  FROM @RAW.CH01_STAGE PATTERN = '.*journal_entry.*'  ON_ERROR = 'ABORT_STATEMENT';
COPY INTO RAW.JOURNAL_LINE   FROM @RAW.CH01_STAGE PATTERN = '.*journal_line.*'   ON_ERROR = 'ABORT_STATEMENT';
COPY INTO RAW.TRIAL_BALANCE  FROM @RAW.CH01_STAGE PATTERN = '.*trial_balance.*'  ON_ERROR = 'ABORT_STATEMENT';

-- 6. Sanity check on what loaded (row counts only, no answers).
SELECT 'COA' AS tbl, COUNT(*) AS n FROM RAW.COA
UNION ALL SELECT 'JOURNAL_ENTRY', COUNT(*) FROM RAW.JOURNAL_ENTRY
UNION ALL SELECT 'JOURNAL_LINE',  COUNT(*) FROM RAW.JOURNAL_LINE
UNION ALL SELECT 'TRIAL_BALANCE', COUNT(*) FROM RAW.TRIAL_BALANCE;

-- =====================================================================
-- ANSWER KEY (load only after you finish; keep it out of your dbt project)
-- =====================================================================
CREATE OR REPLACE STAGE ANSWER_KEY.CH01_STAGE FILE_FORMAT = RAW.CSV_FF;

CREATE OR REPLACE TABLE ANSWER_KEY.INJECTED_ERRORS (
  error_id        VARCHAR(10),
  error_type      VARCHAR(30),
  je_id           VARCHAR(20),
  period_code     VARCHAR(7),
  account_number  VARCHAR(10),
  amount          NUMBER(18,2),
  description     VARCHAR(300)
);

CREATE OR REPLACE TABLE ANSWER_KEY.DECOYS (
  decoy_id        VARCHAR(10),
  je_id           VARCHAR(20),
  period_code     VARCHAR(7),
  account_number  VARCHAR(10),
  amount          NUMBER(18,2),
  description     VARCHAR(300)
);

-- PUT file://C:/Users/shake/finance_fde_lab/challenge01/answer_key/*.csv @ANSWER_KEY.CH01_STAGE AUTO_COMPRESS=TRUE;
-- COPY INTO ANSWER_KEY.INJECTED_ERRORS FROM @ANSWER_KEY.CH01_STAGE PATTERN = '.*injected_errors.*' ON_ERROR = 'ABORT_STATEMENT';
-- COPY INTO ANSWER_KEY.DECOYS          FROM @ANSWER_KEY.CH01_STAGE PATTERN = '.*decoys.*'          ON_ERROR = 'ABORT_STATEMENT';
