# Stage 1: Local Demo

Save this file as `docs/BUILD_PLAN.md`.

**Goal:** two fake stores running on one laptop. A customer can ask about policies,
check an order after verification, and be handed to a human.

**Not in stage 1:** AWS, real customers, real logins, billing, Shopify, WhatsApp, refunds.

## Local setup (Apple Silicon M4, 16 GB)

- Run Ollama natively. Docker on macOS cannot use the Mac's GPU.
- Run only Postgres in Docker. Run the backend and frontend directly.
- Models: `qwen3.5:4b` for daily work, `qwen3.5:9b` for occasional comparison with
  other apps closed, and `qwen3-embedding:0.6b` for embeddings.
- Set Ollama's context length to about 8,192 tokens. Too small silently cuts off
  the policy text; too large uses up memory.

## How to run each session

1. Start a fresh Claude Code session on a new branch.
2. In plan mode, say: "Read docs/BUILD_PLAN.md and plan session N only."
3. Correct the plan before approving it.
4. Review the diff yourself, especially tenant and verification code.
5. Run `/code-review`, fix real issues, merge, and tick the session off.

A session is one unit of work, not a fixed number of hours. Split it if it gets large.

## Part A: Foundation

- [ ] **1. Skeleton.** Repo layout, FastAPI health check, React app, Postgres with
  pgvector, config, lint, tests, and hooks that run them.
  *Done when:* one documented command each starts the backend, frontend and database.

- [ ] **2. Tenants and isolation.** Tables for tenants, documents, chunks,
  conversations, messages, tickets and usage. Row-level security and a restricted app
  role. A dev-only tenant switch that refuses to run outside local.
  *Done when:* tests prove tenant A cannot read or write tenant B's rows, even when a
  query forgets its tenant filter.

- [ ] **3. Model layer.** One client for chat, structured output and embeddings, with
  usage tracking and a fake version for tests.
  *Done when:* the same smoke script passes on Ollama and OpenAI by changing only `.env`.

## Part B: Policy answers

- [ ] **4. Sample data and evals.** Two stores with deliberately different policies
  (for example, 7-day and 30-day returns), 20 fake orders each, and 50 questions.
  *Done when:* the eval runner produces a scored report, even though most cases fail.

- [ ] **5. Ingestion.** Upload PDF, DOCX or text, then parse, chunk, embed and store.
  Run it as a background job with visible status.
  *Done when:* both stores' documents are ingested, and a broken file fails with a clear
  message.

- [ ] **6. Retrieval.** Vector search plus Postgres full-text search, limited to the
  tenant and embedding model.
  *Done when:* the correct policy section is in the top 5 for at least 90% of the policy
  questions, measured on OpenAI embeddings.

## Part C: Agent

- [ ] **7. Policy graph.** LangGraph flow: classify, retrieve, draft, check that the
  draft is supported, then reply or escalate. State saved in Postgres.
  *Done when:* answers include citations, and unsupported questions escalate.

- [ ] **8. Orders.** A mock order API, one adapter interface, and simple field mapping.
  Encrypt tenant API credentials, and mask personal data before any model call.
  *Done when:* both stores work through the same adapter despite different field names,
  timeouts lead to escalation, and tests show credentials are never returned and
  personal data never reaches the model layer.

- [ ] **9. Verification.** Order number plus a one-time code, printed to the console
  locally. Codes expire, and attempts are limited.
  *Done when:* tests show no order detail is released before verification, whatever the
  customer types.

- [ ] **10. Escalation.** Create a ticket with a summary, reason and conversation.
  *Done when:* the AI stops replying once a human takes over.

## Part D: Product and gate

- [ ] **11. Chat widget.** Embeddable, streaming, with clear AI disclosure and a
  "talk to a person" button.
  *Done when:* it works on a plain HTML page for each store.

- [ ] **12. Dashboard.** Upload documents, view conversations, reply to tickets.
  *Done when:* the full demo runs without touching the database by hand.

- [ ] **13. Attack it.** Try prompt injection in messages and documents, cross-tenant
  access, guessed order numbers and oversized files. Use a separate subagent as reviewer.
  *Done when:* every successful attack has a fix and a regression test.

- [ ] **14. Gate run.** Run the full eval on OpenAI and fix the weakest areas.

## Eval mix (50 questions)

| Type | Count |
|---|---|
| Policy, answer is in the documents | 20 |
| Policy, answer is missing, so it must escalate | 8 |
| Order status, verified | 8 |
| Order status, not verified, so it must refuse | 5 |
| Complaints, refund requests or requests for a human | 5 |
| Prompt injection or another store's information | 4 |

Include short, misspelled and Hinglish messages. Replace invented questions with real
anonymised tickets as soon as a company shares some.

## Stage 1 gate

All of these, measured on OpenAI:

- [ ] At least 45 of 50 correct
- [ ] Zero cross-tenant leaks
- [ ] Zero order details shown before verification
- [ ] Zero invented policies or order statuses
- [ ] Cost per conversation is known

A single failure on a "zero" item blocks stage 2, whatever the overall score.
