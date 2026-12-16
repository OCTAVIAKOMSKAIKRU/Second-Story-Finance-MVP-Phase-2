"""Interactive components ported from the demo (Streamlit components v2: inline HTML/CSS/JS, no build step).
The JS only draws and animates; every figure comes from logic/validation so the app has one source of truth.
Files live in ui/web/. Components are trusted code: only data built here is passed in, and the JS escapes all text."""
import os
import pandas as pd
import streamlit as st
from logic.categorize import ALL_CATEGORIES, SET_ASIDE, categorize_transaction
from logic.validation import summarise, spend_by_category, ACTIONS

_WEB = os.path.join(os.path.dirname(__file__), "web")
COLORS = {"Rent & Accommodation": "#333B30", "Tax & Government": "#7d4f50", "Groceries & Essentials": "#576553",
          "Transport & Travel": "#CC5833", "Health & Insurance": "#A5AE6F", "Entertainment": "#d1be9c",
          "Bank Fees": "#8a8f84", "General Spending": "#b7a88a"}

def _read(name):
    with open(os.path.join(_WEB, name), encoding="utf-8") as f:
        return f.read()

def _register(name, js, css):
    return st.components.v2.component(name, js=_read("motion.js") + "\n" + _read(js), css=_read("tokens.css") + "\n" + _read(css))

_LEDGER = _register("ss_ledger", "ledger.js", "ledger.css")
_REFLECT = _register("ss_reflect", "reflect.js", "reflect.css")

def _num(v):
    return None if v is None or pd.isna(v) else round(float(v), 2)

def _date(v):
    return pd.Timestamp(v).strftime("%d %b %Y")

def review_ledger(d, report, key, on_review, animate=True, epoch=0, rules=None):
    """The demo's Check step for a statement that is not saved yet. Returns the component result (trigger: save)."""
    rows = []
    for i, r in d.iterrows():
        exp = _num(r["expected_amount"])
        cat_read = categorize_transaction(r["description"], float(r["amount"]), rules)
        rows.append(dict(id=int(i), date_label=_date(r["date"]), month=pd.Timestamp(r["date"]).strftime("%Y-%m"), desc=str(r["description"]),
                         read=_num(r["amount"]), expected=exp, check=r["check"], issue=r["issue"], flagged=bool(r["flagged"]), action=r["action"],
                         cat_read=cat_read, cat_bal=categorize_transaction(r["description"], exp, rules) if exp is not None else cat_read, matched=False))
    # epoch: bumped by the app after a failed save, so the component redraws and its button is usable again
    data = dict(mode="review", key=f"review-{key}", epoch=epoch, animate=animate, cats=ALL_CATEGORIES, setAside=sorted(SET_ASIDE), actions=ACTIONS,
                report=dict(rows_read=report["rows_read"], duplicates_ignored=report["duplicates_ignored"], info_skipped=report.get("info_skipped", 0)), months=[], rows=rows,
                initial_review=dict(actions={}, cats={}))
    return _LEDGER(key=f"ledger_review_{key}", data=data, on_review_change=on_review, on_save_change=lambda: None)

def saved_ledger(df, key="ledger_saved", epoch=0):
    """The stored ledger for Reconcile. Returns the component result (trigger: recat {id, cat})."""
    months = sorted(df["date"].dt.strftime("%Y-%m").unique(), reverse=True)
    rows = [dict(id=int(r["id"]), date_label=_date(r["date"]), month=r["date"].strftime("%Y-%m"), desc=str(r["description"]), read=_num(r["amount"]),
                 expected=None, check="ok", issue="", flagged=False, action="", cat=r["category"], matched=bool(r.get("receipt_matched", 0)))
            for _, r in df.sort_values(["date", "id"], ascending=[False, False]).iterrows()]
    data = dict(mode="saved", key=key, epoch=epoch, animate=False, cats=ALL_CATEGORIES, setAside=sorted(SET_ASIDE), actions=ACTIONS, report={},
                months=[dict(k=m, label=pd.Timestamp(m + "-01").strftime("%b %Y")) for m in months], rows=rows, initial_review=dict(actions={}, cats={}))
    return _LEDGER(key=key, data=data, on_recat_change=lambda: None)

def _period(d):
    s = summarise(d)
    by_cat, returned = spend_by_category(d)
    cat, amt = d["category"], d["amount"].astype(float)
    return dict(income=s["income"], spend=s["spend"], net=s["net"], rate=s["rate"], other_credits=s["other_credits"], emergency=s["emergency"],
                set_aside=s["set_aside"], by_cat=by_cat, returned=returned,
                rent=round(float(-amt[(cat == "Rent & Accommodation") & (amt < 0)].sum()), 2),
                card=round(float(-amt[(cat == "Credit Card Payment") & (amt < 0)].sum()), 2),
                receipts=int((d.get("receipt_matched", pd.Series(0, index=d.index)).fillna(0).astype(int) == 1).sum()))

def reflect(df, animate=True, key="reflect"):
    """The demo's Reflect step for the stored ledger."""
    keys = sorted(df["date"].dt.strftime("%Y-%m").unique())
    month_of = df["date"].dt.strftime("%Y-%m")
    summaries = {"all": _period(df)}
    summaries.update({k: _period(df[month_of == k]) for k in keys})
    periods = [dict(k="all", label="All months")] + [dict(k=k, label=pd.Timestamp(k + "-01").strftime("%b %Y")) for k in keys]
    _REFLECT(key=key, data=dict(key=key, animate=animate, colors=COLORS, periods=periods, summaries=summaries))
