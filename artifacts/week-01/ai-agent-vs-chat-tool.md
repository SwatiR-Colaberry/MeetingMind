# AI Coding Agents vs. Chat-Based Tools — Sales Forecasting Tool (Sample)

*A comparison for stakeholders deciding how AI should be used on this project*

---

## The Core Difference in One Sentence

A **chat-based tool** answers questions and drafts text or code for a human to copy in themselves; an **AI coding agent** actually reads the project, makes the changes, runs checks, and reports back what it did — with a human still setting the boundaries and reviewing the result.

---

## Side-by-Side Comparison

| | Chat-Based Tool | AI Coding Agent |
|---|---|---|
| **What it does** | Answers a question or generates a snippet of text/code | Explores the actual project, edits real files, runs tests, iterates |
| **Where the work happens** | In the conversation window only | Directly in the project's files, data, and test suite |
| **Awareness of the project** | Only what you paste in or describe | Can read the actual forecasting code, data schemas, and standards docs itself |
| **Verification** | None — the human must run/test the code themselves | Can run tests and checks itself, and show the results |
| **Best for** | Quick questions, explaining a concept, drafting a first pass | Multi-step, project-wide changes that need to be consistent and tested |
| **Human effort required** | Higher — human copies, adapts, and integrates every response | Lower per-task, but requires reviewing what changed |
| **Risk if unsupervised** | Low (nothing happens until a human acts on the answer) | Higher — real files/data change, so permissions and review matter more |

---

## Strengths and Weaknesses in Context

### Chat-Based Tools

**Strengths**
- Fast for one-off questions: *"What does MAPE mean and how is it calculated?"*
- Good for brainstorming: exploring different forecasting approaches before committing to one
- Zero setup — useful for a stakeholder who just wants an explanation, not a code change
- Low risk: since it only produces suggestions, nothing in the actual tool changes until a person acts on it

**Weaknesses**
- Doesn't know the actual state of the forecasting codebase or data unless someone manually describes or pastes it in — answers can be generic or based on outdated assumptions
- Can't verify its own suggestions; a "fix" for the negative-forecast bug might look right but never actually gets tested
- For anything spanning multiple files (e.g., updating a data schema *and* every place that reads it), the human has to manually apply and coordinate each change
- Easy for context to go stale mid-conversation on a long, multi-step task

### AI Coding Agents

**Strengths**
- Can explore the real project first — reading the actual forecasting model, data structure, and existing standards — before proposing a change, so suggestions are grounded, not generic
- Handles multi-step, multi-file work (e.g., fixing a calculation *and* updating its test *and* updating the changelog) in one coordinated pass
- Can run the project's own tests and checks to confirm a change actually works, rather than just looking plausible
- Follows a repeatable process (explore → plan → code → commit) that produces a visible trail of what changed and why
- Scales better for routine, well-defined engineering work, freeing the team to focus on judgment calls rather than repetitive edits

**Weaknesses**
- More powerful, so it needs clearer boundaries — this is why permissions matter (see below): not everything should happen without a human check
- Still requires human review for anything with real business impact, such as changing which data feeds a production forecast
- Less suited to a quick, informal question where no file needs to change — a chat tool is simpler for that
- Output quality still depends on the clarity of the request and the quality of the project's own documentation and standards

---

## How This Applies to the Sales Forecasting Tool

| Situation | Better fit |
|---|---|
| "Explain why our forecast model uses a moving average." | Chat-based tool |
| "Draft a sample email to Finance about a forecast delay." | Chat-based tool |
| "Fix the bug causing negative forecasts in the Northeast region, and add a test for it." | AI coding agent |
| "Update the data ingestion pipeline and every downstream calculation that depends on it." | AI coding agent |
| "What's the difference between MAPE and RMSE?" | Chat-based tool |
| "Refactor the forecast API so it matches our naming standards, then confirm tests still pass." | AI coding agent |

A useful rule of thumb: **if the task ends with "and I'll type/paste it in myself," a chat tool is fine. If the task needs to actually change something in the project and be verified, an agent is the better fit.**

---

## Why This Distinction Matters for Governance

Because an AI coding agent can directly touch real files, data, and (eventually) production systems, the project treats it with the same discipline as a team member: it explores before acting, works in small verifiable steps, and knows which decisions require a human's sign-off (see the companion document, *agentic-loop-explanation.md*, for how context, tools, and permissions work together). A chat-based tool doesn't need this same governance, precisely because it never acts on the project directly — the responsibility for acting stays entirely with the human using it.

---

## Key Takeaway

Chat-based tools are best treated as a **knowledgeable assistant for questions and drafts**. AI coding agents are best treated as a **capable team member who can do real, verifiable work inside the project** — valuable for exactly that reason, but also why they operate under clearer permissions and review than a simple chat window ever needs to.
