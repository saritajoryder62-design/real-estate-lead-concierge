"""Tests for the model router and its privacy rule. No API key needed, and nothing is sent."""
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from openai import OpenAIError

import model_router
from model_router import REAL, SYNTHETIC, NoModelError, Router, is_private, strict_schema
from run_pipeline import MatcherOutput, QAOutput

QA = QAOutput(qa_status="Approved", qa_notes="ok")
GUARD = "4_qa_guardrails.md"


class RouterTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in list(os.environ):  # Ignore the keys and settings on this computer
            if name.startswith(("GEMINI_", "GOOGLE_", "OPENROUTER_", "OPENAI_", "OLLAMA_", "MODELS_")):
                del os.environ[name]
        model_router.openai_style_client.cache_clear()
        self.addCleanup(model_router.openai_style_client.cache_clear)

    def run_router(self, data_class, replies=None):
        """Returns (router, models asked). replies maps a model to an error to raise."""
        asked = []

        def fake(spec, *args):
            asked.append(spec)
            if replies and spec in replies:
                raise replies[spec]
            return QA
        router = Router(data_class)
        with patch("model_router.ask_model", fake):
            try:
                router(GUARD, {}, QAOutput)
            except NoModelError as error:
                return error, asked
        return router, asked

    def test_real_email_never_reaches_free_gemini(self):
        os.environ["GEMINI_API_KEY"] = "x"
        result, asked = self.run_router(REAL)
        self.assertIsInstance(result, NoModelError)
        self.assertEqual(asked, [])
        self.assertEqual(self.run_router(SYNTHETIC)[1], ["gemini:gemini-3.1-flash-lite"])

    def test_paid_gemini_may_see_real_email(self):
        os.environ.update(GEMINI_API_KEY="x", GEMINI_PAID_TIER="1")
        self.assertEqual(self.run_router(REAL)[1], ["gemini:gemini-3.1-flash-lite"])

    def test_fallback_for_real_email_skips_free_models(self):
        os.environ.update(OPENROUTER_API_KEY="x", GEMINI_API_KEY="x",
                          MODELS_GUARDRAILS="openrouter:a/b, openrouter:c/d:free, gemini:g, openrouter:e/f")
        router, asked = self.run_router(REAL, {"openrouter:a/b": OpenAIError("down")})
        self.assertEqual(asked, ["openrouter:a/b", "openrouter:e/f"])
        self.assertEqual(router.models_used, {GUARD: "openrouter:e/f"})

    def test_email_text_is_not_in_the_failure_message(self):
        os.environ["GEMINI_API_KEY"] = "x"
        error, _ = self.run_router(SYNTHETIC, {"gemini:gemini-3.1-flash-lite": OpenAIError("client@example.com")})
        self.assertNotIn("client@example.com", str(error))

    def test_real_is_the_default(self):
        self.assertEqual(Router().data_class, REAL)

    def test_only_local_ollama_is_private(self):
        for url, model, expected in (("http://localhost:11434", "qwen3.5:4b", True),
                                     ("http://localhost:11434", "big:120b-cloud", False),
                                     ("https://ollama.example.com", "qwen3.5:4b", False)):
            with self.subTest(url=url, model=model):
                os.environ["OLLAMA_BASE_URL"] = url
                self.assertEqual(is_private(f"ollama:{model}"), expected)

    def test_openai_key_is_never_used(self):
        os.environ["OPENAI_API_KEY"] = "wrong-key"
        self.assertFalse(model_router.any_provider())
        with self.assertRaises(NoModelError):
            model_router.openai_style_client("openrouter")
        os.environ["OPENROUTER_API_KEY"] = "right-key"
        client = model_router.openai_style_client("openrouter")
        self.assertEqual(client.api_key, "right-key")
        self.assertIn("openrouter.ai", str(client.base_url))

    def test_openrouter_is_told_not_to_collect_real_data(self):
        sent = {}

        def create(**kwargs):
            sent.update(kwargs)
            message = SimpleNamespace(content=QA.model_dump_json())
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=message)])
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch("model_router.openai_style_client", return_value=client):
            reply = model_router.ask_model("openrouter:a/b", GUARD, {}, QAOutput, REAL)
        self.assertEqual(reply, QA)
        self.assertEqual(sent["extra_body"]["provider"]["data_collection"], "deny")

    def test_schema_is_closed_at_every_level(self):
        schema = strict_schema(MatcherOutput)
        self.assertEqual(json.dumps(schema).count('"additionalProperties": false'), 2)


if __name__ == "__main__":
    unittest.main()
