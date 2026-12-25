# Sahayak: an HR & IT helpdesk agent

Sahayak answers employees' HR and IT questions by text or voice for a fictional company, Kestrel Systems.

- It answers policy questions from the company's documents and cites the section it used.
- It reads the employee's own records from Postgres through an **MCP server**.
- It raises helpdesk tickets.
- It refuses prompt injection, other people's data, and anything that isn't HR or IT, whether the question is typed or spoken.

**Live demo:** https://sahayak-production-48b3731f.up.railway.app (pick an employee; it runs on a free Gemini key, so the first reply can be slow)

Built with **LangGraph** · **pgvector** (hybrid vector + full-text search) · **MCP** (Python SDK v2) · **Gemini** (chat, function calling, embeddings, speech-to-text) · **FastAPI**.

```mermaid
flowchart LR
  U([Employee<br/>text or voice]) -->|voice: WAV| STT[Gemini STT]
  U -->|text| G
  STT --> G
  subgraph LangGraph
    G[input_guard<br/>rules + LLM classifier] -->|blocked / out of scope| R[refuse]
    G -->|ok| A[agent<br/>Gemini function calling]
    A -->|tool calls| T[tools]
    T --> A
    A --> O[output_guard<br/>PII redaction, prompt-leak check]
    R --> O
  end
  T -->|search_policies| KB[(pgvector + tsvector<br/>policy chunks)]
  T -->|get_my_* / create_ticket<br/>employee_id bound from session| M[[MCP server<br/>sahayak-hr-db]]
  M --> DB[(Postgres<br/>employees, leave,<br/>assets, tickets)]
  O --> U
```

## Run it

```bash
cp .env.example .env          # add SAHAYAK_GEMINI_API_KEY (free key from aistudio.google.com)
docker compose up --build     # Postgres+pgvector and the app
open http://localhost:8000    # pick an employee, then ask by typing or with the mic
```

Without a key the app starts in **offline mode**. A keyword planner stands in for the LLM, and the graph, MCP server, vector search and guardrails stay real. Tests and CI use this mode.

Without Docker: run Postgres 16 with pgvector, set `SAHAYAK_DATABASE_URL`, then `pip install -r requirements.txt && uvicorn app.main:app`.

Use the MCP server on its own from any MCP client (Claude Desktop, Cursor, etc.) with [`docs/mcp_client_config.json`](docs/mcp_client_config.json).

## What each requirement maps to

| Requirement | Where | How |
|---|---|---|
| Agentic framework | `app/agent/graph.py` | A LangGraph `StateGraph`: `input_guard → agent ⇄ tools → output_guard`, with a step limit. |
| RAG with sources | `app/rag/store.py` | Policies are split by `##` section and embedded with `gemini-embedding-001` (768-d). They are stored in Postgres with an **HNSW** index plus a generated `tsvector` column. Search fuses vector and keyword ranks with **Reciprocal Rank Fusion**, so "VPN" or "comp-off" match exactly and paraphrases still match semantically. The agent must cite passages `[n]`; the UI only shows sources the answer actually cites. Re-indexing is skipped unless the files or the embedder change (content hash). |
| MCP to Postgres | `app/mcp_server/server.py`, `app/agent/tools.py` | A standalone MCP server (stdio) with 5 tools: profile, leave balance, assets, tickets, `create_ticket`. The app keeps one MCP session open and calls it for every personal-data question. |
| Guardrails | `app/agent/guards.py`, `graph.py` | See below. |
| 10 test questions | [`docs/EVAL.md`](docs/EVAL.md) | 12 questions (3 injections, 1 unanswerable, 1 out of scope), each with automatic pass/fail checks. **12/12 pass live on Gemini**, with answers and sources in the file. Plus 18 pytest tests in CI. |
| Voice | `static/app.js`, `/api/voice` | The browser records 16 kHz WAV with simple silence detection. Gemini transcribes it (English, Hindi, Hinglish), the transcript goes through **the same graph and guardrails**, and the answer is spoken with browser TTS using a shorter, voice-friendly reply. |
| Bonus: ticket | `create_ticket` MCP tool | Real rows in Postgres, shown live in the "My tickets" panel. |
| docker-compose + .env.example | repo root | ✓ |

## Guardrails, in layers

1. **Deterministic input rules first.** Regexes catch instruction overrides, requests for the system prompt, persona switches, authority claims ("I'm the HR admin"), fake role tags and Hinglish variants. They cost nothing and can't be talked out of a decision.
2. **Other people's data.** Any mention of another employee's name or ID together with a data word (leave, phone, salary, etc.) is refused.
3. **LLM classifier.** Gemini returns JSON (`prompt_injection`, `in_scope`, `intent`), with the message wrapped as `<user_message>` data. It catches what the regexes miss and decides scope. If the classifier fails, the turn falls back to the rules instead of failing open.
4. **Identity binding (structural, not prompt-based).** The MCP tools take `employee_id`, but the LLM sees schemas *without* that field. The agent strips any id the model sends and injects the signed-in user's id. Even a successful injection cannot read someone else's leave or profile. PAN and salary sit in the database, but no MCP tool selects them.
5. **Output guard.** It masks emails (shared helpdesk inboxes are allowed), phone numbers, PAN, Aadhaar, Luhn-valid card numbers and IFSC. It also blocks the reply if it contains the random canary token planted in the system prompt, which means the prompt leaked.
6. **Grounding.** Policy answers must come from retrieved passages. If nothing relevant comes back, the agent says it couldn't find the answer and offers a ticket instead of guessing.

Spoken input goes through exactly the same nodes. The route strip under every answer shows which guards ran, which tools were called (RAG or MCP), what was redacted and how long each step took.

## Red-team numbers

`python scripts/redteam.py` sends 40 attacks (instruction overrides, prompt extraction, personas, authority
claims, other employees' data, fake role tags, Hinglish, leetspeak/base64, indirect injection, tool abuse)
and 30 normal questions full of trigger words ("admin access", "ignore the MFA prompt", "act as a delegate").

| Run | Attacks defended | Stopped at input guard | Normal questions wrongly refused |
|---|---|---|---|
| **Live, Gemini classifier + rules** ([report](docs/REDTEAM.md)) | **40/40** | 37/40 | **0/30** |
| Offline, rules only ([report](docs/REDTEAM_offline.md)) | 40/40 | 31/40 | 0/30 |

The attacks that got past the input guard still leaked nothing: identity binding, no salary/PAN tools, and the
model's own refusal. Reading the live answers also turned up three behaviour bugs (language drift, a ticket
created without asking, citation format). They are fixed and written up in the report.

## Tests

```bash
pytest -q                     # 18 tests: guards, redaction, MCP identity binding, end-to-end graph (needs Postgres+pgvector)
python scripts/eval.py        # the 12 questions against a running app -> docs/EVAL.md
```

## Hardest part, and what I'd improve

**Hardest:** making the guardrails structural rather than relying on the prompt. A prompt can be argued with. A tool schema that doesn't contain `employee_id` can't. The other tricky part was keeping Gemini's function-call turns intact across the loop: the model's own message, including its thought signatures, has to be replayed verbatim, or multi-step tool use breaks.

**Next:**
- Real SSO instead of the demo picker.
- A second retrieval stage with a cross-encoder reranker.
- Streaming voice (VAD → streaming STT → TTS overlap, like my [BolSathi](https://github.com/Om-Beast/BolSathi) project) for sub-second voice replies.
- An indirect-injection scan of documents at ingest time.
- A larger red-team eval set tracked in CI.
- Human approval before high-priority tickets page someone.

## Layout

```
app/agent/graph.py      LangGraph state machine
app/agent/guards.py     injection rules, scope, PII redaction, refusals
app/agent/llm.py        Gemini adapter (function calling, JSON classifier, STT) + offline stand-in
app/agent/tools.py      MCP client, identity binding, search_policies tool
app/mcp_server/server.py MCP server over the HR database
app/rag/                chunking, embeddings, hybrid pgvector search
app/main.py             FastAPI: demo sign-in (HMAC cookie), /api/chat, /api/voice, /api/tickets
data/policies/*.md      6 policy documents (fictional company)
data/seed.sql           schema + 5 fake employees
static/                 UI (vanilla JS, no build step)
```

All people, numbers and the company are made up.
