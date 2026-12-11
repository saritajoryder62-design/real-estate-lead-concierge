# 🏡 Multi-Agent Real Estate Lead-to-Showing Concierge

An automated, 4-agent workflow built in Python with **Google Gemini** (`gemini-3.1-flash-lite`) that triages incoming buyer inquiries, matches them against property inventory, drafts personalized viewing emails, and enforces a QA guardrail before any message reaches a client.

> **Demo Video:** *[Add your 2-minute Loom / YouTube link here]*

---

## 🎯 The Business Problem
Real estate teams lose high-intent leads when response times slip—or waste hours manually checking inventory, qualifying budgets, and drafting follow-ups.

This system automates the entire **Lead-to-Showing** pipeline in under 60 seconds while keeping a **Human-in-the-Loop** approval gate for safety.

---

## 🏗️ Multi-Agent Architecture

```mermaid
flowchart LR
    A[Webhook / Email Lead] --> B[1. Intake & Triage Agent]
    B -->|Structured JSON| C[2. Listing Matcher Agent]
    C -->|Top 3 Matches| D[3. Scheduler & Drafting Agent]
    D -->|Draft + Slots| E[4. QA & Guardrail Agent]
    E -->|Approved| F[CRM Summary + Ready Email]
    E -->|Flagged| G[Human Review Queue]
```

### Agent Roles
1. **Intake & Triage Agent:** Extracts budget, bedrooms, neighborhood, and timeline from raw inquiries, then scores priority (`High` / `Medium` / `Low`).
2. **Listing Matcher Agent:** Filters available inventory (`listings.json`) by hard constraints (`status == "available"`, `price <= max_budget`, `bedrooms >= min_bedrooms`) and ranks the top 3 fits.
3. **Scheduler & Drafting Agent:** Checks available viewing slots and drafts a personalized email referencing exact property highlights.
4. **QA & Guardrail Agent:** Cross-checks the draft against the matched listings to prevent hallucinated prices, addresses, or unauthorized promises before marking it `Approved` or `Needs Human Review`.

---

## ✨ Engineering Highlights

* **Strict JSON Handoffs:** Every agent outputs structured JSON, checked against a Pydantic schema, so downstream agents never parse messy free-form text.
* **Hallucination Guardrail:** A dedicated QA agent reviews the draft, and a deterministic fact check verifies every price, address, bedroom count, and viewing slot in the email against the source data (`listings.json`). Any listing the matcher invents is dropped before drafting.
* **Human-in-the-Loop:** Approved emails are saved to `outputs/ready/`; flagged ones go to `outputs/human_review_queue/` with the reasons.
* **Graceful "No Match" Fallback:** If 0 listings match the buyer's budget, the system avoids inventing properties and politely asks to adjust criteria.
* **Production-Ready Design:** In production, `listings.json` is swapped for a live CRM/SQL database (e.g., PostgreSQL, Supabase, or HubSpot) and triggered via a live website webhook or Gmail.

---


## 📁 Project Structure

```text
MyFirstAgent/
├── run_pipeline.py      # Runs all 4 agents in order and prints the final output
├── test_pipeline.py     # Unit tests for the filter and fact-check guardrail (no API key needed)
├── requirements.txt     # Python packages to install
├── listings.json        # Mock property inventory (10 listings)
├── sample_lead.json     # Sample high-priority buyer inquiry
├── prompts/             # System prompt for each agent
│   ├── 1_intake_triage.md
│   ├── 2_listing_matcher.md
│   ├── 3_scheduler_drafting.md
│   └── 4_qa_guardrails.md
├── outputs/             # Created on run: ready/ and human_review_queue/
└── README.md
```

---

## ▶️ How to Run

1. Install the packages:
   ```bash
   pip install -r requirements.txt
   ```
2. Create a `.env` file in the project folder with your Gemini API key (it is git-ignored):
   ```text
   GEMINI_API_KEY=your-key-here
   ```
3. From the project folder, run:
   ```bash
   python run_pipeline.py
   ```
   To use a different lead, pass its file: `python run_pipeline.py my_lead.json`.
4. Run the tests:
   ```bash
   python -m unittest -v
   ```