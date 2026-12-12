import pandas as pd
import plotly.express as px
import streamlit as st
from logic.categorize import SET_ASIDE
from logic.validation import summarise

PAL = ["#576553", "#CC5833", "#A5AE6F", "#d1be9c", "#333B30", "#7d4f50", "#8a8f84", "#b7a88a"]

def render_metrics(df):
    """KPIs for the rows passed in. Transfers, card payments and emergency-fund moves are set aside, never counted as spending."""
    s = summarise(df)
    st.markdown("### Monthly money reflection")
    c1, c2, c3 = st.columns(3)
    c1.metric("Income", f"R {s['income']:,.2f}")
    c2.metric("Real spending", f"R {s['spend']:,.2f}", help="Excludes transfers between your own accounts, credit card payments and emergency fund moves, so nothing is counted twice.")
    c3.metric("Net saved", f"R {s['net']:,.2f}", delta=f"{s['rate']:.1f}% of income")
    if s["other_credits"]:
        st.caption(f"Other money in, not counted as income: R {s['other_credits']:,.2f}. "
                   "If any of it is income, change its category to Monthly Income below.")
    if s["set_aside"]:
        st.caption("Set aside, not counted as spending: " + ", ".join(f"{k} R {v:,.2f}" for k, v in s["set_aside"].items()))
    return df

def render_charts(df):
    d = df.copy(); d["amount"] = d["amount"].astype(float)
    c1, c2 = st.columns(2)
    with c1:
        st.write("#### Where it went")
        sp = d[(d["amount"] < 0) & ~d["category"].isin(SET_ASIDE)].copy(); sp["amount"] = sp["amount"].abs()
        if sp.empty: st.info("No spending in this period.")
        else:
            g = sp.groupby("category")["amount"].sum().reset_index()
            st.plotly_chart(px.pie(g, values="amount", names="category", hole=.45, color_discrete_sequence=PAL), use_container_width=True)
    with c2:
        st.write("#### Daily cash flow")
        d["Type"] = d["amount"].apply(lambda x: "Income" if x > 0 else "Spending")
        flow = d[~d["category"].isin(SET_ASIDE)].groupby([d["date"].dt.date, "Type"])["amount"].sum().abs().reset_index()
        st.plotly_chart(px.bar(flow, x="date", y="amount", color="Type", barmode="group", color_discrete_map={"Income": "#576553", "Spending": "#CC5833"}), use_container_width=True)

def render_monthly_view(df):
    d = df.copy(); d["Month"] = pd.to_datetime(d["date"]).dt.strftime("%B %Y")
    sel = st.selectbox("Focus on:", d["Month"].unique())
    m = d[d["Month"] == sel]
    chart = m[(m["amount"] < 0) & ~m["category"].isin(SET_ASIDE)].groupby("category")["amount"].sum().abs().reset_index()
    st.plotly_chart(px.bar(chart, x="category", y="amount", color="category", color_discrete_sequence=PAL, text_auto=".2s"), use_container_width=True)
    return m
