# Enterprise Prompt Library

A collection of ready-to-use prompts for common business tasks. Each prompt comes with a plain-language explanation of what it does, when to use it, a fill-in-the-blanks template, and a worked example.

---

## Contents

1. [How to Use This Library](#how-to-use-this-library)
2. [The Anatomy of a Good Prompt](#the-anatomy-of-a-good-prompt)
3. [Communication and Productivity](#communication-and-productivity)
   - 3.1 [Meeting Notes to Action Items](#31-meeting-notes-to-action-items)
   - 3.2 [Professional Email Drafter](#32-professional-email-drafter)
   - 3.3 [Executive Summary](#33-executive-summary)
4. [Sales and Marketing](#sales-and-marketing)
   - 4.1 [Personalized Sales Outreach](#41-personalized-sales-outreach)
   - 4.2 [Campaign Content Pack](#42-campaign-content-pack)
   - 4.3 [Competitor Comparison](#43-competitor-comparison)
5. [Customer Support](#customer-support)
   - 5.1 [Customer Reply Drafter](#51-customer-reply-drafter)
   - 5.2 [Feedback Theme Finder](#52-feedback-theme-finder)
6. [Human Resources](#human-resources)
   - 6.1 [Job Description Writer](#61-job-description-writer)
   - 6.2 [Structured Interview Questions](#62-structured-interview-questions)
   - 6.3 [Constructive Performance Feedback](#63-constructive-performance-feedback)
7. [Finance and Operations](#finance-and-operations)
   - 7.1 [Variance Explainer](#71-variance-explainer)
   - 7.2 [Process Documentation (SOP) Writer](#72-process-documentation-sop-writer)
8. [Project Management](#project-management)
   - 8.1 [Project Plan Starter](#81-project-plan-starter)
   - 8.2 [Risk Register Builder](#82-risk-register-builder)
   - 8.3 [Status Report](#83-status-report)
9. [Strategy and Leadership](#strategy-and-leadership)
   - 9.1 [Decision Memo](#91-decision-memo)
   - 9.2 [SWOT Analysis](#92-swot-analysis)
10. [Legal, Risk and Compliance](#legal-risk-and-compliance)
    - 10.1 [Plain-Language Policy Summary](#101-plain-language-policy-summary)
11. [IT and Data](#it-and-data)
    - 11.1 [Technical Explanation for Non-Technical Readers](#111-technical-explanation-for-non-technical-readers)
    - 11.2 [Data Insight Summary](#112-data-insight-summary)
12. [Refining Any Output](#refining-any-output)
13. [Responsible Use Checklist](#responsible-use-checklist)

---

## How to Use This Library

1. **Find the scenario** closest to your task in the contents above.
2. **Copy the template** from the grey box.
3. **Replace every `[BRACKETED]` placeholder** with your own details. The more specific you are, the better the result.
4. **Paste it into your approved AI assistant** and review the answer.
5. **Refine** using the follow-up prompts in [Refining Any Output](#refining-any-output).

> **Important:** The AI produces a *first draft*, not a final answer. You are responsible for checking facts, figures, tone and anything that will be sent outside your team.

---

## The Anatomy of a Good Prompt

Most prompts in this library follow the same five-part pattern. You can use it to write your own.

| Part | What it means | Example |
|---|---|---|
| **Role** | Who the AI should act as | "You are an experienced HR business partner." |
| **Task** | What you want done | "Write a job description." |
| **Context** | Background the AI cannot guess | "We are a 200-person logistics company hiring our first data analyst." |
| **Constraints** | Rules, length, tone, things to avoid | "Under 400 words. Inclusive language. No jargon." |
| **Format** | How the answer should look | "Use headings and bullet points." |

**Weak prompt:** "Write an email to a client."

**Strong prompt:** "You are an account manager. Write a short, friendly email to a client whose delivery is delayed by one week because of a supplier issue. Apologize once, give the new date, and offer a 10% discount on their next order. Keep it under 150 words."

---

## Communication and Productivity

### 3.1 Meeting Notes to Action Items

**Purpose:** Turns messy meeting notes or a transcript into a clean summary with clear owners and deadlines.

**When to use it:** Right after a meeting, when you need to send a recap and make sure nobody forgets what they agreed to do.

**Template:**

```text
You are an efficient executive assistant. Below are notes from a meeting about [MEETING TOPIC].

Produce:
1. A 3-sentence summary of what was discussed.
2. Key decisions made (bullet list).
3. Action items in a table with columns: Task | Owner | Due date.
   If an owner or date is not stated, write "TBD" — do not guess.
4. Open questions that still need an answer.

Meeting notes:
[PASTE NOTES OR TRANSCRIPT]
```

**Example:**

```text
You are an efficient executive assistant. Below are notes from a meeting about the Q3 product launch.

Produce:
1. A 3-sentence summary of what was discussed.
2. Key decisions made (bullet list).
3. Action items in a table with columns: Task | Owner | Due date.
   If an owner or date is not stated, write "TBD" — do not guess.
4. Open questions that still need an answer.

Meeting notes:
- launch date moving to Sept 15 (agreed)
- Priya to finalize pricing page by Aug 20
- Marcus worried about support staffing, needs numbers
- press release? nobody owns yet
- budget for paid ads approved at $40k
```

**Tip:** The instruction "do not guess" stops the AI from inventing owners or dates.

---

### 3.2 Professional Email Drafter

**Purpose:** Writes a clear, well-toned email from a few bullet points.

**When to use it:** When an email is sensitive (bad news, a request, a follow-up that has been ignored) or when you are short on time.

**Template:**

```text
Write a professional email.

From: [YOUR ROLE]
To: [RECIPIENT AND THEIR ROLE]
Goal of the email: [WHAT YOU WANT TO HAPPEN]
Key points to include:
- [POINT 1]
- [POINT 2]
- [POINT 3]
Tone: [e.g., warm, firm, apologetic, formal]
Length: under [NUMBER] words.

Give me a subject line and the email body. Then offer one alternative,
shorter version.
```

**Example:**

```text
Write a professional email.

From: Procurement manager
To: A vendor's account representative
Goal of the email: Get an overdue invoice correction sent by Friday
Key points to include:
- We reported the pricing error on invoice #4471 two weeks ago
- We cannot process payment until it is corrected
- We value the relationship and want to resolve this quickly
Tone: polite but firm
Length: under 150 words.

Give me a subject line and the email body. Then offer one alternative,
shorter version.
```

---

### 3.3 Executive Summary

**Purpose:** Condenses a long document into a short summary a busy leader can read in under two minutes.

**When to use it:** Before sharing a report, proposal or research paper with senior stakeholders.

**Template:**

```text
You are a senior business analyst writing for a [AUDIENCE, e.g., CEO / board / department head].

Summarize the document below in no more than [NUMBER] bullet points, covering:
- The main finding or recommendation
- Why it matters to the business (cost, revenue, risk, customers)
- What decision or action is needed, and by when

Avoid technical jargon. Put the most important point first.

Document:
[PASTE DOCUMENT]
```

**Example:**

```text
You are a senior business analyst writing for the CFO.

Summarize the document below in no more than 5 bullet points, covering:
- The main finding or recommendation
- Why it matters to the business (cost, revenue, risk, customers)
- What decision or action is needed, and by when

Avoid technical jargon. Put the most important point first.

Document:
[30-page cloud migration assessment pasted here]
```

---

## Sales and Marketing

### 4.1 Personalized Sales Outreach

**Purpose:** Writes a first-contact message tailored to a specific prospect, instead of a generic template.

**When to use it:** Prospecting new accounts by email or LinkedIn.

**Template:**

```text
You are a consultative B2B sales representative for [YOUR COMPANY], which sells [PRODUCT/SERVICE].

Write a short outreach message to [PROSPECT ROLE] at [PROSPECT COMPANY TYPE].
What I know about them: [RECENT NEWS, CHALLENGE OR GOAL]
The one problem we solve for companies like theirs: [VALUE PROPOSITION]
Proof point: [CUSTOMER RESULT OR STATISTIC]
Call to action: [e.g., 15-minute call next week]

Rules: under 120 words, no buzzwords, no exaggerated claims,
open with something about them (not about us).
Give me 2 versions with different opening lines.
```

**Example:**

```text
You are a consultative B2B sales representative for a workforce-scheduling software company.

Write a short outreach message to the VP of Operations at a regional hospital network.
What I know about them: They just announced two new clinics and are hiring 300 nurses.
The one problem we solve for companies like theirs: Reducing overtime costs caused by manual shift scheduling.
Proof point: A similar hospital group cut overtime spend by 18% in six months.
Call to action: A 15-minute call next week.

Rules: under 120 words, no buzzwords, no exaggerated claims,
open with something about them (not about us).
Give me 2 versions with different opening lines.
```

---

### 4.2 Campaign Content Pack

**Purpose:** Creates matching content for several channels from one campaign idea, so the message stays consistent.

**When to use it:** Launching a product, event or promotion across email, social media and the website.

**Template:**

```text
You are a marketing copywriter for [COMPANY / BRAND].

Campaign: [WHAT IS BEING PROMOTED]
Target audience: [WHO]
Key message: [ONE SENTENCE]
Brand voice: [e.g., confident and friendly / formal and expert]
Offer or call to action: [WHAT THE READER SHOULD DO]

Create:
1. An email subject line (3 options) and a 100-word email body
2. A LinkedIn post (under 150 words)
3. Two short posts for other social channels (under 40 words each)
4. A website banner headline and sub-headline

Keep claims factual; mark anything I need to verify with [CHECK].
```

**Example:**

```text
You are a marketing copywriter for a mid-sized accounting software brand.

Campaign: Free webinar, "Closing the Books in 3 Days"
Target audience: Finance controllers at companies with 50–500 employees
Key message: Month-end close can be faster without adding staff.
Brand voice: confident, practical, no hype
Offer or call to action: Register for the webinar on October 12

Create:
1. An email subject line (3 options) and a 100-word email body
2. A LinkedIn post (under 150 words)
3. Two short posts for other social channels (under 40 words each)
4. A website banner headline and sub-headline

Keep claims factual; mark anything I need to verify with [CHECK].
```

---

### 4.3 Competitor Comparison

**Purpose:** Organizes what you know about competitors into a side-by-side comparison.

**When to use it:** Preparing for a sales pitch, pricing review or strategy meeting.

**Template:**

```text
You are a market research analyst.

Using ONLY the information I provide below, build a comparison table of
[OUR PRODUCT] versus [COMPETITOR A] and [COMPETITOR B] across:
[CRITERIA, e.g., price, key features, target customer, support, strengths, weaknesses].

After the table, list:
- 3 areas where we are clearly stronger
- 3 areas where we are at risk
- Gaps in my information that I should research

Information:
[PASTE NOTES, WEBSITE EXCERPTS, REVIEWS]
```

**Example:** Replace the brackets with your product, two named competitors and criteria such as "monthly price per user, integrations, onboarding time, customer support hours", then paste your research notes underneath.

**Tip:** "Using ONLY the information I provide" keeps the AI from filling gaps with outdated or invented facts about competitors.

---

## Customer Support

### 5.1 Customer Reply Drafter

**Purpose:** Drafts an empathetic, accurate reply to a customer complaint or question.

**When to use it:** Handling tickets, especially frustrated customers or complicated issues.

**Template:**

```text
You are a senior customer support specialist at [COMPANY].

Customer message:
[PASTE MESSAGE — remove personal details such as account numbers]

What we can offer: [RESOLUTION, REFUND, WORKAROUND, TIMELINE]
What we cannot offer: [LIMITS]
Relevant policy: [SHORT POLICY TEXT]

Write a reply that:
- Acknowledges the customer's frustration in one sentence (no over-apologizing)
- Explains clearly what happens next
- Uses plain language and stays under 150 words
- Ends with a single, clear next step for the customer
```

**Example:**

```text
You are a senior customer support specialist at an online furniture retailer.

Customer message:
"My sofa arrived with a torn cushion. This is the second time I've had a
problem with your deliveries and I'm about ready to cancel everything."

What we can offer: A free replacement cushion shipped within 5 business days, or a 15% partial refund
What we cannot offer: A full refund without returning the sofa
Relevant policy: Damaged items reported within 14 days qualify for repair, replacement or partial refund.

Write a reply that:
- Acknowledges the customer's frustration in one sentence (no over-apologizing)
- Explains clearly what happens next
- Uses plain language and stays under 150 words
- Ends with a single, clear next step for the customer
```

---

### 5.2 Feedback Theme Finder

**Purpose:** Reads a batch of customer comments, surveys or reviews and groups them into clear themes.

**When to use it:** Monthly support reviews, product planning, or after a survey.

**Template:**

```text
You are a customer insights analyst.

Below are [NUMBER] pieces of customer feedback about [PRODUCT/SERVICE].

1. Group them into 5–8 themes. For each theme give: a short name,
   how many comments fit it, and one representative quote.
2. Label each theme as Positive, Negative or Mixed.
3. Recommend the top 3 improvements, ranked by how often the issue appears.

Feedback:
[PASTE FEEDBACK — anonymized]
```

**Example:** Paste 50–200 anonymized survey responses about your mobile app and set `[NUMBER]` to the actual count.

---

## Human Resources

### 6.1 Job Description Writer

**Purpose:** Produces a clear, inclusive job description from basic role details.

**When to use it:** Opening a new position or refreshing an outdated posting.

**Template:**

```text
You are an experienced talent acquisition partner.

Write a job description for: [JOB TITLE]
Team and reporting line: [TEAM, MANAGER ROLE]
Location / work model: [ONSITE / HYBRID / REMOTE]
Main responsibilities: [3–6 BULLETS]
Must-have skills: [LIST]
Nice-to-have skills: [LIST]
Salary range (if shared): [RANGE]

Use inclusive, gender-neutral language. Avoid unnecessary requirements
(e.g., years of experience that aren't essential). Keep it under 450 words,
with sections: About the role, What you'll do, What you'll bring, Nice to have.
```

**Example:**

```text
You are an experienced talent acquisition partner.

Write a job description for: Data Analyst
Team and reporting line: Finance team, reporting to the FP&A Manager
Location / work model: Hybrid, 2 days in office
Main responsibilities: build monthly revenue dashboards; support budgeting; answer ad-hoc data questions from department heads
Must-have skills: SQL, Excel, clear written communication
Nice-to-have skills: Power BI, Python
Salary range (if shared): $70,000–$85,000

Use inclusive, gender-neutral language. Avoid unnecessary requirements
(e.g., years of experience that aren't essential). Keep it under 450 words,
with sections: About the role, What you'll do, What you'll bring, Nice to have.
```

---

### 6.2 Structured Interview Questions

**Purpose:** Creates consistent interview questions with a simple scoring guide, so every candidate is assessed fairly.

**When to use it:** Before an interview panel, to agree on questions in advance.

**Template:**

```text
You are an HR specialist in structured interviewing.

Role: [JOB TITLE]
Competencies to assess: [e.g., problem-solving, stakeholder management, technical skill]

For each competency, write:
- 2 behavioral questions ("Tell me about a time...")
- What a strong answer includes (3 bullets)
- A warning sign in a weak answer (1 bullet)

Do not include questions about age, family, religion, health, nationality
or other protected characteristics.
```

**Example:** Role = "Project Coordinator"; competencies = "organization, communication under pressure, handling conflicting priorities".

---

### 6.3 Constructive Performance Feedback

**Purpose:** Helps managers turn rough observations into fair, specific and kind feedback.

**When to use it:** Preparing for performance reviews or difficult one-to-one conversations.

**Template:**

```text
You are a supportive and direct people manager.

Help me write feedback for a [ROLE] on my team.
What they do well: [SPECIFIC EXAMPLES]
What needs to improve: [SPECIFIC EXAMPLES AND IMPACT]
What I want to see next: [CLEAR EXPECTATION]

Use the Situation–Behavior–Impact structure. Be specific, avoid labels
about personality, and end with one or two agreed next steps.
Keep it under 250 words.
```

**Example:**

```text
You are a supportive and direct people manager.

Help me write feedback for a Marketing Specialist on my team.
What they do well: Creative campaign ideas; the spring email series had our best open rate this year.
What needs to improve: Three deadlines missed this quarter without warning, which delayed the design team.
What I want to see next: Flag risks to deadlines at least 2 days in advance.

Use the Situation–Behavior–Impact structure. Be specific, avoid labels
about personality, and end with one or two agreed next steps.
Keep it under 250 words.
```

**Tip:** Do not paste employee names or personal details into tools your company has not approved for HR data. Use a role title instead.

---

## Finance and Operations

### 7.1 Variance Explainer

**Purpose:** Explains, in plain words, why actual results differ from the budget or forecast.

**When to use it:** Month-end or quarter-end reporting, when you must explain numbers to non-finance colleagues.

**Template:**

```text
You are a financial planning and analysis (FP&A) analyst.

Here is a budget vs. actual table for [PERIOD]:
[PASTE TABLE]

Known reasons for changes: [NOTES FROM TEAMS]

1. Identify the 3 largest variances (amount and %).
2. For each, explain the likely cause in one or two plain sentences,
   using only the reasons I provided. If no reason is given, say
   "cause to be confirmed".
3. Write a 4-sentence summary for department heads.

Double-check every calculation and show the figures you used.
```

**Example:** Paste a table with rows such as "Travel: Budget $50,000 / Actual $68,000" and add notes like "Sales team attended two unplanned trade shows."

**Tip:** Always re-check the arithmetic yourself. AI tools can make calculation mistakes.

---

### 7.2 Process Documentation (SOP) Writer

**Purpose:** Turns an informal description of "how we do it" into a step-by-step standard operating procedure.

**When to use it:** Onboarding new staff, preparing for audits, or capturing knowledge before someone leaves a role.

**Template:**

```text
You are a process improvement specialist.

Turn the description below into a standard operating procedure (SOP) with:
- Purpose (1–2 sentences)
- Scope (who and what it covers)
- Roles and responsibilities
- Numbered steps (one action per step)
- Inputs and outputs
- Common mistakes and how to avoid them

Then list any steps that seem unclear or missing, as questions for me.

Description:
[DESCRIBE THE PROCESS IN YOUR OWN WORDS]
```

**Example:** "When a new vendor is added, someone in procurement collects their tax form and bank details, finance checks them, then the vendor gets set up in the ERP system. Sometimes we also do a background check if they're over $100k a year…"

---

## Project Management

### 8.1 Project Plan Starter

**Purpose:** Creates a first-draft project plan with phases, tasks and milestones.

**When to use it:** Kicking off a new project, before the planning workshop with your team.

**Template:**

```text
You are an experienced project manager.

Project: [NAME AND ONE-LINE GOAL]
Deadline: [DATE]
Team: [ROLES AVAILABLE]
Known constraints: [BUDGET, TOOLS, DEPENDENCIES]

Create a project plan with:
1. 4–6 phases
2. Key tasks per phase, with a suggested owner role
3. Milestones and their target dates
4. Dependencies between tasks
Present it as a table, then list the assumptions you made.
```

**Example:**

```text
You are an experienced project manager.

Project: Move the company intranet to a new platform so staff can find policies faster
Deadline: March 31
Team: 1 project manager, 2 developers, 1 content editor, 1 HR representative
Known constraints: $30,000 budget; old intranet must stay live until go-live

Create a project plan with:
1. 4–6 phases
2. Key tasks per phase, with a suggested owner role
3. Milestones and their target dates
4. Dependencies between tasks
Present it as a table, then list the assumptions you made.
```

---

### 8.2 Risk Register Builder

**Purpose:** Identifies what could go wrong on a project and how to reduce each risk.

**When to use it:** At project kickoff, and again at major milestones.

**Template:**

```text
You are a risk management advisor.

Project description: [SHORT DESCRIPTION]

Identify the 8 most relevant risks. Present them in a table with columns:
Risk | Likelihood (Low/Med/High) | Impact (Low/Med/High) | Early warning sign | Mitigation | Suggested owner role

Sort by highest combined likelihood and impact first.
```

**Example:** Project description = "Rolling out a new CRM system to 120 sales staff across three countries in 4 months."

---

### 8.3 Status Report

**Purpose:** Converts updates from your team into a concise status report with a clear traffic-light rating.

**When to use it:** Weekly or bi-weekly stakeholder updates.

**Template:**

```text
You are a project manager writing a status update for [AUDIENCE].

Project: [NAME]
Updates from the team this period:
[PASTE UPDATES]

Write a status report with:
- Overall status: Green / Amber / Red, with a one-sentence reason
- Completed this period (bullets)
- Planned next period (bullets)
- Risks and issues needing attention
- Decisions needed from stakeholders

Maximum 200 words. Be honest: do not mark Green if milestones slipped.
```

**Example:** Paste a few lines from each workstream, such as "Data migration 70% done, 1 week behind due to data quality issues."

---

## Strategy and Leadership

### 9.1 Decision Memo

**Purpose:** Lays out options for a business decision, with pros, cons and a recommendation.

**When to use it:** When leadership must choose between alternatives and needs a balanced view.

**Template:**

```text
You are a strategy consultant.

Decision to be made: [QUESTION]
Background: [CONTEXT]
Options being considered:
A. [OPTION A]
B. [OPTION B]
C. [OPTION C]
What matters most to us: [CRITERIA, e.g., cost, speed, risk, customer impact]

Write a one-page decision memo with:
- The decision in one sentence
- Each option's pros, cons, rough cost and risk
- A recommendation, with reasons tied to our criteria
- What would make us change the recommendation
```

**Example:**

```text
You are a strategy consultant.

Decision to be made: How should we provide 24/7 customer support?
Background: Customer base grew 60% this year; 30% of tickets now arrive outside business hours.
Options being considered:
A. Hire a night-shift team in-house
B. Outsource after-hours support to a specialist provider
C. Add a self-service help center and chat assistant, with on-call escalation
What matters most to us: customer satisfaction, cost, and speed to launch

Write a one-page decision memo with:
- The decision in one sentence
- Each option's pros, cons, rough cost and risk
- A recommendation, with reasons tied to our criteria
- What would make us change the recommendation
```

---

### 9.2 SWOT Analysis

**Purpose:** Organizes thinking about Strengths, Weaknesses, Opportunities and Threats.

**When to use it:** Annual planning, entering a new market, or evaluating a new initiative.

**Template:**

```text
You are a business strategist.

Conduct a SWOT analysis for [COMPANY / PRODUCT / INITIATIVE] using the
information below. Give 3–5 points per quadrant, each with a one-line
explanation. Then suggest 3 strategic actions that use strengths to
capture opportunities or reduce threats.

Information:
[PASTE FACTS, MARKET NOTES, INTERNAL DATA]
```

**Example:** Initiative = "Launching our consulting services in the Canadian market", with notes on current clients, team size, local competitors and regulations.

---

## Legal, Risk and Compliance

### 10.1 Plain-Language Policy Summary

**Purpose:** Translates a long policy, contract clause or regulation into language everyone can understand.

**When to use it:** Communicating a new policy to staff, or getting a quick understanding before speaking to the legal team.

**Template:**

```text
You are a compliance communications specialist.

Summarize the policy below for [AUDIENCE, e.g., all employees / managers].
Include:
- What the policy is for (1–2 sentences)
- What employees must do (bullets)
- What employees must not do (bullets)
- Who to contact with questions
- 3 common questions and short answers

Use plain language at roughly an 8th-grade reading level. Do not add
rules that are not in the text. Flag anything ambiguous.

Policy text:
[PASTE POLICY]
```

**Example:** Paste your company's updated remote-work or data-protection policy and set the audience to "all employees".

> **Important:** This is for understanding and communication only. It is not legal advice. Have the legal or compliance team approve anything that will be published.

---

## IT and Data

### 11.1 Technical Explanation for Non-Technical Readers

**Purpose:** Explains a technical topic, incident or change in simple, business-focused terms.

**When to use it:** Incident updates, change announcements, or asking leadership to fund a technical project.

**Template:**

```text
You are an IT leader who is excellent at explaining technology simply.

Explain [TECHNICAL TOPIC OR INCIDENT] to [AUDIENCE].
Technical details: [PASTE DETAILS]

Include:
- What happened / what it is, in one plain sentence
- Why it matters to the business
- What we are doing about it
- What, if anything, readers need to do

Use an everyday analogy if helpful. No acronyms without explaining them.
Under 200 words.
```

**Example:**

```text
You are an IT leader who is excellent at explaining technology simply.

Explain a planned multi-factor authentication (MFA) rollout to all staff.
Technical details: MFA via authenticator app required for email and VPN from November 1; setup takes 5 minutes; help desk drop-in sessions available.

Include:
- What happened / what it is, in one plain sentence
- Why it matters to the business
- What we are doing about it
- What, if anything, readers need to do

Use an everyday analogy if helpful. No acronyms without explaining them.
Under 200 words.
```

---

### 11.2 Data Insight Summary

**Purpose:** Pulls the key findings out of a data table and suggests what to do next.

**When to use it:** When you have a report or spreadsheet export and need to tell a story with it.

**Template:**

```text
You are a data analyst presenting to [AUDIENCE].

Here is the data:
[PASTE TABLE OR CSV — anonymized]

1. List the 3–5 most important findings, each with the supporting numbers.
2. Point out any unusual values or data quality concerns.
3. Suggest 2–3 actions based on the findings.
4. Recommend one chart that would best show the main finding, and why.

Only use the data provided. If a conclusion needs more data, say so.
```

**Example:** Paste 12 months of sales by region and set the audience to "regional sales managers".

---

## Refining Any Output

Use these short follow-up prompts after the first answer to improve it.

| Goal | Follow-up prompt |
|---|---|
| Shorter | "Cut this to half the length without losing the key points." |
| Simpler | "Rewrite this for someone new to the topic. Avoid jargon." |
| Different tone | "Make this warmer / more formal / more direct." |
| Check quality | "Review your answer. What is missing, unclear or possibly wrong?" |
| Different format | "Turn this into a table / a slide outline / a checklist." |
| More options | "Give me 3 alternative versions with different approaches." |
| Ask first | "Before answering, ask me up to 5 questions you need answered to do this well." |

---

## Responsible Use Checklist

Before using any AI output at work, check the following:

- [ ] **Approved tool:** I am using an AI tool my organization has approved.
- [ ] **No sensitive data:** I removed confidential, customer, employee and financial details that the tool is not approved to handle.
- [ ] **Facts verified:** I checked names, numbers, dates and claims against a trusted source.
- [ ] **Calculations re-checked:** I recalculated any figures myself.
- [ ] **Fair and inclusive:** The content treats all groups fairly and avoids biased language.
- [ ] **Human review:** Someone accountable has reviewed anything going to customers, regulators or the public.
- [ ] **Ownership:** I take responsibility for the final version, not the AI.

---

*Tip for teams: copy this library into a shared space, add the prompts that work best for your department, and note who owns each one so it stays up to date.*
