"""Tests for the Google Sheets store and the approval queue. Uses a fake sheet, so nothing goes online."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import gspread
from gspread.utils import a1_range_to_grid_range
from streamlit.testing.v1 import AppTest

from run_pipeline import BASE_DIR, load_json
from approval_queue import cost_summary
from sheets_store import RUN_COLUMNS, SheetsStore, StoreError, to_nzd

LISTINGS = load_json(BASE_DIR / "listings.json")


class FakeTab:
    def __init__(self, title):
        self.title, self.rows, self.col_count = title, [], 20

    def row_values(self, n):
        return self.rows[n - 1] if len(self.rows) >= n else []

    def get_all_values(self):
        return self.rows

    def get_all_records(self, numericise_ignore):
        return [dict(zip(self.rows[0], [str(v) for v in row])) for row in self.rows[1:]]

    def append_row(self, row, value_input_option, table_range=None):
        assert value_input_option == "RAW"
        self.rows.append(list(row))

    def append_rows(self, rows, value_input_option, table_range=None):
        for row in rows:
            self.append_row(row, value_input_option)

    def find(self, text, in_column):
        for n, row in enumerate(self.rows, start=1):
            if row[in_column - 1] == text:
                return SimpleNamespace(row=n)

    def cell(self, row, col):
        return SimpleNamespace(value=self.rows[row - 1][col - 1])

    def update(self, values, range_name, value_input_option):
        assert value_input_option == "RAW"
        grid = a1_range_to_grid_range(range_name)
        self.rows[grid["startRowIndex"]][grid["startColumnIndex"]:grid["endColumnIndex"]] = values[0]

    def add_cols(self, count):
        self.col_count += count

    def freeze(self, rows):
        pass


class FakeSheet:
    url = "https://docs.google.com/spreadsheets/d/fake"

    def __init__(self):
        self.tabs = {}

    def worksheets(self):
        return list(self.tabs.values())

    def worksheet(self, name):
        if name not in self.tabs:
            raise gspread.WorksheetNotFound(name)
        return self.tabs[name]

    def add_worksheet(self, name, rows, cols):
        self.tabs[name] = FakeTab(name)
        return self.tabs[name]


def new_store():
    store = SheetsStore(FakeSheet())
    store.set_up(LISTINGS)
    return store


class SheetsStoreTest(unittest.TestCase):
    def setUp(self):
        self.store = new_store()

    def add_run(self, **values):
        return self.store.append_run({**dict.fromkeys(RUN_COLUMNS, ""), "run_id": "run-1",
                                      "approval_status": "Pending", **values})

    def test_listings_survive_the_round_trip(self):
        self.assertEqual(self.store.read_properties(), LISTINGS)

    def test_set_up_twice_adds_nothing(self):
        self.store.set_up(LISTINGS)
        self.assertEqual(len(self.store.read_properties()), len(LISTINGS))

    def test_price_typed_by_hand(self):
        prices = self.store.tab("Properties").rows
        prices[1][4] = "$541,000"
        self.assertEqual(self.store.read_properties()[0]["price"], 541000)
        prices[1][4] = "offers"
        with self.assertRaisesRegex(StoreError, "row 2.*price"):
            self.store.read_properties()

    def test_approval_changes_only_its_own_cells(self):
        self.add_run(draft_body="Hi", models_used="m")
        self.store.update_approval("run-1", "Edited", "Hello")
        run = self.store.read_runs()[0]
        self.assertEqual((run["draft_body"], run["final_body"], run["approval_status"], run["models_used"]),
                         ("Hi", "Hello", "Edited", "m"))
        self.assertTrue(run["reviewed_at"])

    def test_a_decision_is_final(self):
        self.add_run()
        self.store.update_approval("run-1", "Rejected")
        with self.assertRaisesRegex(StoreError, "already handled"):
            self.store.update_approval("run-1", "Approved", "x")

    def test_set_up_adds_the_cost_columns_to_an_older_tab(self):
        self.add_run(draft_body="Hi")
        rows = self.store.sheet.tabs["Agent_Runs"].rows
        rows[:] = [row[:20] for row in rows]  # As made before the cost columns
        store = SheetsStore(self.store.sheet)
        with self.assertRaisesRegex(StoreError, "python sheets_store.py"):
            store.read_runs()
        store.set_up(LISTINGS)
        self.assertEqual(rows[0], RUN_COLUMNS)
        self.assertEqual(store.sheet.tabs["Agent_Runs"].col_count, len(RUN_COLUMNS))
        self.assertEqual(store.read_runs()[0]["draft_body"], "Hi")

    def test_moved_columns_are_refused(self):
        store = SheetsStore(self.store.sheet)
        self.store.sheet.tabs["Agent_Runs"].rows[0] = RUN_COLUMNS[::-1]
        with self.assertRaisesRegex(StoreError, "in this order"):
            store.read_runs()


class CostTest(unittest.TestCase):
    def test_cost_in_nzd(self):
        with patch.dict(os.environ, {"USD_TO_NZD": ""}):
            self.assertEqual(to_nzd(0.002018), 0.0038)
            self.assertIsNone(to_nzd(None))
        with patch.dict(os.environ, {"USD_TO_NZD": "2"}):
            self.assertEqual(to_nzd(0.002018), 0.004)
        with patch.dict(os.environ, {"USD_TO_NZD": "two"}), self.assertRaises(StoreError):
            to_nzd(1)

    def test_summary_skips_demo_and_unknown_costs(self):
        runs = [{"cost_nzd": "0.0038", "models_used": "gemini"}, {"cost_nzd": "0.0042", "models_used": "gemini"},
                {"cost_nzd": "", "models_used": "gemini"}, {"cost_nzd": "0.0", "models_used": "demo replies"}]
        self.assertIn("NZ$4.00 per 1,000 emails (average of 2 emails)", cost_summary(runs))
        self.assertIsNone(cost_summary(runs[2:]))


class QueueOnPageTest(unittest.TestCase):
    """The admin page in demo mode, with a fake sheet behind it."""

    def setUp(self):
        env = patch.dict(os.environ, {"DEMO_MODE": "1", "GOOGLE_SHEET_ID": "fake", "ADMIN_PASSWORD": ""})
        env.start()
        self.addCleanup(env.stop)
        import streamlit as st
        st.cache_resource.clear()  # So each test gets its own fake sheet
        self.store = new_store()
        connect = patch("sheets_store.SheetsStore.from_env", return_value=self.store)
        connect.start()
        self.addCleanup(connect.stop)
        self.addCleanup(st.cache_resource.clear)
        self.app = AppTest.from_file("app.py", default_timeout=60).run()

    def button(self, text):
        return next(b for b in self.app.button if text in b.label)

    def reply(self):
        return next(t for t in self.app.text_area if t.label == "Reply")

    def run_lead(self, name):
        radio = self.app.sidebar.radio[0]
        radio.set_value(next(o for o in radio.options if name in o)).run()
        self.button("Run Concierge").click().run()
        self.assertFalse(self.app.exception)

    def test_queue_blocks_wrong_price_then_saves_the_edit(self):
        self.run_lead("Omar")
        run = self.store.read_runs()[0]
        self.assertEqual((run["approval_status"], run["guardrail_status"]), ("Pending", "Needs Human Review"))
        self.assertEqual((run["total_tokens"], run["cost_nzd"]), ("0", "0.0"))
        self.assertGreater(float(run["run_seconds"]), 0)
        self.assertTrue(self.button("Approve reply").disabled)
        self.reply().set_value(self.reply().value.replace("$657,000", "$675,000")).run()
        self.assertFalse(self.button("Approve reply").disabled)
        self.button("Approve reply").click().run()
        self.assertFalse(self.app.exception)
        run = self.store.read_runs()[0]
        self.assertEqual(run["approval_status"], "Edited")
        self.assertIn("$675,000", run["final_body"])

    def test_main_page_approval_reject_and_no_draft(self):
        self.run_lead("Sarah")
        self.button("Approve & Send").click().run()
        self.run_lead("Tom")
        self.button("Reject reply").click().run()
        self.run_lead("Dan")
        self.assertEqual([r["approval_status"] for r in self.store.read_runs()],
                         ["No Draft", "Rejected", "Approved"])
        self.assertFalse(self.app.error)

    def test_failed_save_does_not_approve(self):
        self.run_lead("Sarah")
        with patch.object(self.store, "update_approval", side_effect=ConnectionError("secret detail")):
            self.button("Approve & Send").click().run()
        self.assertTrue(any("Not approved" in e.value and "secret" not in e.value for e in self.app.error))
        self.assertFalse(any(o.startswith("✅") for o in self.app.sidebar.radio[0].options))


class PasswordTest(unittest.TestCase):
    def open_page(self, **values):
        env = {"DEMO_MODE": "1", "GOOGLE_SHEET_ID": "", "ADMIN_PASSWORD": "", **values}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        return AppTest.from_file("app.py", default_timeout=60).run()

    def test_online_without_a_password_stays_closed(self):
        app = self.open_page(RENDER="true")
        self.assertTrue(app.error)
        self.assertFalse(app.button)

    def test_password_opens_the_page(self):
        app = self.open_page(ADMIN_PASSWORD="correct")
        app.text_input[0].set_value("wrong").run()
        self.assertFalse(app.button)
        app.text_input[0].set_value("correct").run()
        self.assertTrue(app.button)


if __name__ == "__main__":
    unittest.main()
