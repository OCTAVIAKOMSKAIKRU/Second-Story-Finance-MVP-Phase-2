import os
import streamlit as st
from sqlalchemy import create_engine
from sqlalchemy.engine import URL

def db_url():
    """The database address from the DB_* settings. Shared by the app and by Alembic (migrations/env.py)."""
    return URL.create("mysql+mysqlconnector", username=os.getenv("DB_USER"), password=os.getenv("DB_PASS"),
                      host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "3306")), database=os.getenv("DB_NAME"))

@st.cache_resource
def get_engine():
    return create_engine(db_url(), pool_size=3, max_overflow=2, pool_timeout=30, pool_recycle=1800, pool_pre_ping=True)
