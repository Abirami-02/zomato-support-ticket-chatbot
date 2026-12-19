"""
Zomato customer-ticket chatbot using the Groq API.

Reads zomato_customer_tickets.csv, sends each ticket to Groq, and writes a
results CSV with the reply, finish reason, token usage, cost, latency and
status for every ticket.

Setup:
    pip install requests pandas python-dotenv
    # .env file (next to this script):
    #   GROQ_API_KEY=your_secret_key
    #   GROQ_MODEL=openai/gpt-oss-20b      (optional; auto-detected if omitted)
    # .gitignore must contain:  .env

Run:
    python zomato_chatbot.py --limit 3     # quick test on 3 tickets
    python zomato_chatbot.py               # all 120 tickets
"""

import argparse
import os
import random
import sys
import time

import pandas as pd
import requests

try:  # optional: loads variables from a local .env file
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# ---------------------------------------------------------------- settings --
BASE_URL = "https://api.groq.com/openai/v1"
CHAT_URL = f"{BASE_URL}/chat/completions"
MODELS_URL = f"{BASE_URL}/models"

# Tried in this order when GROQ_MODEL is not set (first one your key can use wins).
PREFERRED_MODELS = [
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]

# USD per 1M tokens: (input, output). Check console.groq.com/docs/models / groq.com/pricing.
# Override with PRICE_INPUT_PER_M and PRICE_OUTPUT_PER_M in .env if they change.
PRICES = {
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
}

# gpt-oss models "think" first, and those thinking tokens count against the limit,
# so this is larger than the visible reply needs.
MAX_TOKENS = 500
MAX_RETRIES = 5            # retry limit per ticket
MAX_WAIT_SECONDS = 60      # never sleep longer than this between retries
TIMEOUT_SECONDS = 30
RETRYABLE = {429, 500, 502, 503, 504}   # temporary problems -> worth retrying
FATAL = {401, 403, 404}                 # key/model problem -> every ticket would fail

MAX_WORDS = 25

# Edit the refund rules below to match your task's policy.
SYSTEM_PROMPT = """You are a warm Zomato support agent. Answer the complaint in ONE creative, \
polite sentence of at most 25 words: apologise, then give the resolution from this policy.
- Delivery 45+ minutes late: 25% refund
- Spilled, leaked, crushed or broken seal: 50% refund
- Cold, stale or burnt food, or ignored preference (e.g. no onions): 50% refund
- Missing item: that item is refunded
- Wrong or someone else's order: 100% refund
- Order not received or rider never arrived: 100% refund
- Charged twice or charged after cancellation: extra charge refunded in full
- Promo not applied: discount difference refunded
- Rude rider: apology, rider team notified, no refund
Rules: use the exact percentage, never ask questions, never invent order IDs or amounts, \
and vary your wording every time. Tone for this reply: {style}."""

STYLES = ["warm and caring", "cheerful and light", "calm and professional",
          "friendly and sincere", "brisk and apologetic", "gentle and reassuring"]


class FatalAPIError(Exception):
    """401/403/404: wrong key or unavailable model. Retrying or continuing is pointless."""


# ---------------------------------------------------------------- helpers ---
def get_api_key() -> str:
    key = os.getenv("GROQ_API_KEY") or os.getenv("LLM_API_KEY")
    if not key:
        raise ValueError("Missing API key. Set GROQ_API_KEY in your .env file.")
    return key


def mask(key: str) -> str:
    """Never print a full key."""
    return f"{key[:4]}...{key[-4:]}" if len(key) > 8 else "****"


def get_prices(model: str):
    env_in, env_out = os.getenv("PRICE_INPUT_PER_M"), os.getenv("PRICE_OUTPUT_PER_M")
    if env_in and env_out:
        return float(env_in), float(env_out)
    return PRICES.get(model)  # None if unknown


def compute_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Total cost = input cost + output cost (prices are per 1M tokens)."""
    prices = get_prices(model)
    if prices is None:
        return 0.0
    input_cost = prompt_tokens * prices[0] / 1_000_000
    output_cost = completion_tokens * prices[1] / 1_000_000
    return input_cost + output_cost


def backoff_seconds(attempt: int, retry_after) -> float:
    """Exponential backoff (1, 2, 4, 8 ...) + jitter; respect Retry-After."""
    wait = 2 ** (attempt - 1)
    try:
        if retry_after is not None:
            wait = max(wait, float(retry_after))
    except ValueError:
        pass
    return min(wait, MAX_WAIT_SECONDS) + random.uniform(0, 0.5)


def error_text(response) -> str:
    try:
        return str(response.json()["error"]["message"])[:200]
    except Exception:
        return response.text[:200]


def failure(status, attempts, error, latency_ms=None) -> dict:
    return {
        "reply": "", "word_count": 0, "finish_reason": "", "prompt_tokens": 0,
        "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0,
        "status_code": status, "attempts": attempts,
        "latency_ms": latency_ms, "error": error,
    }


# ------------------------------------------------------ model selection -----
def pick_model(api_key: str) -> str:
    """Ask Groq which models this key can use, then choose one."""
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        resp = requests.get(MODELS_URL, headers=headers, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        sys.exit(f"Could not reach Groq ({type(exc).__name__}). Check your internet connection.")
    if resp.status_code == 401:
        sys.exit("Groq rejected your API key (401). Create a new key at console.groq.com/keys.")
    if resp.status_code != 200:
        sys.exit(f"Could not list models: {resp.status_code} {error_text(resp)}")

    available = sorted(m["id"] for m in resp.json().get("data", []))
    chat_models = [m for m in available
                   if not any(x in m for x in ("whisper", "orpheus", "guard", "tts", "embed"))]

    wanted = os.getenv("GROQ_MODEL")
    if wanted:
        if wanted in available:
            return wanted
        sys.exit(f"Model '{wanted}' is not available to your key.\n"
                 f"Models you can use: {', '.join(chat_models)}")
    for model in PREFERRED_MODELS:
        if model in available:
            return model
    sys.exit("None of the preferred models are available.\n"
             f"Models you can use: {', '.join(chat_models)}\n"
             "Set GROQ_MODEL in .env to one of them.")


# -------------------------------------------------------------- API call ----
def ask_groq(ticket_text: str, api_key: str, model: str) -> dict:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT.format(style=random.choice(STYLES))},
            {"role": "user", "content": ticket_text},       # customer's complaint
        ],
        "max_completion_tokens": MAX_TOKENS,
        "temperature": 0.9,   # higher = more varied wording
    }
    if model.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = "low"   # less hidden thinking = cheaper, faster

    status, error = None, ""
    for attempt in range(1, MAX_RETRIES + 1):
        start = time.perf_counter()
        try:
            resp = requests.post(CHAT_URL, headers=headers, json=payload,
                                 timeout=TIMEOUT_SECONDS)
        except (requests.Timeout, requests.ConnectionError) as exc:
            status, error = None, type(exc).__name__   # network problem: retry
            if attempt < MAX_RETRIES:
                time.sleep(backoff_seconds(attempt, None))
            continue

        latency_ms = round((time.perf_counter() - start) * 1000)
        status = resp.status_code

        if status == 200:
            try:
                data = resp.json()
                choice = data["choices"][0]
                usage = data["usage"]
                pt, ct = usage["prompt_tokens"], usage["completion_tokens"]
                reply = (choice["message"].get("content") or "").strip()
                return {
                    "reply": reply,
                    "word_count": len(reply.split()),
                    "finish_reason": choice["finish_reason"],   # "length" = cut off
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": pt + ct,
                    "cost_usd": compute_cost(model, pt, ct),
                    "status_code": 200, "attempts": attempt,
                    "latency_ms": latency_ms, "error": "",
                }
            except (KeyError, IndexError, ValueError):
                return failure(200, attempt, "Unexpected response format", latency_ms)

        error = error_text(resp)
        if status in FATAL:
            raise FatalAPIError(f"{status}: {error}")     # stop the whole batch
        if status not in RETRYABLE:                       # e.g. 400: retrying won't help
            return failure(status, attempt, error, latency_ms)
        if attempt < MAX_RETRIES:                         # 429 / 5xx: wait, then retry
            time.sleep(backoff_seconds(attempt, resp.headers.get("retry-after")))

    return failure(status, MAX_RETRIES, f"Gave up after {MAX_RETRIES} attempts: {error}")


# ------------------------------------------------------------------ main ----
def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="zomato_customer_tickets.csv")
    parser.add_argument("--output", default="zomato_tickets_results.csv")
    parser.add_argument("--limit", type=int, default=None, help="only first N tickets")
    parser.add_argument("--delay", type=float, default=0.0,
                        help="seconds to pause between tickets (helps avoid 429s)")
    args = parser.parse_args()

    api_key = get_api_key()
    model = pick_model(api_key)
    print(f"Using key {mask(api_key)} | model {model}")
    if get_prices(model) is None:
        print("Note: no price known for this model, so cost_usd will be 0. "
              "Set PRICE_INPUT_PER_M and PRICE_OUTPUT_PER_M in .env.")

    tickets = pd.read_csv(args.input, usecols=["ticket_id", "user_message"])
    if args.limit:
        tickets = tickets.head(args.limit)

    rows = []
    try:
        for i, t in enumerate(tickets.itertuples(index=False), start=1):
            try:
                result = ask_groq(t.user_message, api_key, model)
            except FatalAPIError as exc:
                # record the ticket that hit the fatal error, then stop the batch
                rows.append({"ticket_id": t.ticket_id, "user_message": t.user_message,
                             **failure(int(str(exc)[:3]), 1, str(exc)[5:])})
                raise
            rows.append({"ticket_id": t.ticket_id, "user_message": t.user_message, **result})
            print(f"[{i}/{len(tickets)}] {t.ticket_id} -> {result['status_code']} "
                  f"({result['attempts']} attempt(s))")
            if args.delay:
                time.sleep(args.delay)
    except FatalAPIError as exc:
        print(f"\nStopped: {exc}\nFix the key/model problem and run again.")
    except KeyboardInterrupt:
        print("\nInterrupted: saving what was finished.")

    if not rows:
        sys.exit(1)

    out = pd.DataFrame(rows)
    out.to_csv(args.output, index=False)

    ok = out[out["status_code"] == 200]
    print("\n=========== SUMMARY ===========")
    print(f"Model             : {model}")
    print(f"Tickets processed : {len(out)}")
    print(f"Successful (200)  : {len(ok)}")
    print(f"Failed            : {len(out) - len(ok)}")
    print(f"Cut off (length)  : {(out['finish_reason'] == 'length').sum()}")
    print(f"Over {MAX_WORDS} words     : {(out['word_count'] > MAX_WORDS).sum()}")
    print(f"Unique replies    : {out.loc[out['status_code'] == 200, 'reply'].nunique()}")
    print(f"Empty replies     : {((out['status_code'] == 200) & (out['reply'].fillna('') == '')).sum()}")
    print(f"Prompt tokens     : {out['prompt_tokens'].sum()}")
    print(f"Completion tokens : {out['completion_tokens'].sum()}")
    print(f"Total cost (USD)  : ${out['cost_usd'].sum():.6f}")
    if len(ok):
        print(f"Avg latency       : {ok['latency_ms'].mean():.0f} ms")
    print(f"Saved to          : {args.output}")


if __name__ == "__main__":
    main()
