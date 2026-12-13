"""
Challenge 02: PE Portfolio Performance Dashboard (Streamlit in Snowflake)
-------------------------------------------------------------------------
Paste this into Snowsight -> Projects -> Streamlit -> + Streamlit App
(Database: FDE_LAB, Schema: MART, Warehouse: FDE_WH).
"""

import streamlit as st
from snowflake.snowpark.context import get_active_session

st.set_page_config(page_title="PE Portfolio Performance", layout="wide")
session = get_active_session()

st.title("Private Equity Portfolio Performance")

# 1. Pipeline Freshness & Controls Banner (from MART.PIPELINE_HEALTH)
health = session.sql("SELECT * FROM FDE_LAB.MART.PIPELINE_HEALTH").to_pandas()
if not health.empty:
    h = health.iloc[0]
    status = h["OVERALL_HEALTH"]
    msg = (
        f"Status: **{status}** | Last Refreshed (UTC): **{h['LAST_REFRESHED_UTC']}** "
        f"| Age: **{h['DATA_AGE_MINUTES']} min** | Failed Controls: **{h['FAILED_CHECKS']}/{h['TOTAL_CHECKS']}** "
        f"| Run ID: `{h['LATEST_RUN_ID']}`"
    )
    if status == "HEALTHY":
        st.success(msg)
    else:
        st.error(msg)

# 2. Load MART tables
funds_df = session.sql("SELECT * FROM FDE_LAB.MART.FUND_SUMMARY ORDER BY VINTAGE_YEAR").to_pandas()
portco_df = session.sql("SELECT * FROM FDE_LAB.MART.PORTCO_PERFORMANCE ORDER BY MOIC_TVPI DESC").to_pandas()

# 3. Fund Filter
fund_options = ["All Funds"] + funds_df["FUND_ID"].tolist()
selected_fund = st.selectbox("Filter by Fund", fund_options)

filtered = portco_df if selected_fund == "All Funds" else portco_df[portco_df["FUND_ID"] == selected_fund]

# 4. Executive KPI Cards
paid_in = filtered["PAID_IN_CAPITAL_USD"].sum()
dist = filtered["DISTRIBUTIONS_USD"].sum()
nav = filtered["CURRENT_NAV_USD"].sum()
moic = (dist + nav) / paid_in if paid_in else 0
dpi = dist / paid_in if paid_in else 0
employees = int(filtered["EMPLOYEE_COUNT"].sum())

c1, c2, c3, c4, c5, c6 = st.columns(6)
c1.metric("Capital Invested", f"${paid_in/1e6:,.0f}M")
c2.metric("Cash Returned", f"${dist/1e6:,.0f}M")
c3.metric("Current NAV", f"${nav/1e6:,.0f}M")
c4.metric("MOIC / TVPI", f"{moic:.2f}x")
c5.metric("DPI", f"{dpi:.2f}x")
c6.metric("Total Employees", f"{employees:,}")

st.divider()

# 5. Charts side-by-side
col_left, col_right = st.columns(2)
with col_left:
    st.subheader("Fund Return Multiple (MOIC by PortCo)")
    st.bar_chart(filtered.set_index("TICKER")[["MOIC_TVPI", "DPI"]])

with col_right:
    st.subheader("PortCo Operating Margin % (Live SEC EDGAR)")
    st.bar_chart(filtered.set_index("TICKER")[["OPERATING_MARGIN_PCT", "NET_MARGIN_PCT"]])

# 6. Detailed Executive Table
st.subheader("Portfolio Company Detail (Investran + Live SEC EDGAR + NetSuite Ops)")
display_cols = [
    "DEAL_ID", "FUND_ID", "TICKER", "PORTCO_NAME", "SECTOR",
    "ACQUISITION_DATE", "HOLD_PERIOD_YEARS", "EMPLOYEE_COUNT",
    "REVENUE_USD", "OPERATING_MARGIN_PCT", "PAID_IN_CAPITAL_USD",
    "DISTRIBUTIONS_USD", "CURRENT_NAV_USD", "DPI", "MOIC_TVPI",
    "REVENUE_PER_EMPLOYEE_USD", "_REFRESHED_AT_UTC"
]
st.dataframe(filtered[display_cols], use_container_width=True)
