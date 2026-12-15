import json
import time
import streamlit as st
from google import genai
from google.genai import types

from home_card import show_home, show_homes_side_by_side
from run_pipeline import add_homes_link, add_sign_off, homes_link

st.set_page_config(page_title="Real Estate Lead Concierge", page_icon="🏡", layout="wide")
st.title("🏡 Real Estate Lead Concierge")
st.caption("4-Agent Pipeline: Intake & Triage → Listing Matcher → Scheduler & Drafting → QA Guardrail")
st.markdown("""
<style>
div[role="radiogroup"] { gap: 12px; }
div[role="radiogroup"] label { align-items: flex-start; }
</style>
""", unsafe_allow_html=True)

client = genai.Client()
MODEL = "gemini-3.1-flash-lite"

# --- Session State for Live Analytics & Results ---
if "stats" not in st.session_state:
    st.session_state.stats = {"processed": 24, "avg_sec": 4.2, "qa_rate": 96, "booked": 9}
if "result" not in st.session_state:
    st.session_state.result = None
if "sent_ids" not in st.session_state:
    st.session_state.sent_ids = set()

SAMPLE_INBOX = [
    {
        "label": "🔴 HIGH | Sarah Jenkins ($600k, Oakridge)",
        "lead": {
            "lead_id": "LEAD-001", "name": "Sarah Jenkins", "email": "sarah.jenkins@example.com",
            "message": "Relocating next month, pre-approved up to $600,000. Need 3+ bedrooms in Oakridge. Would love a viewing Tuesday or Thursday afternoon!"
        }
    },
    {
        "label": "🟡 MEDIUM | Mark Chen ($480k, Downtown)",
        "lead": {
            "lead_id": "LEAD-002", "name": "Mark Chen", "email": "mark.chen@example.com",
            "message": "Looking for a 2-bedroom condo Downtown under $480,000 in the next few months."
        }
    },
    {
        "label": "🟢 LOW | Alex Rivera (Just browsing)",
        "lead": {
            "lead_id": "LEAD-003", "name": "Alex Rivera", "email": "alex.rivera@example.com",
            "message": "Just browsing the market to see what prices look like this year."
        }
    },
]

def call_agent(system_prompt: str, payload: dict) -> dict:
    res = client.models.generate_content(
        model=MODEL,
        contents=json.dumps(payload),
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
        ),
    )
    return json.loads(res.text)

@st.dialog("Full email", width="large")
def show_full_email(to: str, subject: str, body: str):
    st.text(f"To: {to}\nSubject: {subject}")
    st.divider()
    st.text(body)  # Plain text, so "$" and "*" show exactly as the buyer will see them

def show_client_email(lead: dict):
    with st.container(border=True):
        st.text(f"From: {lead['name']} <{lead['email']}>")
        st.text(lead["message"])  # Plain text: shows exactly what the client wrote

def show_ai_understanding(triage: dict):
    """What the AI took from the client's email, so admin can compare the two."""
    budget = triage.get("max_budget")
    with st.container(border=True):
        st.text("\n".join([
            f"Budget: {f'${budget:,}' if budget is not None else 'Not stated'}",
            f"Bedrooms: {triage.get('min_bedrooms') or 'Not stated'}",
            f"Area: {triage.get('preferred_neighborhood') or 'Not stated'}",
            f"Wants a viewing: {'Yes' if triage.get('wants_viewing') else 'No'}",
            f"Preferred days: {triage.get('preferred_days') or 'Not stated'}",
        ]))

# --- 1. TOP ANALYTICS ROW ---
k1, k2, k3, k4 = st.columns(4)
k1.metric("Leads Processed", st.session_state.stats["processed"], "+1 today")
k2.metric("Avg Response", f"{st.session_state.stats['avg_sec']}s", "-1.1s")
k3.metric("QA Pass Rate", f"{st.session_state.stats['qa_rate']}%", "+2%")
k4.metric("Viewings Booked", st.session_state.stats["booked"], "+1 today")
st.divider()

# --- 2. 4-AGENT PIPELINE ROW ---
a1, a2, a3, a4 = st.columns(4)
a1.info("1️⃣ **Intake & Triage**\n\nScores priority & budget")
a2.info("2️⃣ **Listing Matcher**\n\nFilters & ranks top 3")
a3.info("3️⃣ **Scheduler & Draft**\n\nProposes viewing slots")
a4.info("4️⃣ **QA Guardrail**\n\nVerifies facts & approves")
st.divider()

# --- SIDEBAR: Prioritized Inbox + Custom Inquiry ---
with st.sidebar:
    st.header("📥 Prioritized Inbox")
    labels = [
        f"✅ {i['label']}" if i["lead"]["lead_id"] in st.session_state.sent_ids else i["label"]
        for i in SAMPLE_INBOX
    ]
    choice = st.radio("Select a lead:", labels)
    selected_lead = next(i["lead"] for i in SAMPLE_INBOX if i["label"] in choice)
    st.markdown("**📨 Client's email**")
    show_client_email(selected_lead)

    st.divider()
    st.subheader("✍️ Or Test Custom Inquiry")
    custom_name = st.text_input("Name", value="")
    custom_msg = st.text_area("Message", value="", placeholder="e.g. Pre-approved for $550k, 3 beds in Oakridge...")
    run_btn = st.button("🚀 Run Concierge Pipeline", type="primary", use_container_width=True)

if run_btn:
    t0 = time.time()
    lead = (
        {"lead_id": "LEAD-CUSTOM", "name": custom_name or "Guest", "email": "guest@example.com", "message": custom_msg}
        if custom_msg.strip() else selected_lead
    )
    with open("listings.json", "r", encoding="utf-8") as f:
        listings = json.load(f)

    with st.status("Running 4-Agent Pipeline...", expanded=True) as status:
        st.write("1️⃣ **Intake & Triage Agent** extracting requirements...")
        triage = call_agent(
            "Extract buyer requirements & score priority (High/Medium/Low). Return JSON: lead_id, name, email, priority, priority_reason, max_budget (number/null), min_bedrooms (number/null), preferred_neighborhood (string/null), wants_viewing (bool), preferred_days (string/null).",
            lead,
        )
        st.write("2️⃣ **Listing Matcher Agent** filtering inventory...")
        candidates = [
            x for x in listings
            if x["status"] == "available"
            and (triage.get("max_budget") is None or x["price"] <= triage["max_budget"])
            and (triage.get("min_bedrooms") is None or x["bedrooms"] >= triage["min_bedrooms"])
        ]
        matches = call_agent(
            "Rank top 3 matching listings from candidates. Return JSON: matched_count, matches ([{id, address, neighborhood, price, bedrooms, url, why_it_fits}]). Copy url exactly from candidates, no_match_reason.",
            {"buyer": triage, "candidates": candidates},
        )
        st.write("3️⃣ **Scheduler & Drafting Agent** writing email...")
        draft = call_agent(
            "Available slots: Tuesday 2:00 PM, Thursday 10:00 AM, Thursday 3:30 PM. Draft a warm email with matched properties, each followed by its url copied exactly as a plain link on its own line (or ask to adjust criteria if 0 matches). Do not write a sign-off, closing thanks, or phone number: the team sign-off is added automatically. Return JSON: email_subject, email_body, proposed_slots.",
            {"buyer": triage, "matches": matches},
        )
        st.write("4️⃣ **QA & Guardrail Agent** verifying facts...")
        qa = call_agent(
            "Verify all addresses, prices, bedrooms, and links (url) in draft exist in matches. The team sign-off is added automatically later, so do not add one or flag it as missing. Return JSON: qa_status ('Approved' or 'Needs Human Review'), qa_notes, final_email ({subject, body}).",
            {"matches": matches, "draft": draft},
        )
        # Show homes from our own listing data, not the AI's copy of it
        by_id = {x["id"]: x for x in candidates}
        match_ids = dict.fromkeys(m.get("id") for m in matches.get("matches") or [])
        homes = [by_id[i] for i in match_ids if i in by_id][:3]
        body = add_homes_link(qa["final_email"]["body"], [h["id"] for h in homes])
        qa["final_email"]["body"] = add_sign_off(body)
        elapsed = round(time.time() - t0, 1)
        st.session_state.stats["processed"] += 1
        st.session_state.stats["avg_sec"] = elapsed
        st.session_state.result = {"lead": lead, "triage": triage, "qa": qa, "slots": draft.get("proposed_slots", []), "homes": homes}
        status.update(label=f"Pipeline Complete in {elapsed}s!", state="complete")

# --- 3. VIEWING CALENDAR + DRAFTED EMAIL ---
if st.session_state.result:
    res = st.session_state.result
    col_in, col_ai = st.columns([2, 1])
    with col_in:
        st.subheader("📨 Client's Email")
        show_client_email(res["lead"])
    with col_ai:
        st.subheader("🔎 What the AI Understood")
        show_ai_understanding(res["triage"])
    st.divider()

    col_cal, col_email = st.columns([1, 2])

    with col_cal:
        st.subheader("📅 Viewing Calendar")
        st.metric("Lead Priority", res["triage"].get("priority", "N/A"))
        slots = res["slots"] or ["Tuesday 2:00 PM", "Thursday 10:00 AM", "Thursday 3:30 PM"]
        picked_slot = st.radio("Proposed Viewing Slots:", slots)
        if st.button("📆 Book Viewing Slot", use_container_width=True):
            st.session_state.stats["booked"] += 1
            st.success(f"Viewing booked for **{picked_slot}**!")

    with col_email:
        st.subheader("✉️ Drafted Email")
        st.success(f"QA Status: {res['qa'].get('qa_status')} — {res['qa'].get('qa_notes', '')}")
        st.markdown(f"**To:** `{res['lead']['email']}` | **Subject:** {res['qa']['final_email']['subject']}")
        body = st.text_area("Body", res["qa"]["final_email"]["body"], height=200)
        if st.button("🔍 View full email"):
            show_full_email(res["lead"]["email"], res["qa"]["final_email"]["subject"], body)
        if st.button("✅ Approve & Send Email", type="primary"):
            st.session_state.sent_ids.add(res["lead"]["lead_id"])
            st.toast(f"Email sent to {res['lead']['email']}!", icon="✉️")
            st.rerun()

    # --- 4. MATCHED HOMES: one at a time, or all together ---
    homes = res.get("homes", [])
    if homes:
        st.divider()
        st.subheader("🏘️ Matched Homes")
        show_all = f"View all {len(homes)}"
        view = show_all
        if len(homes) > 1:
            options = [f"Option {n}" for n in range(1, len(homes) + 1)] + [show_all]
            # Clicking the chosen button again clears it, so fall back to showing all
            view = st.segmented_control("Choose a home to view", options, default=show_all) or show_all
        if view == show_all:
            show_homes_side_by_side(homes)
        else:
            n = options.index(view) + 1
            show_home(n, homes[n - 1])
        if len(homes) > 1:
            st.link_button("🔗 Open buyer's page", homes_link([h["id"] for h in homes]))
