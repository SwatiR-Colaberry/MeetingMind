# MCP Server Documentation: Stress Test Review App

*Server name:* `stress-test-review-app` · *Version:* 0.4.0 · *Source:* `backend/app/mcp/` · *Last checked against the code:* 2026-11-24

---

## 1. Introduction

The **Model Context Protocol (MCP)** is an open standard that lets an AI client (Claude Code, Claude Desktop or another MCP host) connect to outside systems in one consistent way. An MCP server can offer three kinds of things:

| Kind | Who decides to use it | What it is for |
|---|---|---|
| **Resources** | The application or the user | Read-only data the model can load as context |
| **Tools** | The model | Actions the model can call, with typed inputs and outputs |
| **Prompts** | The user | Ready-made, reusable instructions (templates) |

The Stress Test Review App reviews students' Stress Test submissions from Basecamp. Reviewers get AI-drafted feedback, and a human approves it before anything is posted. The app's MCP server lets an AI assistant see the **state of the review work** (which review requests have come in, how far each one has got, and what is newest in Basecamp) without opening the database, reading the queue files by hand or seeing any student data.

### Design principles

The server follows the project's own rules:

- **Read-only.** No resource or tool writes to Basecamp, SQL Server or the Review Queue. The running app is the only process that changes the queue.
- **No student data.** Results hold only ids, dates, statuses and counts, never names, links, comment text or titles (owner choice, 2026-10-21). An MCP client can therefore load these results into its session safely.
- **Human approval stays in the app.** Finalizing and posting a review needs human approval (REQ-007, REQ-011). The MCP server does not offer a way around that.
- **Failure-first.** Every call that goes outside the server has a timeout and a limit on retries. If one fails, the tool falls back to another source and says why.
- **Typed contracts.** Every input and output is a Pydantic model, so malformed requests are rejected before anything is read.

---

## 2. Architecture

```mermaid
flowchart LR
    Client["MCP client<br/>(Claude Code)"] -- "stdio (JSON-RPC)" --> Server["server.py<br/>MCPServer 'stress-test-review-app'"]
    Server --> R["Resource<br/>basecamp://submissions"]
    Server --> T1["Tool<br/>search_submissions"]
    Server --> T2["Tool<br/>latest_basecamp_submissions"]
    Server --> T3["Tool (stub)<br/>finalize_review"]
    R --> Snap["submissions.py<br/>read_submissions()"]
    T1 --> Search["search.py<br/>search()"]
    Search --> Snap
    Snap --> Queue[("Review Queue<br/>data/review_queue/queue.jsonl")]
    T2 --> Latest["latest.py<br/>latest_submissions()"]
    Latest -- "read-only GET, 2 attempts" --> BC[("Basecamp API")]
    Latest -. "fallback" .-> Snap
```

### Modules

| File | Responsibility |
|---|---|
| `server.py` | Creates the `MCPServer`, registers the resource and tools, and builds the Basecamp client from the environment |
| `submissions.py` | Reads the Review Queue file and turns each item into a `SubmissionSummary` with sensitive fields removed |
| `search.py` | The `SubmissionQuery` / `SearchResult` contract and the filtering logic |
| `latest.py` | Reads the newest review requests from Basecamp, detects the `##Critique##` marker, and falls back to the queue on failure |
| `test_*.py` | Tests for each module, using fakes only (they never call the real Basecamp) |

### Transport and registration

The server uses the **stdio** transport. Claude Code starts it from `.mcp.json` at the repo root:

```json
{
  "mcpServers": {
    "stress-test-review-app": {
      "command": ".venv/bin/python3",
      "args": ["-m", "app.mcp.server"],
      "env": { "PYTHONPATH": "backend" }
    }
  }
}
```

For a local smoke test, run:

```bash
PYTHONPATH=backend .venv/bin/python3 -m app.mcp.server
```

### Configuration

| Variable | Used for | Default |
|---|---|---|
| `REVIEW_QUEUE_DIR` | Where the Review Queue file lives | The app's default queue folder |
| `BASECAMP_*` | Basecamp API access for `latest_basecamp_submissions` | Read from the environment, then from the repo's `.env` |
| `MCP_ENV_FILE` | Use a different env file, or `""` for none (tests set it so they never reach Basecamp) | `<repo>/.env` |

Values from the process environment take priority over `.env`. The server never changes `os.environ`.

---

## 3. Resources

### What resources are and why they matter

A resource is **data the client can read**, identified by a URI. It works like a file or a GET endpoint: it has no side effects, and the client chooses when to load it. Resources give an assistant background context (for example, "what is in the queue right now?") without it needing to decide to call a tool.

For this project, a resource is the safest way to show the queue. It is read-only by definition, and the client can attach it to a conversation as background information.

### `basecamp://submissions`

| Property | Value |
|---|---|
| Name | `basecamp_submissions` |
| Title | Basecamp Stress Test review requests |
| MIME type | `application/json` |
| Source | Local Review Queue file (read fresh on every call, never written) |
| External calls | None (no Basecamp, no SQL Server) |

**Returns** a `SubmissionsSnapshot`:

| Field | Type | Meaning |
|---|---|---|
| `source` | string | Always `"review_queue"` |
| `total` | int | Number of review requests in the queue |
| `by_status` | object | Count per status |
| `submissions[]` | list | One `SubmissionSummary` per request |

Each `SubmissionSummary` has `review_id`, `comment_id`, `message_id`, `project_id`, `status` and `created_at`.

`status` is one of `Pending`, `In Review`, `Feedback Generated` or `Completed`.

**Fields left out on purpose:** the queue item also stores the student's name, the Basecamp link and a marker note. The resource drops all three.

**Example response** (made-up ids):

```json
{
  "source": "review_queue",
  "total": 3,
  "by_status": { "Pending": 1, "Feedback Generated": 1, "Completed": 1 },
  "submissions": [
    { "review_id": "rv-0001", "comment_id": 111111, "message_id": 222222,
      "project_id": 333333, "status": "Pending", "created_at": "2026-11-20T09:15:00Z" }
  ]
}
```

**When it fails:** a missing queue file counts as an empty queue. An unreadable or damaged file raises `QueueStoreError` naming the bad line. The resource never returns a partial list.

**Example use:** a team lead asks the assistant, *"How many Stress Test reviews are still pending?"* The assistant reads `basecamp://submissions` and answers from `by_status`.

---

## 4. Tools

### What tools are and why they matter

A tool is a **function the model can choose to call**. It has a name, a description and a JSON schema for its input. Tools let the assistant ask a specific question ("show me pending ST2 requests from this project") and get structured JSON back.

Every tool here has **annotations** that tell the client how it behaves:

- `readOnlyHint`: the tool changes nothing.
- `idempotentHint`: calling it twice gives the same result.
- `openWorldHint`: whether the tool reaches an outside system.

### 4.1 `search_submissions`

Filters the same Review Queue snapshot that the resource returns.

| Property | Value |
|---|---|
| Annotations | `readOnlyHint=true`, `idempotentHint=true`, `openWorldHint=false` |
| Input | `SubmissionQuery` (unknown fields are rejected) |
| Output | `SearchResult` |
| Order | Newest first, so `limit` keeps the most recent requests |

**Input fields.** All are optional, and every filter that is set must match.

| Field | Rule |
|---|---|
| `status` | One of the four review statuses |
| `project_id`, `message_id`, `comment_id` | Integers greater than 0 |
| `created_after` | ISO-8601 date. A date without a time zone is treated as UTC |
| `limit` | 1–200, default 50 |

**Output:** `query` (repeated back), `total_matching`, `returned` and `submissions[]`.

**Example call:**

```json
{ "query": { "status": "Pending", "project_id": 333333, "created_after": "2026-11-01", "limit": 10 } }
```

**Example use:** before a review session, a reviewer asks *"Which requests in the current cohort's project are still pending since 1 November?"* The assistant calls `search_submissions` and lists the review ids, oldest-waiting first if asked.

**Input that is rejected:** an unknown status, an id of 0 or less, a `limit` outside 1–200, a date that is not ISO-8601, or an unknown field. These fail validation before the queue is read.

### 4.2 `latest_basecamp_submissions`

Reads the **newest review requests directly from Basecamp**. A review request is a comment containing `##Critique##` or `##Please Critique##`. The tool matches each one to the app's own review id and status.

| Property | Value |
|---|---|
| Annotations | `readOnlyHint=true`, `idempotentHint=true`, `openWorldHint=true` |
| Input | `LatestQuery`: `project_id` (optional), `stress_test` (optional, e.g. `ST2`, must be listed in the rules `registry.json`), `limit` 1–3 (default 3) |
| Output | `LatestResult` |
| Basecamp call | `GET /projects/recordings.json?type=Comment&sort=created_at&direction=desc`, read one page at a time |
| Cost cap | At most 5 pages (10 when filtering by Stress Test), at most 2 attempts per request, `Retry-After` capped at 5 s |

**How it works:**

1. It reads the account's newest comments, newest first.
2. It checks each comment's HTML **in memory** with the app's marker detector (`classify_critique_marker`).
3. It works out the Stress Test (ST0–ST5) from the thread title **in memory** (`identify_stress_test`). The title itself is never returned.
4. It stops after 3 requests, when a page comes back empty, or when it reaches the page cap.
5. It adds the app's `review_id` and `review_status` when the queue already has the request.

**Output fields:** `source` (`basecamp`, `review_queue` or `none`), `fallback_reason`, `queue_error`, `pages_read`, `returned`, and `submissions[]`. Each submission has `comment_id`, `message_id`, `project_id`, `created_at`, `marker` (`standard` or `nonstandard`), `stress_test`, `review_id` and `review_status`.

**Graceful fallback:**

| Situation | Result |
|---|---|
| Basecamp works | `source: "basecamp"` |
| Basecamp not configured, auth refused, rate limited, down, too slow, or an unexpected response shape | `source: "review_queue"`, plus `fallback_reason` (the error class). The newest items come from the local queue |
| The queue cannot be read either | `source: "none"`, empty list, with both reasons named |

No exception reaches the MCP client. An expired token appears as `BasecampAuthError`; the fix is in `directives/basecamp-connection-setup.md`.

**Example call and response** (made-up ids):

```json
{ "query": { "stress_test": "ST2", "limit": 3 } }
```

```json
{
  "source": "basecamp", "fallback_reason": null, "pages_read": 2, "returned": 1,
  "submissions": [
    { "comment_id": 444444, "message_id": 555555, "project_id": 333333,
      "created_at": "2026-11-23T14:02:00Z", "marker": "standard", "stress_test": "ST2",
      "review_id": null, "review_status": null }
  ]
}
```

A `review_id` of `null` means **the request is in Basecamp but the app has not taken it in yet**. This is a useful early warning that intake is behind.

**Example use:** *"Has anyone posted a new ST2 request that our queue hasn't picked up?"* The assistant calls the tool with `stress_test: "ST2"` and points out any row whose `review_id` is `null`.

**Known limitation:** if a reviewer's own comment quotes `##Critique##`, it counts as a request here, because intake's author checks are not repeated. The result is only a pointer. The app's intake remains the source of truth.

### 4.3 `finalize_review` (stub)

This tool is deliberately **not implemented**. Every call returns:

```json
{ "status": "not_implemented", "review_id": "rv-0001",
  "reason": "Stub only. Finalize reviews in the app, where human approval is required." }
```

**Why it exists:** it gives the place a future write action would go a clear name, and it states the rule that finalizing a review needs a human. Reviews are approved and posted only in the app's review screen, behind human approval (REQ-007, REQ-011). If the tool were ever implemented, the change would cross a governance boundary and would need DRI review first.

---

## 5. Prompts

### What prompts are and why they matter

An MCP prompt is a **named, reusable instruction template** that the user chooses on purpose. Claude Code shows prompts as slash commands. A prompt can take arguments and include resources, so the same checked wording is used every time instead of each person typing their own version.

### Current status

**The server does not register any prompts yet** (version 0.4.0). This section describes how prompts would fit the project. Each one below is a proposal, not an existing feature.

### Proposed prompts

| Prompt | Arguments | What it would do | Data it would use |
|---|---|---|---|
| `queue_status_report` | none | Writes a short status summary: totals by status, the oldest pending request, and any request that has waited more than N days | `basecamp://submissions` |
| `intake_gap_check` | `stress_test` (optional) | Compares the newest Basecamp requests with the queue and lists any that have not been taken in | `latest_basecamp_submissions` |
| `reviewer_session_brief` | `project_id`, `status` | Prepares a list of what to review next, for one cohort | `search_submissions` |

Example of how `queue_status_report` could be registered, in the same style as the existing code:

```python
@mcp_server.prompt(
    name="queue_status_report",
    description="Summarize the Stress Test Review Queue: counts by status and the oldest pending request.",
)
def queue_status_report() -> str:
    return (
        "Read the basecamp://submissions resource. Report the total, the count per status, "
        "and the review_id and age of the oldest Pending request. Use ids only; do not ask for names."
    )
```

**Rules for adding prompts:** a prompt must only use the read-only resources and tools above. It must not ask for student names or text. It ships with a test, like every other module, and gets a `PROGRESS.md` entry.

---

## 6. Testing and quality

- Each module has its own test file (`test_server.py`, `test_submissions.py`, `test_search.py`, `test_latest.py`).
- The tests check: the happy path, rejected input, the Basecamp fallback paths (not configured, auth error, rate limit, timeout, unexpected response shape), page caps, and that no names or links appear in any MCP output.
- The tests use a fake Basecamp client and set `MCP_ENV_FILE=""`, so they never reach the real service.
- Run them with:

```bash
.venv/bin/python -m pytest backend/app/mcp -q
```

---

## 7. Conclusion

MCP gives the Stress Test Review App one standard, controlled way for an AI assistant to understand the state of the review work:

- **Safe visibility.** Assistants can answer questions about the queue and intake without seeing any student data, because the server returns only ids, dates and statuses.
- **Live insight with a safety net.** `latest_basecamp_submissions` checks Basecamp directly to spot requests that intake has missed. If Basecamp is unavailable, it falls back to the local queue and says so instead of failing.
- **Human approval protected.** No tool can approve, change or post a review. Those actions stay in the app, behind human approval.
- **Reliable contracts.** Pydantic schemas, read-only and idempotent annotations, and capped retries make tool calls predictable and cheap.
- **Room to grow.** New read-only tools, and the proposed prompts, can be added without changing the app's main logic, because the server is a thin layer over modules the app already uses.

In short, MCP turns the app's Review Queue and Basecamp intake into context an AI assistant can query safely, while keeping the project's rules (read-only data, no sensitive data and human approval) built into the server.
