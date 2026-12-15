import os
import time
from functools import partial

import streamlit as st
from dotenv import load_dotenv

from home_card import show_home, show_homes_side_by_side
from run_pipeline import (
    AVAILABLE_SLOTS, BASE_DIR, DraftOutput, add_homes_link, add_sign_off,
    call_agent, check_facts, handle_email, homes_link, load_json,
)

st.set_page_config(page_title="Real Estate Lead Concierge", page_icon="🏡", layout="wide")
st.title("🏡 Real Estate Lead Concierge")
st.caption("Email Sorting → 4-Agent Pipeline: Intake & Triage → Listing Matcher → Scheduler & Drafting → QA Guardrail")
st.markdown("""
<style>
div[role="radiogroup"] { gap: 12px; }
div[role="radiogroup"] label { align-items: flex-start; }
</style>
""", unsafe_allow_html=True)

# Demo mode uses saved sample replies, so it needs no API key and costs nothing.
# It is on when DEMO_MODE=1, or when there is no Gemini key to use.
load_dotenv(BASE_DIR / ".env")
HAS_KEY = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
DEMO_MODE = os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes") or not HAS_KEY
PLANTED_MISTAKES = {
    "LEAD-004": "the wrong price in the first draft, and the rewrite that fixes it, are both scripted.",
    "LEAD-009": "the wrong price, which the AI repeats in every rewrite, is scripted.",
}
LISTINGS = load_json(BASE_DIR / "listings.json")

if DEMO_MODE:
    st.info(
        "**Demo mode.** The AI replies are saved samples, and nothing is sent or booked. "
        "The fact check is real. Two drafts have planted price mistakes: "
        "Priya Patel's is fixed by a rewrite, and Omar Haddad's needs you to fix it."
    )

@st.cache_resource
def get_client():
    from google import genai
    return genai.Client()

def get_ask(lead_id: str):
    """Returns the function that gets each agent's reply: saved in demo mode, Gemini otherwise."""
    if not DEMO_MODE:
        return partial(call_agent, get_client())
    replies = load_json(BASE_DIR / "demo_replies.json")[lead_id]

    times_asked = {}

    def saved_reply(prompt_file, payload, schema):
        time.sleep(0.5)  # Short pause so each step can be seen
        reply = replies[prompt_file]
        if isinstance(reply, list):  # One saved reply per try, for the self-correction loop
            n = times_asked.get(prompt_file, 0)
            times_asked[prompt_file] = n + 1
            reply = reply[min(n, len(reply) - 1)]
        return schema.model_validate(reply)
    return saved_reply

# --- Session State for Live Analytics & Results ---
if "stats" not in st.session_state:
    st.session_state.stats = {"processed": 0, "drafted": 0, "passed": 0, "last_sec": None, "booked": 0}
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
    {
        "label": "🔴 HIGH | Priya Patel ($500k, Oakridge)",
        "lead": {
            "lead_id": "LEAD-004", "name": "Priya Patel", "email": "priya.patel@example.com",
            "message": "Pre-approved to $500,000 and ready to buy. Looking for 3 bedrooms in Oakridge. Could I view something Thursday morning?"
        }
    },
    {
        "label": "🔴 HIGH | Omar Haddad ($700k, Westfield)",
        "lead": {
            "lead_id": "LEAD-009", "name": "Omar Haddad", "email": "omar.haddad@example.com",
            "message": "Pre-approved up to $700,000. My family needs 4 bedrooms in Westfield. Could we view something on Tuesday?"
        }
    },
    {
        "label": "✉️ NEW | Tom Walker (Following up)",
        "lead": {
            "lead_id": "LEAD-005", "name": "Tom Walker", "email": "tom.walker@example.com",
            "message": "Hi, I spoke to one of your agents last week and have not heard back. Could someone call me on 555-0142 after 4pm?"
        }
    },
    {
        "label": "✉️ NEW | Grace Lee (77 Willow Creek Rd)",
        "lead": {
            "lead_id": "LEAD-006", "name": "Grace Lee", "email": "grace.lee@example.com",
            "message": "Is 77 Willow Creek Rd still available, and how many bedrooms does it have? Also, are pets allowed and how old is the roof?"
        }
    },
    {
        "label": "✉️ NEW | Dan Brooks (Not happy)",
        "lead": {
            "lead_id": "LEAD-007", "name": "Dan Brooks", "email": "dan.brooks@example.com",
            "message": "I want to make a formal complaint. Your agent did not turn up to our viewing on Saturday and nobody has called to explain."
        }
    },
    {
        "label": "✉️ NEW | Bright Signs (Invoice)",
        "lead": {
            "lead_id": "LEAD-008", "name": "Bright Signs", "email": "accounts@brightsigns.example.com",
            "message": "Please find attached invoice 2041 for six For Sale boards. Payment is due in 14 days."
        }
    },
]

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

EMAIL_TYPES = {
    "buyer_enquiry": "Buyer enquiry",
    "property_question": "Question about a property",
    "callback_request": "Wants a call",
    "viewing_change": "Change to a viewing",
    "seller_enquiry": "Wants to sell",
    "needs_person": "Needs a person",
    "not_client": "Not a client email",
    "not_sure": "AI is not sure",
}

def show_sorting(res: dict):
    with st.container(border=True):
        st.text(f"Type: {EMAIL_TYPES[res['sorted'].category]}\nWhy: {res['reason']}")

def show_rewrites(tries: list):
    """Shows what the fact check found in each draft before the AI fixed it, or ran out of tries."""
    rewrites = len(tries) - 1
    if not rewrites:
        return
    times = "once" if rewrites == 1 else f"{rewrites} times"
    result = "needed a person" if tries[-1] else "now correct"
    with st.expander(f"🔁 AI rewrote this draft {times}: {result}", expanded=True):
        st.text("\n".join(
            f"Draft {n}: {' '.join(problems) if problems else 'Passed the fact check'}"
            for n, problems in enumerate(tries, start=1)
        ))

def show_agent_task(res: dict):
    """What our agent must do, because the AI cannot phone people or answer everything."""
    with st.container(border=True):
        st.text(res["agent_task"])
        if res["sorted"].phone:
            st.text(f"Call: {res['sorted'].phone}")
        if res["sorted"].preferred_time:
            st.text(f"When: {res['sorted'].preferred_time}")

# --- 1. TOP ANALYTICS ROW ---
stats_row = st.container()  # Filled in at the end of the script, so the numbers are up to date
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
    st.header("📥 Inbox")
    labels = [
        f"✅ {i['label']}" if i["lead"]["lead_id"] in st.session_state.sent_ids else i["label"]
        for i in SAMPLE_INBOX
    ]
    choice = st.radio("Select an email:", labels)
    selected_lead = next(i["lead"] for i in SAMPLE_INBOX if i["label"] in choice)
    st.markdown("**📨 Client's email**")
    show_client_email(selected_lead)

    st.divider()
    st.subheader("✍️ Or Test Custom Inquiry")
    if DEMO_MODE:
        st.caption("Needs live AI, so it is off in demo mode.")
    custom_name = st.text_input("Name", value="", disabled=DEMO_MODE)
    custom_msg = st.text_area("Message", value="", disabled=DEMO_MODE, placeholder="e.g. Pre-approved for $550k, 3 beds in Oakridge...")
    run_btn = st.button("🚀 Run Concierge Pipeline", type="primary", use_container_width=True)

if run_btn:
    t0 = time.time()
    lead = (
        {"lead_id": "LEAD-CUSTOM", "name": custom_name or "Guest", "email": "guest@example.com", "message": custom_msg}
        if custom_msg.strip() else selected_lead
    )
    with st.status("Reading the email...", expanded=True) as status:
        out = handle_email(lead, LISTINGS, get_ask(lead["lead_id"]), on_step=st.text)
        elapsed = round(time.time() - t0, 1)
        status.update(label="Pipeline complete", state="complete")

    stats = st.session_state.stats
    stats["processed"] += 1
    stats["last_sec"] = elapsed
    result = {**out, "run": stats["processed"], "lead": lead, "homes": []}
    if "draft" in out:
        # Show homes from our own listing data, in the order the matcher ranked them
        by_id = {x["id"]: x for x in LISTINGS}
        result["homes"] = [by_id[m.id] for m in out["matcher"].matches]
        body = out["draft"].email_body
        if out["route"] == "buyer":
            body = add_homes_link(body, [h["id"] for h in result["homes"]])
        result["body"] = add_sign_off(body)
        stats["drafted"] += 1
        stats["passed"] += not out["fact_problems"]
    st.session_state.result = result

# --- 3. VIEWING CALENDAR + DRAFTED EMAIL ---
if st.session_state.result:
    res = st.session_state.result
    col_in, col_ai = st.columns([2, 1])
    with col_in:
        st.subheader("📨 Client's Email")
        show_client_email(res["lead"])
    with col_ai:
        st.subheader("🔎 What the AI Understood")
        show_sorting(res)
        if res["route"] == "buyer":
            show_ai_understanding(res["triage"].model_dump())
    st.divider()

    # No draft: a person handles it, or it is not from a client
    if "draft" not in res:
        if res["route"] == "left_alone":
            st.info("**Left alone.** This is not from a client, so the AI did not write a reply.")
        else:
            st.warning("**A person needs to handle this.** The AI did not write a reply.")
        if st.button("✅ Mark as done"):
            st.session_state.sent_ids.add(res["lead"]["lead_id"])
            st.rerun()

if st.session_state.result and "draft" in st.session_state.result:
    col_cal, col_email = st.columns([1, 2])

    with col_cal:
        if res["route"] == "reply":
            st.subheader("📞 Task for Agent")
            show_agent_task(res)
        else:
            st.subheader("📅 Viewing Calendar")
            st.metric("Lead Priority", res["triage"].priority)
            slots = res["draft"].proposed_slots or AVAILABLE_SLOTS
            picked_slot = st.radio("Proposed Viewing Slots:", slots)
            if st.button("📆 Book Viewing Slot", use_container_width=True):
                st.session_state.stats["booked"] += 1
                st.success(f"Simulated booking for **{picked_slot}**. No calendar was changed.")

    with col_email:
        st.subheader("✉️ Drafted Email")
        check_result = st.container()  # Sits above the email, but needs the edited text below
        subject = res["draft"].email_subject
        st.markdown(f"**To:** `{res['lead']['email']}` | **Subject:** {subject}")
        body = st.text_area("Body", res["body"], height=200, key=f"body_{res['run']}")

        # Check the text on screen, so admin's own edits are checked too.
        # Our own buyer page link is not a listing link, so leave it out.
        own_link = homes_link([h["id"] for h in res["homes"]])
        on_screen = DraftOutput(email_subject=subject, email_body=body.replace(own_link, ""),
                                proposed_slots=res["draft"].proposed_slots)
        problems = check_facts(on_screen, res["matcher"].matches, LISTINGS, res.get("triage"))
        qa = res["qa"]
        with check_result:
            if problems:
                st.error("**Needs human review: fact check failed**")
                for problem in problems:
                    st.text(f"• {problem}")
                st.caption(f"AI reviewer said: {qa.qa_status}. Fix the email below, then press Ctrl+Enter to check again.")
            elif qa.qa_status != "Approved":
                st.warning("**Needs human review: flagged by the AI reviewer**")
                st.text(qa.qa_notes)
            else:
                st.success("**Approved:** passed the AI review and the fact check")
            show_rewrites(res["tries"])
            if DEMO_MODE and res["lead"]["lead_id"] in PLANTED_MISTAKES:
                st.caption(f"Demo note: {PLANTED_MISTAKES[res['lead']['lead_id']]}")

        if st.button("🔍 View full email"):
            show_full_email(res["lead"]["email"], subject, body)
        if st.button("✅ Approve & Send (simulated)", type="primary", disabled=bool(problems)):
            st.session_state.sent_ids.add(res["lead"]["lead_id"])
            st.toast("Approved. Simulated only: no email was sent.", icon="✉️")
            st.rerun()

    # --- 4. MATCHED HOMES: one at a time, or all together ---
    homes = res.get("homes", [])
    if homes:
        st.divider()
        st.subheader("🏘️ Matched Homes" if res["route"] == "buyer" else "🏘️ Homes in This Email")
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
        if len(homes) > 1 and res["route"] == "buyer":
            st.link_button("🔗 Open buyer's page", homes_link([h["id"] for h in homes]))

# --- Fill in the top row: real counts from this session only ---
stats = st.session_state.stats
with stats_row:
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Emails Processed", stats["processed"])
    k2.metric("Last Run", "Demo" if DEMO_MODE else f"{stats['last_sec']}s" if stats["last_sec"] else "None yet")
    k3.metric("Passed Fact Check", f"{stats['passed']} of {stats['drafted']}")
    k4.metric("Viewings (simulated)", stats["booked"])
    st.caption("Counts for this session only.")
