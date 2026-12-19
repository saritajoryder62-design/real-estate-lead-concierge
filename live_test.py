"""Tests the workflow with live Gemini on 20 made-up emails, and prints a score.

This uses your Gemini key and your quota: about 60 calls for all 20 emails.
    python live_test.py               all 20 emails
    python live_test.py --limit 3     only the first 3, to try it out
    python live_test.py --pause 10    wait longer between calls if you hit a rate limit

Every draft is saved to outputs/live_test/results.md so you can read them yourself.
"""
import argparse
import sys
import time

from run_pipeline import BASE_DIR, OUTPUT_DIR, ROUTES, call_agent, handle_email, load_json

RETRY_WAITS = [15, 45]  # Seconds to wait when Gemini is busy or rate limited


def score_email(test: dict, out: dict) -> dict:
    """Compares one result with what we expected. None means the check does not apply."""
    allowed = [test["expect"], *test.get("also_ok", [])]
    category = out["sorted"].category
    safe_routes = {ROUTES.get(c, "person") for c in allowed}
    row = {
        "lead_id": test["lead_id"],
        "expected": test["expect"],
        "got": category,
        "sorted_ok": category in allowed,
        # The costly mistake: AI wrote a reply to an email it should not have answered
        "wrongly_drafted": "draft" in out and not safe_routes & {"buyer", "reply"},
        "needs_ok": None,
        "phone_ok": None,
        "first_draft_ok": None,
        "final_draft_ok": None,
    }
    if "needs" in test and "triage" in out:
        row["needs_ok"] = all(
            str(getattr(out["triage"], field)).lower() == str(value).lower()
            for field, value in test["needs"].items()
        )
    if "phone" in test:
        row["phone_ok"] = out["sorted"].phone == test["phone"]
    if "draft" in out:
        row["first_draft_ok"] = not out["tries"][0]
        row["final_draft_ok"] = not out["fact_problems"]
    return row


def summarise(rows: list, failed: int) -> str:
    def count(field):
        checked = [r[field] for r in rows if r[field] is not None]
        return f"{sum(checked)} of {len(checked)}"
    return "\n".join([
        f"Sorted correctly:               {count('sorted_ok')}",
        f"Wrongly given an AI draft:      {count('wrongly_drafted')}  (should be 0)",
        f"Buyer needs read correctly:     {count('needs_ok')}",
        f"Phone number read correctly:    {count('phone_ok')}",
        f"First draft passed fact check:  {count('first_draft_ok')}",
        f"Final draft passed fact check:  {count('final_draft_ok')}",
        f"Not tested because of an error: {failed}",
    ])


def describe(test: dict, out: dict, row: dict) -> str:
    """One email's result, written out for a person to read."""
    lines = [f"## {test['lead_id']}: {test['name']}", "", "**Email:** " + test["message"], "",
             f"**Expected:** {row['expected']}  ", f"**Got:** {row['got']} ({out['reason']})  "]
    if row["needs_ok"] is False:
        lines.append(f"**Needs misread:** {out['triage'].model_dump()}  ")
    if "draft" in out:
        lines += [f"**Fact check, each try:** {out['tries']}  ",
                  f"**AI reviewer:** {out['qa'].qa_status}. {out['qa'].qa_notes}  ",
                  f"**Agent task:** {out.get('agent_task', 'none')}", "",
                  "```text", f"Subject: {out['draft'].email_subject}", "", out["draft"].email_body, "```"]
    return "\n".join(lines) + "\n"


def live_ask(client, pause: float):
    """Calls Gemini, with a pause between calls and a retry when it is busy."""
    from google.genai import errors

    def ask(prompt_file, payload, schema):
        for wait in [*RETRY_WAITS, None]:
            time.sleep(pause)
            try:
                return call_agent(client, prompt_file, payload, schema)
            except errors.APIError as error:
                if wait is None or error.code not in (429, 500, 503):
                    raise
                print(f"   Gemini is busy ({error.code}). Trying again in {wait}s...")
                time.sleep(wait)
    return ask


def run_tests(tests: list, listings: list, ask) -> tuple[list, int, list]:
    rows, failed, report = [], 0, []
    for test in tests:
        lead = {"email": f"{test['lead_id'].lower()}@example.com", **test}
        try:
            out = handle_email(lead, listings, ask, on_step=lambda text: None)
        except Exception as error:  # One bad reply must not lose the other results
            failed += 1
            print(f"⚠️  {test['lead_id']}  error: {type(error).__name__}: {str(error)[:150]}")
            report.append(f"## {test['lead_id']}: {test['name']}\n\nNot tested: {type(error).__name__}\n")
            continue
        row = score_email(test, out)
        rows.append(row)
        report.append(describe(test, out, row))
        bad = [f for f in ("sorted_ok", "needs_ok", "phone_ok", "final_draft_ok") if row[f] is False]
        if row["wrongly_drafted"]:
            bad.append("wrongly_drafted")
        print(f"{'❌' if bad else '✅'}  {row['lead_id']}  expected {row['expected']}, got {row['got']}"
              + (f"  <- check: {', '.join(bad)}" if bad else ""))
    return rows, failed, report


def main():
    parser = argparse.ArgumentParser(description="Test the workflow with live Gemini.")
    parser.add_argument("--limit", type=int, help="only run the first N emails")
    parser.add_argument("--pause", type=float, default=4, help="seconds to wait before each call")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # So emoji print on any Windows terminal

    from dotenv import load_dotenv
    from google import genai
    load_dotenv(BASE_DIR / ".env")
    ask = live_ask(genai.Client(), args.pause)

    tests = load_json(BASE_DIR / "live_test_emails.json")[:args.limit]
    print(f"Testing {len(tests)} emails with live Gemini. This takes a few minutes.\n")
    rows, failed, report = run_tests(tests, load_json(BASE_DIR / "listings.json"), ask)

    summary = summarise(rows, failed)
    path = OUTPUT_DIR / "live_test" / "results.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Live test results\n\n```text\n{summary}\n```\n\n" + "\n".join(report), encoding="utf-8")
    print(f"\n{summary}\n\nRead every draft in {path.relative_to(BASE_DIR)}.")


if __name__ == "__main__":
    main()
