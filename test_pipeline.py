"""Tests for the deterministic parts of the pipeline. No API key needed.
Run with: python -m unittest -v
"""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from run_pipeline import (
    DraftOutput, Match, MatcherOutput, TriageOutput,
    SIGN_OFF, add_homes_link, add_sign_off, check_facts, filter_listings, ground_matches,
    homes_from_ids, homes_link, parse_prices, parse_urls,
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


if __name__ == "__main__":
    unittest.main()
