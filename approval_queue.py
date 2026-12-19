"""The approval queue on the admin page: every logged run, and a person's decision on each draft."""
from types import SimpleNamespace

import pandas as pd
import streamlit as st

from run_pipeline import DraftOutput, Match, check_facts, homes_link
from sheets_store import APPROVED, EDITED, PENDING, REJECTED

TABLE_COLUMNS = ["created_at", "approval_status", "client_name", "email_type", "priority",
                 "matched_property_ids", "guardrail_status", "guardrail_notes", "data_class", "models_used",
                 "total_tokens", "cost_nzd", "run_seconds"]


def check_run(run: dict, body: str, listings: list) -> list[str]:
    """The same fact check as the main page, rebuilt from a logged run."""
    ids = [i for i in run["matched_property_ids"].split(",") if i]
    by_id = {h["id"]: h for h in listings}
    matches = [Match(**{k: by_id[i][k] for k in Match.model_fields if k in by_id[i]}, why_it_fits="")
               for i in ids if i in by_id]
    buyer = SimpleNamespace(max_budget=int(run["max_budget"]) if run["max_budget"] else None,
                            min_bedrooms=int(run["min_bedrooms"]) if run["min_bedrooms"] else None)
    # Our own buyer page link is not a listing link, so leave it out
    draft = DraftOutput(email_subject=run["draft_subject"],
                        email_body=body.replace(homes_link(ids), ""), proposed_slots=[])
    return check_facts(draft, matches, listings, buyer)


def status_for(body: str, draft_body: str) -> str:
    return APPROVED if body.strip() == draft_body.strip() else EDITED


def cost_summary(runs: list[dict]) -> str | None:
    """The average AI cost in plain words. Skips demo runs and runs with no known cost."""
    costs = [float(r["cost_nzd"]) for r in runs if r["cost_nzd"] and "demo replies" not in r["models_used"]]
    if not costs:
        return None
    average = sum(costs) / len(costs)
    emails = "1 email" if len(costs) == 1 else f"{len(costs)} emails"
    return f"Estimated AI cost: about NZ${average * 1000:,.2f} per 1,000 emails (average of {emails})"


def show_queue(store, listings: list) -> None:
    title, link = st.columns([3, 1])
    title.subheader("🗂️ Approval Queue")
    link.link_button("📄 Open Google Sheet", store.url, width="stretch")

    runs = store.read_runs()
    if not runs:
        st.caption("No runs logged yet.")
        return
    summary = cost_summary(runs)
    if summary:
        st.text(summary)
    table = pd.DataFrame(runs)[TABLE_COLUMNS]
    table["cost_nzd"] = pd.to_numeric(table["cost_nzd"], errors="coerce")
    st.dataframe(table, hide_index=True, width="stretch", column_config={
        "cost_nzd": st.column_config.NumberColumn("AI cost (NZD)", format="$%.4f")})

    pending = {r["run_id"]: r for r in runs if r["approval_status"] == PENDING}
    if not pending:
        st.caption("Nothing is waiting for approval.")
        return
    run_id = st.selectbox(
        f"Waiting for approval ({len(pending)})", list(pending),
        format_func=lambda i: f"{pending[i]['client_name']}: {pending[i]['draft_subject']} ({i[-4:]})")
    run = pending[run_id]
    with st.expander("Client's email"):
        st.text(run["inquiry"])
    if run["guardrail_status"] != "Passed":
        st.warning("**Flagged by the guardrails**")
        st.text(run["guardrail_notes"])
    body = st.text_area("Reply", run["draft_body"], height=260, key=f"queue_{run_id}")
    problems = check_run(run, body, listings)
    if problems:
        st.error("**Fact check failed.** Fix the reply, then press Ctrl+Enter to check again.")
        for problem in problems:
            st.text(f"• {problem}")

    approve, reject = st.columns(2)
    if approve.button("✅ Approve reply", disabled=bool(problems), width="stretch"):
        store.update_approval(run_id, status_for(body, run["draft_body"]), body)
        st.rerun()
    if reject.button("❌ Reject reply", width="stretch"):
        store.update_approval(run_id, REJECTED)
        st.rerun()
