"""Tests for the deterministic parts of the pipeline. No API key needed.
Run with: python -m unittest -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from run_pipeline import (
    DraftOutput, Match, MatcherOutput, TriageOutput,
    MAX_REWRITES, ReplyOutput, SIGN_OFF, SortOutput, QAOutput, add_homes_link, add_sign_off, call_agent, check_facts, draft_until_correct, filter_listings, ground_matches,
    find_named_homes, handle_email, homes_from_ids, homes_link, parse_prices, parse_urls,
)

LISTINGS = json.loads((Path(__file__).parent / "listings.json").read_text(encoding="utf-8"))


def buyer(max_budget=600000, min_bedrooms=3):
    return TriageOutput(
        lead_id="LEAD-1", name="Test", email="t@example.com", priority="High",
        priority_reason="r", max_budget=max_budget, min_bedrooms=min_bedrooms,
        preferred_neighborhood="Oakridge", wants_viewing=True, preferred_days=None,
    )


def match_for(listing_id):
    src = next(item for item in LISTINGS if item["id"] == listing_id)
    return Match(**{k: src[k] for k in ("id", "address", "neighborhood", "price",
                                         "bedrooms", "bathrooms", "url")}, why_it_fits="fits")


class FilterListingsTest(unittest.TestCase):
    def test_budget_and_bedrooms(self):
        ids = [x["id"] for x in filter_listings(LISTINGS, 600000, 3)]
        self.assertEqual(ids, ["PROP-101", "PROP-103", "PROP-105"])

    def test_pending_excluded(self):
        ids = [x["id"] for x in filter_listings(LISTINGS, None, None)]
        self.assertNotIn("PROP-107", ids)

    def test_price_equal_to_budget_included(self):
        ids = [x["id"] for x in filter_listings(LISTINGS, 540000, 3)]
        self.assertIn("PROP-101", ids)

    def test_no_match(self):
        self.assertEqual(filter_listings(LISTINGS, 100000, 3), [])


class GroundMatchesTest(unittest.TestCase):
    def test_invented_listing_dropped_and_facts_restored(self):
        candidates = filter_listings(LISTINGS, 600000, 3)
        fake = match_for("PROP-101").model_copy(update={"price": 1})
        fake = fake.model_copy(update={"url": "https://fake.example/x"})
        invented = Match(id="PROP-999", address="1 Fake St", neighborhood="X",
                         price=1, bedrooms=9, bathrooms=1, url="https://fake.example/999",
                         why_it_fits="x")
        out = ground_matches(MatcherOutput(matched_count=2, matches=[fake, invented],
                                           no_match_reason=None), candidates)
        self.assertEqual(out.matched_count, 1)
        self.assertEqual(out.matches[0].price, 540000)
        self.assertEqual(out.matches[0].url, "https://example.com/listings/PROP-101")

    def test_empty_gives_reason(self):
        out = ground_matches(MatcherOutput(matched_count=0, matches=[], no_match_reason=None), [])
        self.assertEqual(out.matched_count, 0)
        self.assertTrue(out.no_match_reason)


class SignOffTest(unittest.TestCase):
    def test_sign_off_added_once_at_end(self):
        out = add_sign_off("Hi Sarah,\n\nHere are three homes.\n\n")
        self.assertEqual(out, "Hi Sarah,\n\nHere are three homes.\n\n" + SIGN_OFF)
        self.assertIn("0800 123456578", out)
        self.assertTrue(out.endswith("The Bailey Admin Team"))


class EmailSortingTest(unittest.TestCase):
    def handle(self, category, message, phone=None, body="Hi"):
        """Runs handle_email with fixed AI replies, and records which agents were used."""
        self.used = []
        replies = {
            SortOutput: SortOutput(category=category, reason="r", phone=phone, preferred_time=None),
            ReplyOutput: ReplyOutput(email_subject="Hello", email_body=body, agent_task="Call them"),
            QAOutput: QAOutput(qa_status="Approved", qa_notes="ok"),
        }

        def ask(prompt_file, payload, schema):
            self.used.append(prompt_file)
            return replies[schema]
        lead = {"lead_id": "L", "name": "T", "email": "t@example.com", "message": message}
        return handle_email(lead, LISTINGS, ask, on_step=lambda text: None)

    def test_no_draft_for_person_not_sure_or_not_client(self):
        for category, route in (("needs_person", "person"), ("not_sure", "person"), ("not_client", "left_alone")):
            with self.subTest(category):
                out = self.handle(category, "Hello")
                self.assertEqual(out["route"], route)
                self.assertNotIn("draft", out)
                self.assertEqual(self.used, ["0_email_sorter.md"])

    def test_code_overrules_ai_on_legal_words(self):
        out = self.handle("callback_request", "Call me or I will speak to my LAWYER")
        self.assertEqual(out["route"], "person")
        self.assertNotIn("draft", out)

    def test_invented_phone_number_dropped(self):
        self.assertIsNone(self.handle("callback_request", "Please call me", phone="555-0000")["sorted"].phone)
        out = self.handle("callback_request", "Call 555-0142", phone="555-0142")
        self.assertEqual(out["sorted"].phone, "555-0142")

    def test_short_reply_is_fact_checked(self):
        good = self.handle("property_question", "How much is 9 Cedar Lane?", body="It is $495,000.")
        self.assertEqual(good["fact_problems"], [])
        bad = self.handle("property_question", "How much is 9 Cedar Lane?", body="It is $459,000.")
        self.assertTrue(any("459,000" in p for p in bad["fact_problems"]))

    def test_find_named_homes(self):
        def ids(text):
            return [h["id"] for h in find_named_homes(text, LISTINGS)]
        self.assertEqual(ids("Is 880 market st free?"), ["PROP-108"])
        self.assertEqual(ids("https://example.com/listings/PROP-107"), ["PROP-107"])
        self.assertEqual(ids("19 Cedar Lane"), [])  # Not our 9 Cedar Lane
        self.assertEqual(ids("Any homes?"), [])


class SelfCorrectionTest(unittest.TestCase):
    def run_loop(self, *prices):
        """The AI's first draft uses the first price, its rewrite the next one, and so on."""
        self.payloads = []

        def ask(prompt_file, payload, schema):
            price = prices[min(len(self.payloads), len(prices) - 1)]
            self.payloads.append(payload)
            return DraftOutput(email_subject="Home", email_body=f"42 Maplewood Ave, {price}", proposed_slots=[])
        return draft_until_correct(
            ask, "p.md", {"buyer": "b"}, DraftOutput,
            check=lambda d: check_facts(d, [match_for("PROP-101")], LISTINGS, buyer()),
            on_step=lambda text: None)

    def test_clean_draft_is_not_rewritten(self):
        _, tries = self.run_loop("$540,000")
        self.assertEqual(tries, [[]])

    def test_problem_is_sent_back_and_fixed(self):
        draft, tries = self.run_loop("$450,000", "$540,000")
        self.assertIn("$540,000", draft.email_body)
        self.assertEqual(len(tries), 2)
        self.assertEqual(tries[-1], [])
        retry = self.payloads[1]
        self.assertEqual(retry["buyer"], "b")
        self.assertIn("$450,000", retry["previous_draft"]["email_body"])
        self.assertIn("$450,000", retry["problems_to_fix"][0])

    def test_stops_when_rewrites_run_out(self):
        _, tries = self.run_loop("$450,000")
        self.assertEqual(len(self.payloads), 1 + MAX_REWRITES)
        self.assertTrue(tries[-1])


class HomesLinkTest(unittest.TestCase):
    def test_link_uses_public_address_when_set(self):
        with patch.dict(os.environ, {"HOMES_PAGE_URL": "https://homes.example.com/"}):
            self.assertEqual(homes_link(["PROP-101", "PROP-103"]),
                             "https://homes.example.com/?ids=PROP-101,PROP-103")

    def test_link_added_only_for_two_or_more_homes(self):
        self.assertEqual(add_homes_link("Hi", []), "Hi")
        self.assertEqual(add_homes_link("Hi", ["PROP-101"]), "Hi")
        self.assertIn("View all 2 homes", add_homes_link("Hi", ["PROP-101", "PROP-103"]))

    def test_ids_keep_order_and_skip_bad_ones(self):
        # PROP-999 does not exist, PROP-107 is pending, PROP-103 is repeated
        homes = homes_from_ids("PROP-103, PROP-999,PROP-107,PROP-103,PROP-101", LISTINGS)
        self.assertEqual([h["id"] for h in homes], ["PROP-103", "PROP-101"])

    def test_three_homes_at_most_and_empty_link(self):
        self.assertEqual(len(homes_from_ids("PROP-101,PROP-102,PROP-103,PROP-104", LISTINGS)), 3)
        self.assertEqual(homes_from_ids("", LISTINGS), [])


class CheckFactsTest(unittest.TestCase):
    def draft(self, body, slots=None):
        return DraftOutput(email_subject="Homes for you", email_body=body,
                           proposed_slots=slots if slots is not None else ["Tuesday 2:00 PM"])

    def test_clean_draft_passes(self):
        body = "42 Maplewood Ave is a 3-bedroom home at $540,000, within your $600,000 budget."
        self.assertEqual(check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer()), [])

    def test_wrong_price_flagged(self):
        body = "42 Maplewood Ave is listed at $520,000."
        problems = check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer())
        self.assertTrue(any("520,000" in p for p in problems))

    def test_unmatched_address_flagged(self):
        body = "You may also like 118 Harbor View Dr."
        problems = check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer())
        self.assertTrue(any("Harbor View" in p for p in problems))

    def test_wrong_bedrooms_flagged(self):
        body = "42 Maplewood Ave has 5 bedrooms."
        problems = check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer())
        self.assertTrue(any("Bedroom count 5" in p for p in problems))

    def test_unknown_slot_flagged(self):
        problems = check_facts(self.draft("Hi", ["Friday 9:00 AM"]),
                               [match_for("PROP-101")], LISTINGS, buyer())
        self.assertTrue(any("Friday" in p for p in problems))

    def test_matched_link_passes(self):
        body = "42 Maplewood Ave: https://example.com/listings/PROP-101."
        self.assertEqual(check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer()), [])

    def test_made_up_link_flagged(self):
        body = "See https://example.com/listings/PROP-999"
        problems = check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer())
        self.assertTrue(any("does not exist in listings.json" in p for p in problems))

    def test_unmatched_link_flagged(self):
        body = "Also see https://example.com/listings/PROP-102"
        problems = check_facts(self.draft(body), [match_for("PROP-101")], LISTINGS, buyer())
        self.assertTrue(any("not one of the matched listings" in p for p in problems))

    def test_parse_urls(self):
        text = "Link: https://example.com/listings/PROP-101. Or (https://example.com/listings/PROP-103)"
        self.assertEqual(parse_urls(text), ["https://example.com/listings/PROP-101",
                                            "https://example.com/listings/PROP-103"])

    def test_parse_prices(self):
        self.assertEqual(parse_prices("$540,000 or $585k"), [540000, 585000])


class UsageLogTest(unittest.TestCase):
    def call(self, log, text='{"qa_status": "Approved", "qa_notes": "ok"}'):
        usage = SimpleNamespace(prompt_token_count=100, cached_content_token_count=None,
                                candidates_token_count=20, thoughts_token_count=5)
        client = Mock()
        client.models.generate_content.return_value = SimpleNamespace(text=text, usage_metadata=usage)
        with patch("run_pipeline.USAGE_LOG", log):
            return call_agent(client, "5_short_reply.md", {"body": "private words"}, QAOutput)

    def test_logs_tokens_only_even_for_a_bad_reply(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "outputs" / "usage.jsonl"
            self.call(log)
            with self.assertRaises(ValueError):
                self.call(log, text="not json")
            lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(set(lines[0]), {"at", "model", "input", "cached", "output"})
        self.assertEqual([lines[0][k] for k in ("input", "cached", "output")], [100, 0, 25])

    def test_failed_write_does_not_stop_the_email(self):
        with tempfile.TemporaryDirectory() as folder:
            # A folder cannot be opened as a file, so the write fails.
            self.assertEqual(self.call(Path(folder)).qa_status, "Approved")


if __name__ == "__main__":
    unittest.main()
