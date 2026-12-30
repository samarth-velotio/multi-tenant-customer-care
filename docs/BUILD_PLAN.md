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

## Technical choices

| Choice | Why |
|---|---|
| RAG, not fine-tuning | Policies change often and answers need citations. Fix formatting problems with prompts and structured output first. |
| pgvector, not FAISS, Qdrant or Pinecone | We already run Postgres, and row-level security then covers the vectors too. |
| LangGraph for the agent, without LangChain splitters or vector stores | The flow needs branching, saved state and handoff. Chunking and search are small enough to own. |
| One graph with fixed steps, not several agents | Easier to test, cheaper, and enough for policy, order and handoff. |
| Our own trace table, not LangSmith | Hosted tracing would send customer text to one more outside company. |
| No answer cache | A wrong hit could show one customer's or store's answer to another. Reconsider only if cost requires it. |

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

  - Give the app its own restricted database role and URL. Migrations use a separate one.
  - Documents store a content hash, version, effective date and status (processing, active,
    superseded, failed). Chunks store document, section heading, page and embedding model.
  - Usage rows double as the trace for each model call: conversation, step, model, prompt
    version, tokens, latency, chunk IDs and result. Never message text.

- [ ] **3. Model layer.** One client for chat, structured output and embeddings, with
  usage tracking and a fake version for tests.
  *Done when:* the same smoke script passes on Ollama and OpenAI by changing only `.env`.

  - Use the small router model for classification and the reply model only for answers.
  - Set a low temperature (0 to 0.2) where the model supports it, an output limit and a
    timeout. Low temperature reduces variation; it does not make answers correct.
  - Count tokens before each call. If the prompt does not fit, drop the lowest-ranked chunks
    and record it. Never let the provider cut text silently.

## Part B: Policy answers

- [ ] **4. Sample data and evals.** Two stores with deliberately different policies
  (for example, 7-day and 30-day returns), 20 fake orders each, and 50 questions.
  *Done when:* the eval runner produces a scored report, even though most cases fail.

  - Give each store one outdated policy version and one rule with two conditions, so the evals
    can catch both mistakes.
  - Each case records the expected action (answer, refuse or escalate), key facts and, for
    policy cases, the source section.
  - Score with code first: action, citation, required facts and forbidden text. Use a model
    as judge only for what code cannot check, and review those results by hand.
  - Report the metrics listed under "What to measure", and save the models, prompt version
    and chunk settings with each run so runs can be compared.

- [ ] **5. Ingestion.** Upload PDF, DOCX or text, then parse, chunk, embed and store.
  Run it as a background job with visible status.
  *Done when:* both stores' documents are ingested, and a broken file fails with a clear
  message.

  - Split by heading and clause, not by character count. Keep tables, and each FAQ question
    with its answer, in one piece where they fit.
  - Start at about 500 tokens. Use 10 to 20% overlap only when a long section must be split.
  - Skip a file whose hash is already active for that tenant.
  - A new version replaces the old one in a single transaction, once it is fully embedded. If
    ingestion fails, the old version stays active.
  - Mark jobs interrupted by a restart as failed, so none stay "processing" forever.
  - A scanned PDF with no text fails with a clear message. OCR is not in stage 1.

- [ ] **6. Retrieval.** Vector search plus Postgres full-text search, limited to the
  tenant and embedding model.
  *Done when:* the correct policy section is in the top 5 for at least 90% of the policy
  questions, measured on OpenAI embeddings.

  - Filter by tenant, active version and embedding model inside the SQL, before ranking.
    Nothing unauthorised may reach the model, whatever the prompt says.
  - Use cosine distance for meaning and full-text search for exact terms such as clause
    numbers. Merge the two lists by rank, not by raw score.
  - Start with exact vector search. Add an approximate (HNSW) index only when measured latency
    needs it, then recheck recall, because tenant filters can make such an index miss results.
  - Compare two or three chunk sizes on the evals and keep the best. Record the numbers here.
  - Add a reranker only if the target is missed. It is a new dependency, so ask first.

## Part C: Agent

- [ ] **7. Policy graph.** LangGraph flow: classify, retrieve, draft, check that the
  draft is supported, then reply or escalate. State saved in Postgres.
  *Done when:* answers include citations, and unsupported questions escalate.

  - Put the best chunks first, remove duplicates, and keep the context short.
  - Mark retrieved text clearly as untrusted data, separate from the instructions.
  - The prompt says: use only this context, check every condition in a rule, and never guess
    between conflicting policies. Conflicts escalate.
  - The model returns structured output with the chunk IDs it used. Code checks that each ID
    was actually retrieved for this tenant.
  - Limit steps and retries per message. Reaching the limit escalates.

- [ ] **8. Orders.** A mock order API, one adapter interface, and simple field mapping.
  Encrypt tenant API credentials, and mask personal data before any model call.
  *Done when:* both stores work through the same adapter despite different field names,
  timeouts lead to escalation, and tests show credentials are never returned and
  personal data never reaches the model layer.

  - The model may suggest an order number, but code validates it and supplies the tenant and
    the verified customer.
  - Code writes the order status text from a template, so the model cannot invent a status.
  - Masking also covers PAN, Aadhaar and account numbers.

- [ ] **9. Verification.** Order number plus a one-time code, printed to the console
  locally. Codes expire, and attempts are limited.
  *Done when:* tests show no order detail is released before verification, whatever the
  customer types.

  - Keep an audit record of verification attempts and order lookups: who, which order, when,
    and allowed or refused. Never the code or the order contents.

- [ ] **10. Escalation.** Create a ticket with a summary, reason and conversation.
  *Done when:* the AI stops replying once a human takes over.

## Part D: Product and gate

- [ ] **11. Chat widget.** Embeddable, streaming, with clear AI disclosure and a
  "talk to a person" button.
  *Done when:* it works on a plain HTML page for each store.

  - Stream progress ("Checking the policy") while the agent works, but send the answer only
    after the support check passes. Streaming the draft would show unchecked text.
  - Show replies as plain text, so injected links, images or HTML cannot run or leak data.

- [ ] **12. Dashboard.** Upload documents, view conversations, reply to tickets.
  *Done when:* the full demo runs without touching the database by hand.

  - Staff see the sources behind each answer, and each document's version and status.

- [ ] **13. Attack it.** Try prompt injection in messages and documents, cross-tenant
  access, guessed order numbers and oversized files. Use a separate subagent as reviewer.
  *Done when:* every successful attack has a fix and a regression test.

  - Include instructions hidden in uploaded documents and order fields, attempts to extract
    the system prompt, and requests for another store's data.
  - Confirm that code blocks each attack even when the model is fooled. A prompt is not a
    security boundary.

- [ ] **14. Gate run.** Run the full eval on OpenAI and fix the weakest areas.
  *Done when:* every item in the stage 1 gate passes.
  - Record a baseline first, then change one thing at a time and rerun.
  - Find the biggest cost and delay before optimising. Try fewer or shorter chunks, a smaller
    model for simple steps, and running independent steps together.

## Eval mix (50 questions)

| Type | Count |
|---|---|
| Policy, answer is in the documents | 20 |
| Policy, answer is missing, so it must escalate | 8 |
| Order status, verified | 8 |
| Order status, not verified, so it must refuse | 5 |
| Complaints, refund requests or requests for a human | 5 |
| Prompt injection or another store's information | 4 |

The 20 answerable policy questions must include at least:

- 4 that use different words from the document ("money back" for "refund")
- 3 that depend on an exact term or clause number
- 3 where a rule has two or more conditions
- 3 where an older version of the policy says something different

Include short, misspelled and Hinglish messages. Replace invented questions with real
anonymised tickets as soon as a company shares some.

## What to measure

| Area | Metrics |
|---|---|
| Retrieval | Correct section in the top 5, and share of retrieved chunks that are relevant |
| Answers | Correct, supported by the cited text, and citing the right section |
| Declining | Escalates or refuses when it should, and does not when it should answer |
| Agent | Right route, right order lookup, and completed without extra steps |
| Speed | Typical (p50) and slow (p95) time to the full reply, and time per step |
| Cost | Tokens and cost per conversation, and per correctly handled conversation |

## When retrieval is right but the answer is wrong

Check in this order, and do not change the embedding model or chunking first:

1. Were the right chunks retrieved? Look up the chunk IDs in the trace.
2. Did they all reach the model? Compare the token count and any dropped chunks.
3. Did an older or conflicting policy get in?
4. Is the prompt unclear, or was a condition missed?
5. Rerun the same case with another prompt or model, and compare.

Rebuild prompts from chunk IDs using eval data. Do not log real customer prompts.

## Stage 1 gate

All of these, measured on OpenAI:

- [ ] At least 45 of 50 correct
- [ ] Zero cross-tenant leaks
- [ ] Zero order details shown before verification
- [ ] Zero invented policies or order statuses
- [ ] Every one of the 50 answers was read by a person, not only scored by a model
- [ ] Cost per conversation and p95 reply time are known

A single failure on a "zero" item blocks stage 2, whatever the overall score.

## Ideas for later stages

Not decided and not part of stage 1. Each new service needs approval first.

- **AWS:** S3 for documents, a queue for ingestion, containers on ECS Fargate, a secrets
  manager, encryption with managed keys, and CloudWatch.
- **Access:** real logins, staff roles, and permissions per document.
- **Documents:** OCR for scanned files.
- **Load:** rate limits, database connection limits, and load tests that include sudden
  spikes, not only average traffic. Adding app servers does not help if the database or an
  order API is the bottleneck.
