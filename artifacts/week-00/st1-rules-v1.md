# Stress Test 5 — Rules & Validation Specification (Deployment)

> **Source:** `Stress_Test_5_Rules_and_Validation_Specification_Cleaned.docx` (provided by the user, 2026-10-07), transcribed without changes to its rules or wording. This is the ST5 rule source of truth.
>
> **Owner decisions (2026-10-07):** see [Owner decisions](#owner-decisions-2026-10-07). ST5 started as a **draft (not live)**; the owner checked the rules and made **ST5 v2 live on 2026-10-07**.

*Deployment — Cleaned Evidence-Based Working Specification*

**Document Status:** Working specification derived from the supplied Stress_Test_5_feedbacks.docx covering 11 students. Repeated requirements are separated from student-specific/contextual corrections. Confirm against any official ST5 checklist before treating every item as an immutable hard rule.

## 1. Role and Purpose

Stress Test 5 is the deployment stage. The project must be deployed in the required Colaberry Power BI environment when applicable and submitted with working public deployment and HTML/iframe links. Reviewers must be able to access the deployed dashboard without being asked to log in.

## 2. Core Submission

- Provide required Stress Test history/links, including previous Stress Tests where the expected format requires them.
- Provide a public Power BI dashboard link.
- Provide HTML/iframe code for the deployed dashboard.
- The iframe src should refer to the same deployed dashboard as the submitted public/embedded link.
- Use Colaberry Power BI Services when that is the required environment.

## 3. Public Accessibility

- The final public dashboard must open without requiring a login or password.
- A Power BI URL that asks the reviewer to sign in is not acceptable as the final public deployment link.
- Where public access is required, supplied feedback repeatedly directs students to Publish to Web/public deployment.
- Actual access should be tested using the submitted link, not only from the student's own Power BI account.

## 4. HTML / Embed Link Validation

- Provide both the public/embedded dashboard URL and HTML iframe code.
- Compare the submitted public URL with the iframe src URL; they should point to the same deployment.
- Paste the HTML iframe directly; do not place the HTML code inside another hyperlink.
- The iframe should contain a valid Power BI deployment URL.

## 5. Dashboard Pages

- Keep only the intended/main dashboard page in the published version when the project is intended to expose only the main page.
- Remove extra pages such as Page 2/Page 3 before final deployment.
- Verify the published Power BI Service version, not only Power BI Desktop.

## 6. Dashboard Presentation Checks — Contextual

- Quarter-Year values should be clearly visible when that control is used.
- A percentage secondary Y-axis should display values in percentage format when applicable.
- Secondary Y-axis titles should be concise and fully visible when applicable.
- These are feedback-derived presentation checks and should not be hard-coded as universal ST5 rules unless official instructions confirm them.

## 7. History / Previous Stress Tests

- Where the approved ST5 format uses a History section, include links to previous Stress Tests.
- Keep links clearly labeled so the reviewer can trace project progression.

## 8. Stress Test 4 Link

- When the workflow requires it, the Stress Test 4 link should be the appropriate Basecamp project link, not a Project Instructions link.
- The reviewer should be able to identify the correct Stress Test 4 project from the submitted link.

## 9. Project Tags / Discoverability

- Required project tags should be present when the workflow uses tags to make the project discoverable.
- Missing tags can prevent the reviewer from finding the project in the project list.
- This appeared as a supporting workflow issue in the supplied feedback and should be confirmed against official ST5 instructions.

## 10. Common Blocking Findings

- Deployment is only on a personal/local environment instead of the required Colaberry Power BI Services.
- Public link asks for login/password.
- HTML link is missing.
- HTML iframe src points to a different deployment from the public link.
- HTML is wrapped inside another link.
- Extra dashboard pages remain visible.
- Stress Test 4 link points to Project Instructions instead of the required Basecamp record.
- A previously identified dashboard issue remains unresolved.

## Machine-Readable Rule IDs

| Rule ID | Rule | Validation | Severity |
|---|---|---|---|
| ST5-001 | Colaberry deployment | Project is deployed in the required Colaberry Power BI Services environment when required. | Required Fix |
| ST5-002 | Public accessibility | Submitted public dashboard opens without requiring login/password. | Required Fix |
| ST5-003 | Public link | A usable public deployment URL is provided. | Required Fix |
| ST5-004 | HTML iframe | HTML/iframe code is provided. | Required Fix |
| ST5-005 | URL consistency | Iframe src points to the same deployed dashboard as the submitted public/embedded URL. | Required Fix |
| ST5-006 | Direct HTML | HTML is pasted directly, not wrapped inside another hyperlink. | Required Fix |
| ST5-007 | Dashboard pages | Only the intended/main page is visible when the project requires a single published page. | Required Fix |
| ST5-008 | Deployment access verification | Submitted deployment URL is reachable and opens the expected dashboard; distinct from the no-login requirement in ST5-002. | Required Fix |
| ST5-009 | History | Previous Stress Test links are included where the History section is required. | Required Fix if confirmed |
| ST5-010 | ST4 link | Correct Basecamp ST4 project link is supplied where required. | Required Fix |
| ST5-011 | Quarter-Year visibility | Quarter-Year values are visible when applicable. | Contextual |
| ST5-012 | Secondary Y-axis | Secondary axis displays percentage values as % when applicable. | Contextual |
| ST5-013 | Axis title | Secondary axis title is concise and fully visible when applicable. | Contextual |
| ST5-014 | Project tags | Required tags exist for discoverability when the workflow uses project tags. | Workflow prerequisite / Confirm |

## Workflow / Application Controls — Separate from Validation Rules

- Final approval is a common application workflow control, not an ST5 validation rule.
- Actual public accessibility must be verified by opening the submitted deployment link.
- The review sequence should verify deployment, required links/history, public accessibility, HTML/iframe consistency, direct HTML, intended dashboard pages, and contextual presentation checks before human approval.

## AI Review Guardrails

- AI may compare URLs and identify missing fields, but URL text alone cannot prove public accessibility; actual access testing is required.
- Normalize harmless URL/HTML formatting before comparing URLs.
- Do not assume every app.powerbi.com URL is public.
- Do not promote one student's dashboard-specific correction to a universal hard rule without repeated evidence or official confirmation.
- Do not expose or repeat account credentials in generated feedback.
- Final approval remains a human reviewer decision in the common application workflow.

## Human Review Boundary

The application can detect missing links, compare the public URL and iframe URL, flag likely access issues, and draft feedback. Final approval remains a human reviewer decision and is handled by the common review workflow, not as an ST5 student-validation rule.

## Owner decisions (2026-10-07)

Not part of the docx; they win over the text above.

| Rules | Decision |
|---|---|
| — | ST5 starts as a **draft, not live**: the owner checks the rules, then decides on going live. **Live since 2026-10-07 as v2** (owner decision). |
| ST5-001, ST5-002, ST5-003 | The dashboard must be **public** and deployed in **Colaberry's Power BI Services**. A link that asks for a login is not correct. |
| ST5-002, ST5-003, ST5-005, ST5-008 | **Checked from the link's form for now:** a "Publish to web" link (`https://app.powerbi.com/view?r=…`) is public; sign-in forms (`/reportEmbed?…`, `/groups/…/reports/…`) are not. The link's built-in tenant id tells whether it is Colaberry's Power BI (the Colaberry tenant id is configuration, kept out of the repo). Opening the link over the internet (ST5-008) comes later, with the link-checking proposal; until then ST5-008 is for the reviewer. |
| ST5-001 (ST5 v2) | **Ask, don't fail.** Colaberry's tenant in the link → PASS. Another organisation's tenant → ask the student to deploy in Colaberry's Power BI Services. No tenant id → an image showing Colaberry's Power BI → PASS; no image (students may not send one) or no proof → ask the student where the dashboard is deployed. Severity **Needs Attention**. |
| ST5-008 | Opening the link stays with the reviewer (2026-10-07): the public page answers the same for any link, so it proves nothing, and the report check behind it could not be reached from a script. |

Evidence (history extract 2026-09-25, 108 ST5 comments): of 34 Power BI links, 29 were "Publish to web" links and 5 sign-in forms; the public links came from 5 Power BI tenants, one of them in 12 of 16 projects and 6 of 7 approved requests (taken as Colaberry's).
