"""Picks the AI model for each agent, with fallbacks and a privacy rule.

Edit TIERS and AGENT_TIERS to change models. A model is written "provider:model id".

Privacy rule: an email is "real" unless the caller says it is made-up test data. Real emails
only go to models that do not train on prompts. If none is set up, the run stops with a
clear message. It never falls back to a free model.
"""
import json
import os
from functools import lru_cache
from types import SimpleNamespace
from urllib.parse import urlparse

from openai import OpenAI, OpenAIError
from pydantic import BaseModel

from run_pipeline import call_agent, load_prompt, log_usage

SYNTHETIC, REAL = "synthetic", "real"
OPENROUTER_URL = "https://openrouter.ai/api/v1"

# Tried from left to right. Models whose provider is not set up are skipped.
TIERS = {
    "cheap": [
        "ollama:qwen3.5:4b",
        "gemini:gemini-3.1-flash-lite",
        "openrouter:google/gemini-3.1-flash-lite",
    ],
    "strong": [
        "openrouter:anthropic/claude-haiku-5.5",
        "openrouter:google/gemini-3.8-flash",
        "gemini:gemini-3.1-flash-lite",
    ],
}

# US dollars per 1 million tokens (input, output), from https://ai.google.dev/gemini-api/docs/pricing
# Only Gemini needs this. OpenRouter reports the real cost of each call, and Ollama is free.
GEMINI_PRICES = {
    "gemini-3.1-flash-lite": (0.25, 1.50),
}

# Which tier each agent uses. To override one agent, set the variable named here in .env,
# for example MODELS_TRIAGE=openrouter:qwen/qwen3.8-flash,gemini:gemini-3.1-flash-lite
AGENT_TIERS = {
    "0_email_sorter.md": ("cheap", "MODELS_SORTER"),
    "1_intake_triage.md": ("cheap", "MODELS_TRIAGE"),
    "2_listing_matcher.md": ("cheap", "MODELS_MATCHER"),
    "3_scheduler_drafting.md": ("strong", "MODELS_DRAFTING"),
    "4_qa_guardrails.md": ("cheap", "MODELS_GUARDRAILS"),
    "5_short_reply.md": ("strong", "MODELS_DRAFTING"),
    "6_short_reply_qa.md": ("cheap", "MODELS_GUARDRAILS"),
}


class NoModelError(RuntimeError):
    """No allowed model could answer. The message says what to set up."""


def is_on(name: str) -> bool:
    return os.environ.get(name, "").lower() in ("1", "true", "yes")


def models_for(prompt_file: str) -> list[str]:
    tier, variable = AGENT_TIERS[prompt_file]
    override = [m.strip() for m in os.environ.get(variable, "").split(",") if m.strip()]
    return override or TIERS[tier]


def is_configured(spec: str) -> bool:
    provider = spec.partition(":")[0]
    if provider == "ollama":
        return bool(os.environ.get("OLLAMA_BASE_URL"))
    if provider == "openrouter":
        return bool(os.environ.get("OPENROUTER_API_KEY"))
    if provider == "gemini":
        return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    raise ValueError(f"Unknown provider in '{spec}'. Use ollama, openrouter or gemini.")


def any_provider() -> bool:
    return any(is_configured(p) for p in ("ollama:", "openrouter:", "gemini:"))


def is_private(spec: str) -> bool:
    """True if this model may see a real client's email."""
    provider, _, model = spec.partition(":")
    if provider == "ollama":
        # Ollama can also pass prompts to its cloud, or run on another machine
        host = urlparse(os.environ.get("OLLAMA_BASE_URL", "")).hostname
        return host in ("localhost", "127.0.0.1", "::1") and not model.endswith("cloud")
    if provider == "openrouter":
        # Paid models only. ask_openai_style also sends data_collection: deny.
        return not model.endswith(":free") and model != "openrouter/free"
    if provider == "gemini":
        # The free tier lets Google use and review prompts. Code cannot see which tier a key is on.
        return is_on("GEMINI_PAID_TIER")
    return False


def strict_schema(schema: type[BaseModel]) -> dict:
    """The JSON schema with extra fields banned at every level, as strict mode needs."""
    def close(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
            for value in node.values():
                close(value)
        elif isinstance(node, list):
            for value in node:
                close(value)
        return node
    return close(schema.model_json_schema())


@lru_cache
def gemini_client():
    from google import genai
    return genai.Client()


@lru_cache
def openai_style_client(provider: str) -> OpenAI:
    """The key is always passed in, so the library never falls back to OPENAI_API_KEY."""
    if provider == "openrouter":
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise NoModelError("OPENROUTER_API_KEY is not set.")
        return OpenAI(api_key=key, base_url=OPENROUTER_URL, timeout=60, max_retries=1)
    base = os.environ["OLLAMA_BASE_URL"].rstrip("/").removesuffix("/v1")
    return OpenAI(api_key="ollama", base_url=f"{base}/v1", timeout=180, max_retries=0)


def gemini_cost(model: str, usage) -> float | None:
    """Estimated cost at the paid price. None if the model has no price in GEMINI_PRICES.
    Cached tokens count at full price, so the estimate is never too low."""
    if usage is None or model not in GEMINI_PRICES:
        return None
    input_price, output_price = GEMINI_PRICES[model]
    output = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    return ((usage.prompt_token_count or 0) * input_price + output * output_price) / 1_000_000


def ask_openai_style(provider: str, model: str, prompt_file: str, payload: dict,
                     schema: type[BaseModel], data_class: str, on_cost) -> BaseModel:
    if provider == "openrouter":
        rules = {"require_parameters": True}
        if data_class == REAL:
            rules["data_collection"] = "deny"
        extra = {"extra_body": {"provider": rules}}
    else:
        extra = {"reasoning_effort": "none"}  # Small local models are very slow when they think first
    response = openai_style_client(provider).chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": load_prompt(prompt_file)},
                  {"role": "user", "content": json.dumps(payload)}],
        response_format={"type": "json_schema", "json_schema": {
            "name": schema.__name__, "strict": True, "schema": strict_schema(schema)}},
        **extra,
    )
    usage = response.usage
    if usage:  # Logged before the check below: a bad reply still costs money
        details = usage.prompt_tokens_details
        log_usage(SimpleNamespace(
            prompt_token_count=usage.prompt_tokens,
            cached_content_token_count=details.cached_tokens if details else 0,
            candidates_token_count=usage.completion_tokens,
            thoughts_token_count=0,  # Already counted in completion_tokens
        ), f"{provider}:{model}")
        cost = 0 if provider == "ollama" else getattr(usage, "cost", None)
        on_cost(usage.prompt_tokens + usage.completion_tokens, cost)
    else:
        on_cost(0, None)
    if not response.choices:
        raise OpenAIError("The reply was empty.")
    return schema.model_validate_json(response.choices[0].message.content or "")


def ask_model(spec: str, prompt_file: str, payload: dict, schema: type[BaseModel],
              data_class: str, on_cost) -> BaseModel:
    """on_cost(tokens, dollars) is called once per reply, even if the reply is then rejected."""
    provider, _, model = spec.partition(":")
    if provider == "gemini":
        def on_usage(usage):
            on_cost(((usage.total_token_count if usage else 0) or 0), gemini_cost(model, usage))
        return call_agent(gemini_client(), prompt_file, payload, schema, model=model, on_usage=on_usage)
    return ask_openai_style(provider, model, prompt_file, payload, schema, data_class, on_cost)


class Router:
    """One per email. Call it like ask(prompt_file, payload, schema).
    models_used records which model answered for each agent.
    total_tokens and cost_usd add up every reply, including rejected ones and rewrites.
    cost_usd is None if any reply had no known price, so a partial total is never shown."""

    def __init__(self, data_class: str = REAL, on_step=lambda text: None):
        if data_class not in (SYNTHETIC, REAL):
            raise ValueError(f"Unknown data class: {data_class}")
        self.data_class = data_class
        self.on_step = on_step
        self.models_used: dict[str, str] = {}
        self.total_tokens = 0
        self.cost_usd: float | None = 0.0

    def add_cost(self, tokens: int, dollars: float | None) -> None:
        self.total_tokens += tokens
        if dollars is None or self.cost_usd is None:
            self.cost_usd = None
        else:
            self.cost_usd = round(self.cost_usd + dollars, 6)

    def __call__(self, prompt_file: str, payload: dict, schema: type[BaseModel]) -> BaseModel:
        ready = [m for m in models_for(prompt_file) if is_configured(m)]
        allowed = ready if self.data_class == SYNTHETIC else [m for m in ready if is_private(m)]
        if not allowed:
            raise NoModelError(
                f"No private model is set up for {prompt_file}, so this step was not sent to any AI. "
                "Set OPENROUTER_API_KEY, or set GEMINI_PAID_TIER=1 if your Gemini key has billing "
                "turned on." if ready else
                f"No model is set up for {prompt_file}. Add an API key to .env."
            )
        failures = []
        for spec in allowed:
            try:
                reply = ask_model(spec, prompt_file, payload, schema, self.data_class, self.add_cost)
            except Exception as error:  # Each provider has its own error types, so catch them all
                # Type and code only: the full error can repeat the client's email
                code = getattr(error, "status_code", None) or getattr(error, "code", None)
                failures.append(f"{spec} ({type(error).__name__}{f' {code}' if code else ''})")
                self.on_step(f"   {failures[-1]} failed")
                continue
            self.models_used[prompt_file] = spec
            return reply
        raise NoModelError("Every allowed model failed: " + ", ".join(failures))
