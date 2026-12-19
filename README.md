# Zomato Support Ticket Chatbot

> A resilient, batch-processing LLM pipeline that reads customer complaints, calls the **Groq Chat Completions API**, and returns policy-compliant, one-sentence support replies, with per-ticket token, cost and latency tracking.

![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![API](https://img.shields.io/badge/LLM%20API-Groq-orange)
![Status](https://img.shields.io/badge/status-working%20prototype-green)

This project demonstrates the core engineering skills behind production LLM tooling: **secure credential handling, structured prompting, response parsing, cost accounting, and fault-tolerant API calls** (retry, exponential backoff, rate-limit handling).

> **Disclaimer:** This is an independent learning project. It is not affiliated with or endorsed by Zomato. The tickets in `zomato_customer_tickets.csv` are synthetic, and the refund policy in the system prompt is illustrative.

---

## Table of Contents

1. [Features](#features)
2. [How It Works](#how-it-works)
3. [Project Structure](#project-structure)
4. [Quick Start](#quick-start)
5. [Configuration](#configuration)
6. [Usage](#usage)
7. [Output Schema](#output-schema)
8. [Reliability: Retries, Rate Limits and Quota](#reliability-retries-rate-limits-and-quota)
9. [Security Practices](#security-practices)
10. [Sample Results](#sample-results)
11. [Key Learnings](#key-learnings)
12. [Limitations and Roadmap](#limitations-and-roadmap)

---

## Features

- **LLM calling over REST:** direct `requests` integration with Groq's OpenAI-compatible `/chat/completions` endpoint (no SDK dependency).
- **Role-structured prompts:** a `system` message carries persona, policy and rules; the `user` message carries the customer complaint.
- **Secure key management:** API key loaded from environment variables / `.env`, never hard-coded, never printed in full (masked as `gsk_...abcd`).
- **Automatic model selection:** queries `/models` to confirm which models your key can use and falls back through a preference list.
- **Fault tolerance:** retries on `429` and `5xx`, exponential backoff with jitter, honours the `Retry-After` header, and stops cleanly on fatal auth/model errors.
- **Cost and usage tracking:** reads `usage` from each response and computes per-ticket USD cost from per-million-token prices.
- **Output quality checks:** flags truncated replies (`finish_reason == "length"`), replies over the word limit, empty replies and duplicate replies.
- **Graceful shutdown:** partial results are saved on `Ctrl+C` or a fatal API error.

## How It Works

![Pipeline flow](zomato_groq_chatbot_flow.png)

1. **Read API key** from the environment (`.env`), never printed.
2. **Pick a model** by asking Groq which models the key is allowed to use.
3. **Take the next ticket** from the input CSV.
4. **Send the prompt** (system rules + customer message) to Groq.
5. **Check the status code:**
   - `200`: save the reply, tokens and cost.
   - `429` / `5xx`: wait (exponential backoff), then retry up to 5 times.
   - `401` / `403` / `404`: stop the batch and save the work completed so far.
6. **Write the results CSV** after the last ticket, followed by a run summary.

### Refund policy encoded in the system prompt

| Complaint type | Resolution |
|---|---|
| Delivery 45+ minutes late | 25% refund |
| Spilled / leaked / crushed / broken seal | 50% refund |
| Cold, stale or burnt food; ignored preference | 50% refund |
| Missing item | That item refunded |
| Wrong or someone else's order | 100% refund |
| Order not received / rider never arrived | 100% refund |
| Charged twice / charged after cancellation | Extra charge refunded in full |
| Promo not applied | Discount difference refunded |
| Rude rider | Apology, rider team notified, no refund |

The model is instructed to reply in **one sentence of at most 25 words**, use the exact percentage, never ask questions, never invent order IDs or amounts, and vary its wording. A randomly chosen tone (e.g. *warm and caring*, *brisk and apologetic*) is injected per request, and `temperature=0.9` is used to avoid repetitive replies.

## Project Structure

```
zomato-support-ticket-chatbot/
├── zomato_chatbot.py                 # Main pipeline (API calls, retries, cost tracking, CSV I/O)
├── zomato_customer_tickets.csv       # Input: 120 synthetic customer tickets
├── zomato_tickets_results.csv        # Output: replies + usage metrics from a sample run
├── zomato_groq_chatbot_flow.png      # Pipeline diagram
├── requirements.txt                  # Python dependencies
├── .env.example                      # Template for local secrets (safe to commit)
├── .gitignore                        # Excludes .env and other local files
└── README.md
```

## Quick Start

**Prerequisites:** Python 3.8+ and a free Groq API key from [console.groq.com/keys](https://console.groq.com/keys).

```bash
# 1. Clone
git clone https://github.com/Abirami-02/zomato-support-ticket-chatbot.git
cd zomato-support-ticket-chatbot

# 2. (Recommended) create a virtual environment
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Add your API key
cp .env.example .env            # Windows: copy .env.example .env
# then edit .env and set GROQ_API_KEY=your_key_here

# 5. Smoke-test on 3 tickets, then run everything
python zomato_chatbot.py --limit 3
python zomato_chatbot.py
```

## Configuration

All settings are read from environment variables (via `.env`):

| Variable | Required | Description |
|---|---|---|
| `GROQ_API_KEY` | Yes | Your Groq API key. `LLM_API_KEY` is accepted as an alias. |
| `GROQ_MODEL` | No | Force a specific model. If unset, the first available model from the preference list is used: `openai/gpt-oss-20b`, `openai/gpt-oss-120b`, `llama-3.3-70b-versatile`, `llama-3.1-8b-instant`. |
| `PRICE_INPUT_PER_M` | No | Override input price (USD per 1M tokens) if Groq pricing changes. |
| `PRICE_OUTPUT_PER_M` | No | Override output price (USD per 1M tokens). |

Tunable constants at the top of `zomato_chatbot.py`:

| Constant | Default | Purpose |
|---|---|---|
| `MAX_TOKENS` | `500` | Completion cap. Kept generous because reasoning models spend hidden "thinking" tokens against this limit. |
| `MAX_RETRIES` | `5` | Attempts per ticket before giving up. |
| `MAX_WAIT_SECONDS` | `60` | Upper bound on any single backoff sleep. |
| `TIMEOUT_SECONDS` | `30` | Per-request network timeout. |
| `MAX_WORDS` | `25` | Word limit used for quality reporting. |

## Usage

```bash
python zomato_chatbot.py [--input FILE] [--output FILE] [--limit N] [--delay SECONDS]
```

| Argument | Default | Description |
|---|---|---|
| `--input` | `zomato_customer_tickets.csv` | CSV with `ticket_id` and `user_message` columns. |
| `--output` | `zomato_tickets_results.csv` | Where results are written. |
| `--limit` | all | Process only the first N tickets (useful for cheap test runs). |
| `--delay` | `0.0` | Seconds to pause between tickets, to stay under rate limits proactively. |

**Example:** a paced run that is gentle on the rate limit:

```bash
python zomato_chatbot.py --delay 1.5
```

## Output Schema

Each row of the results CSV contains:

| Column | Description |
|---|---|
| `ticket_id`, `user_message` | Echoed from the input. |
| `reply` | Generated support response. |
| `word_count` | Words in the reply (checked against the 25-word limit). |
| `finish_reason` | `stop` = complete; `length` = truncated by the token cap. |
| `prompt_tokens`, `completion_tokens`, `total_tokens` | Parsed from the API `usage` object. |
| `cost_usd` | `prompt_tokens × input_price + completion_tokens × output_price` (per 1M tokens). |
| `status_code` | Final HTTP status for the ticket. |
| `attempts` | Number of tries it took (`>1` means a retry occurred). |
| `latency_ms` | Round-trip time of the successful request. |
| `error` | Error message if the ticket ultimately failed. |

A run summary is printed to the console: tickets processed, successes and failures, truncated replies, replies over the word limit, unique replies, empty replies, token totals, total cost and average latency.

## Reliability: Retries, Rate Limits and Quota

LLM APIs enforce **rate limits** (requests/tokens per minute) and **quota limits** (requests/tokens per day). A batch job that fires hundreds of calls will eventually hit them. This is how the pipeline handles it:

| Situation | HTTP status | Behaviour |
|---|---|---|
| Success | `200` | Parse `choices[0].message.content` and `usage`; record cost. |
| Rate-limited / quota exceeded | `429` | Wait and retry. Wait time is `max(2^(attempt-1), Retry-After)`, capped at 60s, plus 0-0.5s random jitter. |
| Server-side hiccup | `500, 502, 503, 504` | Same backoff strategy. |
| Network timeout / connection error | n/a | Treated as temporary and retried with backoff. |
| Bad request | `400` and others | Not retryable. The ticket is logged as failed and the batch moves on. |
| Invalid key / forbidden / unknown model | `401, 403, 404` | **Fatal.** Every remaining ticket would fail too, so the batch stops, saves finished work, and tells you to fix the key or model. |
| Malformed `200` body | `200` | Logged as `Unexpected response format` instead of crashing the pipeline. |

**Backoff schedule:** 1s, 2s, 4s, 8s (each capped at 60s, with jitter so parallel clients don't retry in lockstep).

**Steps to take when you exhaust a key's limit:**

1. **Read the error message.** Per-minute limits recover on their own, while daily quota needs waiting until reset or upgrading your plan.
2. **Slow down proactively** with `--delay` instead of relying on retries.
3. **Reduce token usage:** a tight system prompt, a low `MAX_TOKENS`, and `reasoning_effort="low"` for `gpt-oss` models (already enabled in this project).
4. **Test with `--limit`** before launching a full batch.
5. **Switch to a smaller or cheaper model** via `GROQ_MODEL`.
6. **Rotate the key** if it was ever exposed, and monitor usage in the Groq console.

## Security Practices

- Secrets live in `.env` (loaded by `python-dotenv`) or real environment variables, never in source code.
- `.env` is listed in `.gitignore`; only `.env.example` (with a placeholder) is committed.
- The key is **masked** whenever logged (`mask()` prints only the first and last 4 characters).
- Failed requests log the API's error message, not the request headers, so the `Authorization` header never reaches the console or the results file.

> **Before pushing to GitHub:** confirm `.env` is not tracked (`git status`), and if a real key was ever committed or shared, **revoke it and create a new one**. Deleting the file in a later commit does not remove it from git history.

## Sample Results

From a full run over all 120 tickets (`zomato_tickets_results.csv`):

| Metric | Value |
|---|---|
| Tickets processed | 120 |
| Successful (HTTP 200) | 120 (100%) |
| Replies truncated (`finish_reason = length`) | 0 |
| Unique replies | 120 / 120 |
| Replies over the 25-word limit | 6 (5%) |
| Tickets that needed at least one retry | 39 (32.5%) |
| Prompt / completion tokens | 33,675 / 6,576 |
| **Total cost** | **about $0.0045** |
| Average latency | about 1.6 s |

**Example replies**

| Customer complaint | Generated reply |
|---|---|
| Spilled food inside packaging bag | *Sorry about the spill, your order will receive a 50% refund right away!* |
| Paneer tikka missing from my order | *Sorry you didn't receive your paneer tikka; we've refunded that item right away.* |
| Delivery is 45 minutes late and still not here | *Sorry you're still waiting, please enjoy a 25% refund on your order while we work on faster deliveries.* |

The retry logic recovered every request that needed a second attempt, so no ticket ended in a failure.

## Key Learnings

1. **Secure keys:** Store keys in environment variables and `.env` files; never commit secrets to version control.
2. **Structure messages:** Separate prompts into `system`, `user` and `assistant` roles to control persona and context.
3. **Parse and recover:** Read text from `choices` and cost from `usage`; apply exponential backoff on HTTP 429.

**Practical value:** reliable, automated AI services without credential leaks or pipeline crashes.

Additional takeaways:

- Reasoning models consume hidden "thinking" tokens that count toward `max_completion_tokens`, so a cap that looks generous can still truncate a reply.
- Always check `finish_reason`. A `200` response with `length` is a silently truncated answer.
- Distinguish **retryable** errors (429, 5xx, timeouts) from **fatal** ones (401, 403, 404) and from **non-retryable** ones (400). Retrying the wrong class wastes quota.
- Prompt constraints (word limit, tone) are probabilistic, so measure compliance rather than assume it.

## Limitations and Roadmap

**Current limitations**

- Tickets are processed **sequentially**, so throughput is bounded by latency.
- The results file is written **at the end** (or on interrupt or fatal error), not incrementally, and runs cannot resume from a checkpoint.
- Word-limit compliance is reported but not enforced; 6 of 120 replies exceeded 25 words.
- No automated tests yet.
- The input CSV contains some extra columns (`prompt_tokens`, `status_code`, etc.) that are ignored; only `ticket_id` and `user_message` are read.

**Planned improvements**

- [ ] Incremental CSV writes and a `--resume` flag
- [ ] Automatic re-generation when a reply exceeds the word limit
- [ ] Concurrent requests with a token-bucket rate limiter
- [ ] Unit tests (mocked HTTP) for retry, backoff and cost logic
- [ ] Structured logging in place of `print`
- [ ] Ticket classification (category and priority) via JSON-mode output
- [ ] Simple Streamlit UI for trying a single complaint live

---

**Author:** [Abirami K] &middot; [LinkedIn](https://www.linkedin.com/in/abirami-kalaiselvan-k-049652258/)

