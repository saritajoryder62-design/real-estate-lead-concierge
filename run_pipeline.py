import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel

BASE_DIR = Path(__file__).parent
PROMPTS_DIR = BASE_DIR / "prompts"
OUTPUT_DIR = BASE_DIR / "outputs"
USAGE_LOG = OUTPUT_DIR / "usage.jsonl"
MODEL = "gemini-3.1-flash-lite"

# Open viewing times this week. The drafting agent may only propose these.
AVAILABLE_SLOTS = ["Tuesday 2:00 PM", "Thursday 10:00 AM", "Thursday 3:30 PM"]

# Added to every email by code, so the AI can never get the name or phone number wrong.
CONTACT_PHONE = "0800 000 000"  # Placeholder: use the agency's real number before going live
SIGN_OFF = (
    f"Please don't hesitate to call us on {CONTACT_PHONE}.\n\n"
    "Thanks,\nThe Bailey Admin Team"
)


# How many times the AI may rewrite a draft that fails the fact check. After that, a person fixes it.
MAX_REWRITES = 2

# What happens to each kind of email. Anything not listed here goes to a person.
ROUTES = {
    "buyer_enquiry": "buyer",          # Full pipeline: match homes, draft, check
    "property_question": "reply",      # Short reply, plus a task for the agent
    "callback_request": "reply",
    "viewing_change": "reply",
    "seller_enquiry": "reply",
    "not_client": "left_alone",        # No draft
}

# If a client's email has any of these, a person handles it, whatever the AI decided.
PERSON_ONLY_PHRASES = ["formal complaint", "legal action", "lawyer", "tribunal", "refund", "bank account"]


# --- Strict JSON handoffs: each agent must return exactly this shape ---

class SortOutput(BaseModel):
    category: Literal["buyer_enquiry", "property_question", "callback_request", "viewing_change",
                      "seller_enquiry", "needs_person", "not_client", "not_sure"]
    reason: str
    phone: Optional[str]
    preferred_time: Optional[str]


class ReplyOutput(BaseModel):
    email_subject: str
    email_body: str
    agent_task: str


class TriageOutput(BaseModel):
    lead_id: str
    name: str
    email: str
    priority: Literal["High", "Medium", "Low"]
    priority_reason: str
    max_budget: Optional[int]
    min_bedrooms: Optional[int]
    preferred_neighborhood: Optional[str]
    wants_viewing: bool
    preferred_days: Optional[str]


class Match(BaseModel):
    id: str
    address: str
    neighborhood: str
    price: int
    bedrooms: int
    bathrooms: float
    url: str
    why_it_fits: str


class MatcherOutput(BaseModel):
    matched_count: int
    matches: list[Match]
    no_match_reason: Optional[str]


class DraftOutput(BaseModel):
    email_subject: str
    email_body: str
    proposed_slots: list[str]


class QAOutput(BaseModel):
    qa_status: Literal["Approved", "Needs Human Review"]
    qa_notes: str


# --- Helpers ---

def load_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_prompt(filename: str) -> str:
    return (PROMPTS_DIR / filename).read_text(encoding="utf-8")


def log_usage(usage, model: str = MODEL) -> None:
    """Adds one call's token counts to the usage log, which the dashboard turns into a cost.
    Holds no email text. A failed write never stops an email."""
    if usage is None:
        return
    line = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": model,
        "input": usage.prompt_token_count or 0,  # Includes the cached tokens
        "cached": usage.cached_content_token_count or 0,
        "output": (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0),
    }
    try:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(USAGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError as error:
        print(f"Could not write the usage log: {error}")


def call_agent(client, prompt_file: str, payload: dict, schema: type[BaseModel],
               model: str = MODEL, on_usage=None) -> BaseModel:
    """Calls Gemini with the agent's prompt file and checks the reply against its schema.
    on_usage, if given, gets the call's token counts."""
    from google.genai import types

    response = client.models.generate_content(
        model=model,
        contents=json.dumps(payload),
        config=types.GenerateContentConfig(
            system_instruction=load_prompt(prompt_file),
            response_mime_type="application/json",
            response_schema=schema,
        ),
    )
    log_usage(response.usage_metadata, model)  # Before the check below: a bad reply still costs money
    if on_usage:
        on_usage(response.usage_metadata)
    return schema.model_validate_json(response.text)


def filter_listings(listings: list, max_budget: Optional[int], min_bedrooms: Optional[int]) -> list:
    """Deterministic filter so the AI never recommends out-of-budget or pending homes."""
    return [
        item for item in listings
        if item["status"] == "available"
        and (max_budget is None or item["price"] <= max_budget)
        and (min_bedrooms is None or item["bedrooms"] >= min_bedrooms)
    ]


def ground_matches(matcher_out: MatcherOutput, candidates: list) -> MatcherOutput:
    """Drops any match the AI invented and copies the facts back from the source listing."""
    by_id = {item["id"]: item for item in candidates}
    grounded = []
    for match in matcher_out.matches:
        source = by_id.get(match.id)
        if source is None or any(m.id == match.id for m in grounded):
            continue
        grounded.append(Match(
            id=source["id"],
            address=source["address"],
            neighborhood=source["neighborhood"],
            price=source["price"],
            bedrooms=source["bedrooms"],
            bathrooms=source["bathrooms"],
            url=source["url"],
            why_it_fits=match.why_it_fits,
        ))
    grounded = grounded[:3]
    reason = matcher_out.no_match_reason if not grounded else None
    if not grounded and not reason:
        reason = "No available listings fit the buyer's budget and bedroom needs."
    return MatcherOutput(matched_count=len(grounded), matches=grounded, no_match_reason=reason)


def homes_link(listing_ids: list[str]) -> str:
    """Link to the buyer page (homes_page.py) that shows these homes together.
    Set HOMES_PAGE_URL to the public address once that page is online."""
    base = os.environ.get("HOMES_PAGE_URL") or "http://localhost:8502"
    return f"{base.rstrip('/')}/?ids={','.join(listing_ids)}"


def add_homes_link(body: str, listing_ids: list[str]) -> str:
    """Adds the "view all" link. One home already has its own link, so it needs no extra one."""
    if len(listing_ids) < 2:
        return body
    return f"{body.rstrip()}\n\nView all {len(listing_ids)} homes on one page:\n{homes_link(listing_ids)}"


def homes_from_ids(ids_text: str, listings: list) -> list:
    """Turns "PROP-101,PROP-103" from the link into listings.
    Skips unknown, repeated, and no longer available homes. Shows 3 at most."""
    by_id = {item["id"]: item for item in listings if item["status"] == "available"}
    ids = dict.fromkeys(part.strip() for part in ids_text.split(","))
    return [by_id[i] for i in ids if i in by_id][:3]


def add_sign_off(body: str) -> str:
    """Puts the fixed team sign-off at the end of the email."""
    return f"{body.rstrip()}\n\n{SIGN_OFF}"


def parse_prices(text: str) -> list[int]:
    """Finds dollar amounts such as $540,000 or $540k in the text."""
    prices = []
    for amount, suffix in re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s?([kKmM]?)\b", text):
        value = float(amount.replace(",", ""))
        if suffix.lower() == "k":
            value *= 1_000
        elif suffix.lower() == "m":
            value *= 1_000_000
        prices.append(int(value))
    return prices


def parse_urls(text: str) -> list[str]:
    """Finds web links such as https://example.com/listings/PROP-101 in the text."""
    urls = []
    for url in re.findall(r"https?://[^\s<>\"'()\[\]]+", text):
        urls.append(url.rstrip(".,;:!?"))
    return urls


def check_facts(draft: DraftOutput, matches: list[Match], all_listings: list,
                buyer: Optional[TriageOutput] = None) -> list[str]:
    """Hallucination guardrail: checks every price, address, bedroom count and slot
    in the draft against the source data. Returns a list of problems (empty = clean)."""
    problems = []
    text = f"{draft.email_subject}\n{draft.email_body}"

    allowed_prices = {m.price for m in matches}
    if buyer and buyer.max_budget is not None:
        allowed_prices.add(buyer.max_budget)
    for price in parse_prices(text):
        if price not in allowed_prices:
            problems.append(f"Price ${price:,} is not in the matched listings.")

    matched_ids = {m.id for m in matches}
    for listing in all_listings:
        if listing["address"].lower() in text.lower() and listing["id"] not in matched_ids:
            problems.append(f"Address '{listing['address']}' is not one of the matched listings.")

    matched_urls = {m.url for m in matches}
    known_urls = {listing.get("url") for listing in all_listings}
    for url in parse_urls(text):
        if url not in known_urls:
            problems.append(f"Link '{url}' does not exist in listings.json.")
        elif url not in matched_urls:
            problems.append(f"Link '{url}' is not one of the matched listings.")

    allowed_bedrooms = {m.bedrooms for m in matches}
    if buyer and buyer.min_bedrooms is not None:
        allowed_bedrooms.add(buyer.min_bedrooms)
    for count in re.findall(r"(\d+)[\s-]*(?:bedrooms?|beds?|br)\b", text, re.IGNORECASE):
        if int(count) not in allowed_bedrooms:
            problems.append(f"Bedroom count {count} is not in the matched listings.")

    for slot in draft.proposed_slots:
        if slot not in AVAILABLE_SLOTS:
            problems.append(f"Viewing slot '{slot}' is not an available slot.")

    if not matches:
        if draft.proposed_slots:
            problems.append("Viewing slots proposed but no property matched.")

    return problems


def draft_until_correct(ask, prompt_file: str, payload: dict, schema, check, on_step=print):
    """Self-correction loop: draft, check the facts, and send any problems back to the AI to fix.
    Stops when the draft is clean or the rewrites run out.
    Returns the last draft and the problems found in every try (the last one is the final result)."""
    draft = ask(prompt_file, payload, schema)
    tries = [check(draft)]
    while tries[-1] and len(tries) <= MAX_REWRITES:
        on_step("   Fact check failed: " + " ".join(tries[-1]))
        on_step(f"🔁  Asking the AI to fix it (rewrite {len(tries)} of {MAX_REWRITES})...")
        fix = {"previous_draft": draft.model_dump(), "problems_to_fix": tries[-1]}
        draft = ask(prompt_file, {**payload, **fix}, schema)
        tries.append(check(draft))
    on_step("   Fact check failed: a person must fix it" if tries[-1] else "   Fact check passed")
    return draft, tries


def run_agents(lead: dict, listings: list, ask, on_step=print) -> dict:
    """Runs all 4 agents and the fact check. Used by this script and by app.py.
    ask(prompt_file, payload, schema) gets one agent's reply, live or from saved demo replies."""
    # --- AGENT 1: Intake & Triage ---
    on_step("1️⃣  Running Intake & Triage Agent...")
    # Only send the fields the agent needs (the phone number stays local).
    triage_input = {k: lead.get(k) for k in ("lead_id", "name", "email", "message", "received_at")}
    triage = ask("1_intake_triage.md", triage_input, TriageOutput)
    budget = f"${triage.max_budget:,}" if triage.max_budget is not None else "not stated"
    on_step(f"   Priority: {triage.priority} | Budget: {budget}\n")

    # --- AGENT 2: Listing Matcher (Deterministic Filter + AI Ranking) ---
    on_step("2️⃣  Running Listing Matcher Agent...")
    candidates = filter_listings(listings, triage.max_budget, triage.min_bedrooms)
    if candidates:
        ranked = ask(
            "2_listing_matcher.md",
            {"buyer": triage.model_dump(), "filtered_listings": candidates},
            MatcherOutput,
        )
    else:
        # Graceful "No Match" fallback: nothing to rank, so skip the AI call.
        ranked = MatcherOutput(matched_count=0, matches=[], no_match_reason=None)
    matcher = ground_matches(ranked, candidates)
    on_step(f"   Matched {matcher.matched_count} properties.\n")

    # --- AGENT 3: Scheduler & Drafting (with fact check and self-correction) ---
    on_step("3️⃣  Running Scheduler & Drafting Agent...")
    draft, tries = draft_until_correct(
        ask, "3_scheduler_drafting.md",
        {"buyer": triage.model_dump(), "matches": matcher.model_dump(),
         "available_slots": AVAILABLE_SLOTS},
        DraftOutput,
        check=lambda d: check_facts(d, matcher.matches, listings, triage),
        on_step=on_step,
    )
    on_step(f"   Drafted Subject: {draft.email_subject}\n")

    # --- AGENT 4: QA & Guardrail (AI review of the final draft) ---
    on_step("4️⃣  Running QA & Guardrail Agent...")
    qa = ask(
        "4_qa_guardrails.md",
        {"lead": triage.model_dump(), "matches": matcher.model_dump(),
         "available_slots": AVAILABLE_SLOTS, "draft": draft.model_dump()},
        QAOutput,
    )
    return {"triage": triage, "matcher": matcher, "draft": draft, "qa": qa,
            "tries": tries, "fact_problems": tries[-1]}


def find_named_homes(text: str, listings: list) -> list:
    """Finds our listings named in an email by street address, link, or ID."""
    text = " ".join(text.lower().split())
    found = []
    for item in listings:
        street = item["address"].split(",")[0].lower()  # "880 Market St, Unit 4B" -> "880 market st"
        if any(re.search(rf"\b{re.escape(name)}\b", text) for name in (street, item["id"].lower())):
            found.append(item)
    return found


def pick_route(sorted_email: SortOutput, message: str) -> tuple[str, str]:
    """Decides what happens to the email. Code has the last word, not the AI.
    Returns (route, reason)."""
    route = ROUTES.get(sorted_email.category, "person")
    if route in ("buyer", "reply"):
        for phrase in PERSON_ONLY_PHRASES:
            if phrase in message.lower():
                return "person", f'The email mentions "{phrase}", so a person must handle it.'
    return route, sorted_email.reason


def handle_email(lead: dict, listings: list, ask, on_step=print) -> dict:
    """Sorts one email, then runs the right steps for it. Used by this script and by app.py."""
    on_step("📬  Running Email Sorting Agent...")
    email = {k: lead.get(k) for k in ("lead_id", "name", "email", "message")}
    sorted_email = ask("0_email_sorter.md", email, SortOutput)
    # Keep the phone number only if the client really wrote it
    if sorted_email.phone and sorted_email.phone not in lead["message"]:
        sorted_email.phone = None
    route, reason = pick_route(sorted_email, lead["message"])
    on_step(f"   Type: {sorted_email.category} | Next step: {route}\n")
    out = {"route": route, "reason": reason, "sorted": sorted_email}

    if route == "buyer":
        return {**out, **run_agents(lead, listings, ask, on_step)}
    if route != "reply":
        return out

    homes = find_named_homes(lead["message"], listings)
    matches = [Match(**{k: h[k] for k in Match.model_fields if k in h}, why_it_fits="Named in the email")
               for h in homes]
    on_step("✍️  Running Short Reply Agent...")

    def as_draft(reply: ReplyOutput) -> DraftOutput:
        return DraftOutput(email_subject=reply.email_subject, email_body=reply.email_body, proposed_slots=[])

    reply, tries = draft_until_correct(
        ask, "5_short_reply.md",
        {"lead": email, "sorted": sorted_email.model_dump(), "listings": homes}, ReplyOutput,
        check=lambda r: check_facts(as_draft(r), matches, listings),
        on_step=on_step,
    )
    on_step(f"   Drafted Subject: {reply.email_subject}\n")
    on_step("🔎  Running QA & Guardrail Agent...")
    qa = ask("6_short_reply_qa.md",
             {"lead": email, "listings": homes, "draft": reply.model_dump()}, QAOutput)
    return {**out, "matcher": MatcherOutput(matched_count=len(matches), matches=matches, no_match_reason=None),
            "draft": as_draft(reply), "qa": qa, "agent_task": reply.agent_task,
            "tries": tries, "fact_problems": tries[-1]}


def save_result(result: dict) -> Path:
    """Approved emails go to outputs/ready/, flagged ones to outputs/human_review_queue/,
    and emails that need no reply from us to outputs/left_alone/."""
    folder = {"Approved": "ready", "Left Alone": "left_alone"}.get(result["qa_status"], "human_review_queue")
    path = OUTPUT_DIR / folder / f"{result['crm_summary']['lead_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return path


def main():
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")  # Reads the API keys from .env if it is there

    # Imported here because these modules import this one
    import sheets_store
    from model_router import REAL, SYNTHETIC, NoModelError, Router

    # Your own file counts as a real client's email unless you add --synthetic
    args = [a for a in sys.argv[1:] if a != "--synthetic"]
    data_class = SYNTHETIC if not args or "--synthetic" in sys.argv else REAL
    lead = load_json(Path(args[0]) if args else BASE_DIR / "sample_lead.json")
    ask = Router(data_class, on_step=print)
    start = time.time()
    try:
        store = sheets_store.SheetsStore.from_env() if sheets_store.is_configured() else None
        listings = store.read_properties() if store else load_json(BASE_DIR / "listings.json")
        out = handle_email(lead, listings, ask)
        run_seconds = round(time.time() - start, 1)
    except (NoModelError, sheets_store.StoreError) as error:
        raise SystemExit(str(error))
    sorted_email = out["sorted"]
    if "draft" in out:
        draft, matches = out["draft"], out["matcher"].matches
        approved = out["qa"].qa_status == "Approved" and not out["fact_problems"]
        status = "Approved" if approved else "Needs Human Review"
        notes = [out["qa"].qa_notes] + [f"Fact check: {p}" for p in out["fact_problems"]]
        # The checked draft is sent as-is, plus the fixed sign-off (and the view-all link
        # for buyers); the QA agent never rewrites it.
        body = draft.email_body
        if out["route"] == "buyer":
            body = add_homes_link(body, [m.id for m in matches])
        final_email = {
            "to": lead["email"],
            "subject": draft.email_subject,
            "body": add_sign_off(body),
            "proposed_slots": draft.proposed_slots,
        }
    else:
        # A person handles it, or it is not from a client. No email is drafted.
        matches, final_email = [], None
        status = "Left Alone" if out["route"] == "left_alone" else "Needs Human Review"
        notes = [out["reason"]]

    result = {
        "qa_status": status,
        "qa_notes": notes,
        "crm_summary": {
            "lead_id": lead["lead_id"],
            "lead_name": lead["name"],
            "email_type": sorted_email.category,
            "priority": out["triage"].priority if "triage" in out else None,
            "matched_property_ids": [m.id for m in matches],
            "agent_task": out.get("agent_task"),
            "call_back": {"phone": sorted_email.phone, "preferred_time": sorted_email.preferred_time},
        },
        # Problems the fact check found in each draft, in order. An empty list means it passed.
        "fact_check_tries": out.get("tries", []),
        "final_email": final_email,
    }

    saved_to = save_result(result)
    if store:
        body = final_email["body"] if final_email else ""
        store.append_run(sheets_store.build_run(lead, out, body, data_class, ask.models_used,
                                                ask.total_tokens, ask.cost_usd, run_seconds))
    label = {"Approved": "✅ APPROVED", "Left Alone": "💤 LEFT ALONE"}.get(status, "🚩 NEEDS HUMAN REVIEW")
    print(f"\n{label} (saved to {saved_to.relative_to(BASE_DIR)}):")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
