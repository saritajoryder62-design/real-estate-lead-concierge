"""Buyer page: shows the matched homes from an email link, all on one page.

Runs as its own app, so buyers never reach the admin screen in app.py:
    python -m streamlit run homes_page.py --server.port 8502
Example link: http://localhost:8502/?ids=PROP-101,PROP-105,PROP-103
"""
import os

import streamlit as st
from dotenv import load_dotenv

import sheets_store
from home_card import show_homes_side_by_side
from run_pipeline import BASE_DIR, CONTACT_PHONE, homes_from_ids, load_json

st.set_page_config(page_title="Your matched homes", page_icon="🏡", layout="wide")
st.title("🏡 Your matched homes")

load_dotenv(BASE_DIR / ".env")


@st.cache_data(ttl=60)
def get_listings():
    if sheets_store.is_configured():
        return sheets_store.SheetsStore.from_env().read_properties()
    return load_json(BASE_DIR / "listings.json")


try:
    listings = get_listings()
except Exception as error:
    print(f"Could not load the listings: {sheets_store.describe_error(error)}")
    st.error(f"This page is not working right now. Please call us on {CONTACT_PHONE}.")
    st.stop()
ids = st.query_params.get("ids", "")
if not ids and os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes"):
    # A demo visitor opened the page without an email link, so show an example
    ids = "PROP-101,PROP-105,PROP-103"
    st.info("**Example page.** Buyers open this page from a link in their email, and see the homes matched to them.")
homes = homes_from_ids(ids, listings)

if homes:
    show_homes_side_by_side(homes)
else:
    st.info("We could not find any available homes for this link. They may have been sold.")

st.divider()
st.markdown(f"Questions, or want to book a viewing? Call the Bailey Admin Team on **{CONTACT_PHONE}**.")
