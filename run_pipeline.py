import json
import os
from google import genai
from google.genai import types

# Uses GEMINI_API_KEY from your environment variables
client = genai.Client()
MODEL = "gemini-3.1-flash-lite"


def call_agent(system_prompt: str, user_input: str) -> dict:
    """Calls Gemini and returns parsed JSON."""
    response = client.models.generate_content(
        model=MODEL,
        contents=user_input,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
        ),
    )
    return json.loads(response.text)


def filter_listings(listings: list, max_budget: int, min_bedrooms: int) -> list:
    """Deterministic filter so the AI never recommends out-of-budget or pending homes."""
    return [
        item for item in listings
        if item["status"] == "available"
        and (max_budget is None or item["price"] <= max_budget)
        and (min_bedrooms is None or item["bedrooms"] >= min_bedrooms)
    ]


def main():
    with open("sample_lead.json", "r") as f:
        lead = json.load(f)
    with open("listings.json", "r") as f:
        listings = json.load(f)

    # --- AGENT 1: Intake & Triage ---
    print("1️⃣  Running Intake & Triage Agent...")
    triage_prompt = """
    You are a Real Estate Intake & Triage Agent.
    Extract buyer requirements and score priority ("High", "Medium", or "Low").
    Return JSON with keys: lead_id, name, email, priority, priority_reason,
    max_budget (number or null), min_bedrooms (number or null),
    preferred_neighborhood (string or null), wants_viewing (boolean), preferred_days (string or null).
    """
    triage_out = call_agent(triage_prompt, json.dumps(lead))
    print(f"   Priority: {triage_out['priority']} | Budget: ${triage_out['max_budget']:,}\n")

    # --- AGENT 2: Listing Matcher (Deterministic Filter + AI Ranking) ---
    print("2️⃣  Running Listing Matcher Agent...")
    candidates = filter_listings(
        listings, triage_out.get("max_budget"), triage_out.get("min_bedrooms")
    )
    matcher_prompt = """
    You are a Real Estate Listing Matcher Agent.
    Rank up to the top 3 matching listings from the filtered candidates.
    Return JSON with keys: matched_count (number), matches (list of {id, address, neighborhood, price, bedrooms, bathrooms, why_it_fits}), no_match_reason (string or null).
    """
    matcher_out = call_agent(
        matcher_prompt,
        json.dumps({"buyer": triage_out, "filtered_listings": candidates}),
    )
    print(f"   Matched {matcher_out['matched_count']} properties.\n")

    # --- AGENT 3: Scheduler & Drafting ---
    print("3️⃣  Running Scheduler & Drafting Agent...")
    drafting_prompt = """
    You are a Real Estate Concierge & Drafting Agent.
    Available viewing slots: Tuesday 2:00 PM, Thursday 10:00 AM, Thursday 3:30 PM.
    Draft a warm email presenting the matched properties (or politely ask to adjust criteria if 0 matches).
    If wants_viewing is true, propose 2 matching slots.
    Return JSON with keys: email_subject, email_body, proposed_slots (list of strings).
    """
    draft_out = call_agent(
        drafting_prompt,
        json.dumps({"buyer": triage_out, "matches": matcher_out}),
    )
    print(f"   Drafted Subject: {draft_out['email_subject']}\n")

    # --- AGENT 4: QA & Guardrail ---
    print("4️⃣  Running QA & Guardrail Agent...")
    qa_prompt = """
    You are a QA & Guardrail Agent.
    Verify that every address, price, and bedroom count in the draft exists in the matched listings.
    Return JSON with keys: qa_status ("Approved" or "Needs Human Review"), qa_notes,
    crm_summary ({lead_name, priority, matched_property_ids}),
    final_email ({subject, body}).
    """
    qa_out = call_agent(
        qa_prompt,
        json.dumps({"lead": triage_out, "matches": matcher_out, "draft": draft_out}),
    )

    print("\n✅ FINAL OUTPUT:")
    print(json.dumps(qa_out, indent=2))


if __name__ == "__main__":
    main()