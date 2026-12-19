"""Tests the buyer page with the sample listings. No API key needed.
Run with: python -m unittest -v
"""
import os
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class BuyerPageTest(unittest.TestCase):
    def open_page(self, ids=None, demo="1"):
        with patch.dict(os.environ, {"DEMO_MODE": demo, "GOOGLE_SHEET_ID": ""}):
            app = AppTest.from_file("homes_page.py", default_timeout=60)
            if ids:
                app.query_params["ids"] = ids
            app.run()
        self.assertFalse(app.exception)
        homes = [m.value for m in app.markdown if m.value.startswith("**Option")]
        return homes, [i.value for i in app.info]

    def test_demo_without_a_link_shows_sample_homes(self):
        homes, notes = self.open_page()
        self.assertEqual(len(homes), 3)
        self.assertIn("Example page", notes[0])

    def test_email_link_shows_only_its_homes(self):
        homes, notes = self.open_page("PROP-101,PROP-105")
        self.assertEqual(homes, ["**Option 1: 42 Maplewood Ave**", "**Option 2: 77 Willow Creek Rd**"])
        self.assertFalse(notes)

    def test_bad_link_shows_no_sample_homes(self):
        homes, notes = self.open_page("PROP-999")
        self.assertFalse(homes)
        self.assertIn("could not find", notes[0])

    def test_no_sample_homes_outside_demo_mode(self):
        homes, notes = self.open_page(demo="")
        self.assertFalse(homes)
        self.assertIn("could not find", notes[0])


if __name__ == "__main__":
    unittest.main()
