"""The home card, shared by the admin app (app.py) and the buyer page (homes_page.py)."""
import streamlit as st


def show_home(number: int, home: dict):
    with st.container(border=True):
        st.markdown(f"**Option {number}: {home['address']}**")
        st.caption(home["neighborhood"])
        st.markdown(f"\\${home['price']:,}")
        st.markdown(f"{home['bedrooms']} bed, {home['bathrooms']} bath, {home['sqft']:,} sqft")
        st.markdown("\n".join(f"- {h}" for h in home["highlights"]))
        if "://example.com/" not in home["url"]:  # The sample homes have no real listing page
            st.link_button("Open listing", home["url"])


def show_homes_side_by_side(homes: list):
    for number, (col, home) in enumerate(zip(st.columns(len(homes)), homes), start=1):
        with col:
            show_home(number, home)
