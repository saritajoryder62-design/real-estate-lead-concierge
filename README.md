# 🏡 Multi-Agent Real Estate Lead-to-Showing Concierge

**[▶️ Try the live demo](https://bailey-lead-concierge.streamlit.app)**: no login needed. It uses saved sample replies and made-up customers, and the fact check is real. It may take a minute to wake up.

Try **Omar Haddad** to see a wrong price get blocked, or **Dan Brooks** to see a complaint go to a person.

An agentic email workflow for a real estate office, built in Python. Each agent can use **Google Gemini**, **OpenRouter** or a local **Ollama** model. It sorts incoming emails, matches buyers to homes, and drafts replies. Code checks the facts in every draft, the AI fixes its own mistakes, and a person approves before anything goes out. Listings and a log of every run can be kept in **Google Sheets**.

> **This is a portfolio demo.** The clients and listings are made up, and sending and booking are simulated.

---

## 🎯 The Business Problem
Real estate teams lose high-intent leads when response times slip—or waste hours manually checking inventory, qualifying budgets, and drafting follow-ups.

This system reads each email, decides what should happen to it, and prepares a checked reply, with a **Human-in-the-Loop** approval step for safety.

---

## 🏗️ Multi-Agent Architecture

```mermaid
flowchart TD
    A[Incoming email] --> S[Email Sorting Agent]
    S -->|Buyer enquiry| B[1. Intake & Triage Agent]
    S -->|Call request, property question,<br/>viewing change, seller| R[Short Reply Agent]
    S -->|Complaint, legal, offer, not sure| P[A person handles it]
    S -->|Invoice, supplier, spam| L[Left alone]
    B --> C[2. Listing Matcher Agent]
    C --> D[3. Scheduler & Drafting Agent]
    D --> F{Fact check in code}
    R --> F
    F -->|Problems found, up to 2 rewrites| X[Same agent rewrites its draft]
    X --> F
    F -->|Passed, or out of rewrites| Q[4. QA & Guardrail Agent]
    Q --> H[Admin edits, approves or rejects]
    H -.-> G[(Google Sheet, optional:<br/>listings, run log, approvals)]
    G -.->|Listings| C
```

### Agent Roles
* **Email Sorting Agent:** Decides what kind of email it is. Complaints, legal matters, offers and unclear emails get no AI draft.
* **1. Intake & Triage Agent:** Extracts budget, bedrooms, neighborhood, and timeline, then scores priority (`High` / `Medium` / `Low`).
* **2. Listing Matcher Agent:** Ranks the top 3 homes. Code first filters the listings by status, budget, and bedrooms.
* **3. Scheduler & Drafting Agent:** Drafts a personal email with the matched homes and open viewing times.
* **Short Reply Agent:** Drafts short replies to other client emails, and gives the human agent a task with anything it could not answer.
* **4. QA & Guardrail Agent:** Reviews the draft for invented facts, unauthorized promises, and tone.

---

## ✨ Engineering Highlights

* **Strict JSON Handoffs:** Every agent outputs structured JSON, checked against a Pydantic schema, so downstream agents never parse messy free-form text.
* **Fact Check in Code:** Checks every price, address, bedroom count, listing link, and viewing slot in a draft against the listings. Any listing the matcher invents is dropped before drafting.
* **Self-Correction Loop:** If the fact check fails, the AI gets the exact problems back and rewrites its draft. After 2 rewrites, a person must fix it.
* **Code Has the Last Word:** Words such as "formal complaint" or "lawyer" send a client's email to a person, whatever the AI decided.
* **Model Routing with Fallbacks:** Simple agents use cheap models and drafting uses stronger ones. If a model fails, the next one is tried.
* **Privacy Rule:** Real client emails go only to models set up as private. If there is none, the run stops.
* **Run Log and Approval Queue:** With Google Sheets set up, every run is logged with its draft, check results, models, tokens, cost and time. Staff can edit, approve or reject waiting drafts later on the admin page.
* **Cost Tracking:** The admin page shows the average AI cost per 1,000 emails in NZ dollars.
* **Human-in-the-Loop:** In the app, admin sees the client's email next to the draft. Edits are fact-checked too, and approval is blocked while the check fails. The script saves approved emails to `outputs/ready/` and flagged ones to `outputs/human_review_queue/`. Emails that need no reply go to `outputs/left_alone/`.
* **Demo Mode:** Runs on saved sample replies, so the app can be tried without an API key.
* **Graceful "No Match" Fallback:** If 0 listings match the buyer's budget, the system avoids inventing properties and politely asks to adjust criteria.
* **Path to Production:** Google Sheets already replaces `listings.json` when it is set up. In production, it could be swapped for a live query to the client's CRM (HubSpot/Salesforce) or SQL database (PostgreSQL/Supabase), and the pipeline could be triggered via a live website webhook or Gmail.

### Known Limits
* The fact check confirms that each price belongs to one of the matched homes. It would miss two matched homes having their prices swapped.
* It cannot check other claims, such as "pets are allowed". The QA agent and the person approving must catch those.
* The unit tests use stand-ins for Google Sheets and OpenRouter, so they do not prove the live connections work.

---

## 📁 Project Structure

```text
├── app.py                 # Admin page (Streamlit)
├── homes_page.py          # Buyer page: all matched homes on one page
├── home_card.py           # Home card used by both pages
├── run_pipeline.py        # The workflow, the fact check, and a command-line version
├── model_router.py        # Picks the AI model for each agent, with the privacy rule
├── sheets_store.py        # Google Sheets: listings and run log
├── approval_queue.py      # Approval queue on the admin page
├── prompts/               # System prompt for each agent
├── listings.json          # Mock property inventory (10 listings)
├── sample_lead.json       # Sample buyer email for the command line
├── demo_replies.json      # Saved replies for demo mode
├── live_test.py           # Scores the workflow with live Gemini
├── live_test_emails.json  # The 20 test emails and expected results
├── test_*.py              # Unit tests (no API key needed)
├── requirements.txt       # Python packages to install
└── outputs/               # Created on run (git-ignored)
```

---

## ▶️ How to Run

Install the packages:
```bash
pip install -r requirements.txt
```

### Try the demo (no API key)
Demo mode turns on by itself when no AI provider is set up. To force it on, set `DEMO_MODE=1`.
```bash
python -m streamlit run app.py
python -m streamlit run homes_page.py --server.port 8502
```
Run each line in its own terminal. The second one is the buyer page that the "View all" link opens. With `DEMO_MODE=1`, it shows three sample homes when opened without a link. Once it is online, set `HOMES_PAGE_URL` to its address.

Emails to try:
* **Priya Patel:** the AI gets a price wrong, then fixes it.
* **Omar Haddad:** the AI cannot fix the price, so you must.
* **Dan Brooks:** a complaint, so the AI writes nothing.

The AI replies in demo mode are scripted samples. The fact check is real. Demo mode always uses the homes in `listings.json`.

### Use live Gemini
1. Create a `.env` file in the project folder with your Gemini API key (it is git-ignored):
   ```text
   GEMINI_API_KEY=your-key-here
   ```
2. Start the app as above, or run one email from the command line:
   ```bash
   python run_pipeline.py
   ```
   To use a different email, pass its file: `python run_pipeline.py my_lead.json`. It counts as a real client's email, so it only goes to private models. Add `--synthetic` if you made it up.

### Choose the AI models
Models are listed in `model_router.py`. Sorting, triage, matching and guardrails use the cheap list. Drafting uses the strong list. If a model fails, the next one is tried.

| Setting in `.env` | What it does |
|---|---|
| `GEMINI_API_KEY` | Uses Gemini directly |
| `GEMINI_PAID_TIER=1` | Says your Gemini key has billing on, so it may see real emails |
| `OPENROUTER_API_KEY` | Uses OpenRouter. `OPENAI_API_KEY` is never used |
| `OLLAMA_BASE_URL=http://localhost:11434` | Uses a local model first for the cheap agents |
| `MODELS_SORTER`, `MODELS_TRIAGE`, `MODELS_MATCHER`, `MODELS_DRAFTING`, `MODELS_GUARDRAILS` | Replaces the model list for one agent |

**Privacy rule:** Google can review prompts sent to free Gemini keys. Real emails therefore skip free models, and OpenRouter is told to use only providers that do not collect data. If no private model is set up, the run stops.

**Cost:** each run logs its tokens, cost in NZ dollars and time. Prices are in US dollars, so set `USD_TO_NZD` in `.env` to change the exchange rate (default 1.87). OpenRouter reports its real cost. Gemini cost is an estimate at the paid price, even on a free key, and local models cost 0. The cost is blank if any reply has no known price, such as a Gemini model missing from `GEMINI_PRICES`. The average above the approval queue skips demo runs and runs with no cost.

### Store listings and runs in Google Sheets
1. In Google Cloud, create a project and turn on the **Google Sheets API**.
2. Create a service account, then create a JSON key for it. Save the key in this folder as `service_account.json` (it is git-ignored).
3. Create a blank Google Sheet. Share it with the service account's email as an **Editor**. Keep general access on **Restricted**.
4. Add to `.env` (the sheet ID is the part of its address between `/d/` and `/edit`):
   ```text
   GOOGLE_SHEET_ID=your-sheet-id
   GOOGLE_SERVICE_ACCOUNT_FILE=service_account.json
   ```
5. Create the tabs and copy in the sample listings:
   ```bash
   python sheets_store.py
   ```

Run this command again after an update. It adds any new columns and keeps your rows.

Both pages then read homes from the `Properties` tab, and changes show within about a minute. The admin page also shows the approval queue, with every run from the `Agent_Runs` tab. In the `Properties` tab, separate highlights with `;`. Do not move or rename columns.

---

## ☁️ Deployment

Use a host that keeps a Python process running, such as Render or Railway. Create two services from this repo:

| Service | Start command |
|---|---|
| Admin page | `streamlit run app.py --server.port $PORT --server.address 0.0.0.0` |
| Buyer page | `streamlit run homes_page.py --server.port $PORT --server.address 0.0.0.0` |

* **Both services:** set `GOOGLE_SHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON` (the whole key file, pasted as one value).
* **Admin page only:** set `ADMIN_PASSWORD`, `HOMES_PAGE_URL`, and the AI settings. On Render and Railway the page stays closed until a password is set.
* **Disk:** files in `outputs/` can be lost on a restart. The Google Sheet is the lasting record.

---

## 🧪 Testing

Unit tests, with no API key needed:
```bash
python -m unittest -v
```

Live test, which sends 20 made-up emails through Gemini and scores the results. It needs a Gemini key, uses your API quota, and does not test the other models:
```bash
python live_test.py
```
It reports how many emails were sorted correctly, how many wrongly got an AI draft, and how many drafts passed the fact check.
