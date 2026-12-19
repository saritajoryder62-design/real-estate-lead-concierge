"""Tests the admin page in demo mode. No API key needed.
Run with: python -m unittest -v
"""
import os
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class DemoModeTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"DEMO_MODE": "1", "GOOGLE_SHEET_ID": "", "ADMIN_PASSWORD": ""})
        env.start()
        self.addCleanup(env.stop)
        no_ai = patch("google.genai.Client", side_effect=AssertionError("Demo mode called Gemini"))
        no_ai.start()
        self.addCleanup(no_ai.stop)
        self.app = AppTest.from_file("app.py", default_timeout=60).run()

    def button(self, text):
        return next(b for b in self.app.button if text in b.label)

    def body(self):
        return next(t for t in self.app.text_area if t.label == "Body")

    def run_lead(self, name):
        radio = self.app.sidebar.radio[0]
        radio.set_value(next(o for o in radio.options if name in o)).run()
        self.button("Run Concierge").click().run()
        self.assertFalse(self.app.exception)

    def test_clean_leads_pass(self):
        for name in ("Sarah", "Mark", "Alex"):
            with self.subTest(name):
                self.run_lead(name)
                self.assertFalse(self.app.error)
                self.assertTrue(self.app.success)
                self.assertFalse(self.button("Approve").disabled)
        self.assertEqual(self.app.metric[2].value, "3 of 3")

    def test_ai_fixes_its_own_mistake(self):
        self.run_lead("Priya")
        self.assertFalse(self.app.error)
        self.assertIn("$495,000", self.body().value)
        self.assertIn("once: now correct", self.app.main.expander[0].label)
        self.assertFalse(self.button("Approve").disabled)

    def test_person_fixes_what_ai_could_not(self):
        self.run_lead("Omar")
        self.assertTrue(self.app.error)
        self.assertTrue(any("$657,000" in t.value for t in self.app.main.text))
        self.assertTrue(self.button("Approve").disabled)
        self.body().set_value(self.body().value.replace("$657,000", "$675,000")).run()
        self.assertFalse(self.app.error)
        self.button("Approve").click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(any(o.startswith("✅") and "Omar" in o for o in self.app.sidebar.radio[0].options))

    def test_admin_edit_is_checked(self):
        self.run_lead("Sarah")
        self.body().set_value(self.body().value.replace("$540,000", "$400,000")).run()
        self.assertTrue(self.app.error)
        self.assertTrue(self.button("Approve").disabled)

    def test_callback_gives_reply_and_agent_task(self):
        self.run_lead("Tom")
        self.assertFalse(self.app.error)
        shown = [t.value for t in self.app.main.text]
        self.assertIn("Call: 555-0142", shown)
        self.assertIn("When: after 4pm", shown)
        self.assertIn("Bailey Admin Team", self.body().value)

    def test_property_question_shows_the_home(self):
        self.run_lead("Grace")
        self.assertFalse(self.app.error)
        self.assertTrue(any("77 Willow Creek Rd" in m.value for m in self.app.main.markdown))
        self.body().set_value(self.body().value.replace("4 bedrooms", "5 bedrooms")).run()
        self.assertTrue(self.app.error)

    def test_complaint_and_invoice_get_no_draft(self):
        for name, box in (("Dan", "warning"), ("Bright Signs", "info")):
            with self.subTest(name):
                self.run_lead(name)
                self.assertFalse([t for t in self.app.text_area if t.label == "Body"])
                self.assertTrue(any("did not write a reply" in b.value for b in self.app.get(box)))
        self.button("Mark as done").click().run()
        self.assertTrue(any(o.startswith("✅") and "Bright" in o for o in self.app.sidebar.radio[0].options))
        self.assertEqual(self.app.metric[2].value, "0 of 0")

    def test_custom_inquiry_is_off(self):
        self.assertTrue(self.app.sidebar.text_area[0].disabled)


if __name__ == "__main__":
    unittest.main()
