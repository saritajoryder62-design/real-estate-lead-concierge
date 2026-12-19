"""Tests the scoring in live_test.py with fixed replies. No API key needed, and no calls to Gemini."""
import contextlib
import io
import unittest
from typing import get_args

from live_test import run_tests, summarise
from run_pipeline import BASE_DIR, QAOutput, ReplyOutput, SortOutput, load_json

EMAILS = load_json(BASE_DIR / "live_test_emails.json")
LISTINGS = load_json(BASE_DIR / "listings.json")


def fixed_ask(category, body="Hi", phone=None):
    replies = {
        SortOutput: SortOutput(category=category, reason="r", phone=phone, preferred_time=None),
        ReplyOutput: ReplyOutput(email_subject="s", email_body=body, agent_task="t"),
        QAOutput: QAOutput(qa_status="Approved", qa_notes="ok"),
    }
    return lambda prompt_file, payload, schema: replies[schema].model_copy()


class LiveTestScoringTest(unittest.TestCase):
    def run_one(self, lead_id, ask):
        test = next(e for e in EMAILS if e["lead_id"] == lead_id)
        with contextlib.redirect_stdout(io.StringIO()):
            return run_tests([test], LISTINGS, ask)

    def test_emails_use_real_categories(self):
        allowed = get_args(SortOutput.model_fields["category"].annotation)
        for email in EMAILS:
            self.assertIn(email["expect"], allowed)
        self.assertEqual(len({e["lead_id"] for e in EMAILS}), 20)

    def test_correct_answer_scores(self):
        rows, _, _ = self.run_one("T10", fixed_ask("callback_request", phone="555-0171"))
        self.assertTrue(rows[0]["sorted_ok"] and rows[0]["phone_ok"] and rows[0]["final_draft_ok"])

    def test_drafting_a_reply_to_a_complaint_is_counted(self):
        rows, _, _ = self.run_one("T14", fixed_ask("callback_request"))
        self.assertFalse(rows[0]["sorted_ok"])
        self.assertTrue(rows[0]["wrongly_drafted"])

    def test_wrong_price_fails_first_and_final_draft(self):
        rows, _, _ = self.run_one("T06", fixed_ask("property_question", body="It is $1,000."))
        self.assertFalse(rows[0]["first_draft_ok"])
        self.assertFalse(rows[0]["final_draft_ok"])

    def test_error_is_reported_not_scored(self):
        def broken(prompt_file, payload, schema):
            raise ValueError("bad reply")
        rows, failed, _ = self.run_one("T01", broken)
        self.assertEqual((rows, failed), ([], 1))
        self.assertIn("error: 1", summarise(rows, failed))


if __name__ == "__main__":
    unittest.main()
