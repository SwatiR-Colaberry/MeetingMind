# Stress Test 4 — Rules & Validation Specification (Step-by-Step Project Instructions)

> **Source:** `Stress_Test_4_Rules_and_Validation_Specification_Updated.docx` (provided by the user, 2026-10-06), transcribed without changes to its rules or wording. This is the ST4 rule source of truth. Decisions that clarify how the rules are applied are recorded in the rule module built from it, not here.
>
> **Project decision (2026-10-06):** "Final approval" (ST4-017) is a human decision and is never evaluated by the AI.

*Step-by-Step Project Instructions — Evidence-Based Working Specification*

**Document Status:** Working specification based on the supplied Stress Test 4 critique/feedback document covering 15 students. The exact official ST4 checklist was not provided in that source, so hard-rule status should be confirmed before implementation.

## 1. Role and Purpose

Stress Test 4 captures the project as a reproducible step-by-step build/instruction set. It should preserve ST3 business content, show the expected final dashboard/output, and document implementation with screenshots, instructions and GIFs.

## 2. Core ST4 Flow

- Project visual/metadata.
- Business content carried forward from ST3.
- Expected Dashboard/final output.
- Step-by-step technical implementation.
- Step-level screenshots, instructions and GIFs.
- Complete project links/tags and final review evidence.

## 3. Project Visual / Cover

- A relevant project GIF/image must be present.
- Where a Dashboard GIF is required, it should show only the Dashboard and not the Power BI interface, menus or surrounding screen.

## 4. Project Tags

- Relevant project tags should be present.
- Repeated feedback asks for more tags; observed examples target about 7–8 tags. Treat the exact count as a working reviewer requirement until officially confirmed.

## 5. ST3 Business Content

- Carry the business content from ST3 into ST4.
- Include the required ST3 points through References.
- Business content comes before detailed technical build steps.
- Where required, project steps begin with Executive Summary and continue through the business sections.

## 6. Expected Dashboard

- Place the final Expected Dashboard/output before the technical build steps where the workflow requires it.
- Include chart and KPI box images at the start of relevant steps where required.

## 7. Step-by-Step Instructions

- Every project object receives instructions; related objects may be logically combined.
- No empty steps.
- Each step explains what is being built and how.
- Use consistent font, size and formatting.

## 8. Screenshots

- Include relevant screenshots/images for applicable steps.
- Do not leave early steps without images while later steps have them.
- Use clean object screenshots where required.
- Keep image sizing and formatting consistent.

## 9. GIFs

- GIFs should be inside the corresponding project steps.
- GIFs should show the relevant application during implementation.
- Each GIF should focus on the item being built and follow the written instructions.

## 10. Project Links

- Use a direct link to the specific project, including the Project ID.
- Do not use a generic Project Requests page when a direct project link is required.
- Use the correct project-instructions/final-review destination.
- Avoid duplicate links in the same comment.

## 11. Reviewer Feedback Pattern

- ST4 may require iterative critique and resubmission.
- Step-level feedback should be associated with the relevant step where supported.
- Repeated evidence supports visuals, tags, ST3 content, screenshots, GIFs, ordering, links and formatting as important review areas.
- Student-specific corrections should not automatically become universal rules.

## 12. Common Blocking Findings

- Missing project visual.
- Dashboard GIF contains Power BI interface when Dashboard-only is required.
- Insufficient tags.
- Missing ST3 business content.
- Missing/misplaced Expected Dashboard.
- Missing step images.
- GIFs not embedded in steps.
- Empty steps.
- Generic/incorrect project link.
- Inconsistent step formatting.

## 13. AI Guardrails

- Do not infer an official requirement from one student's feedback.
- Use repeated feedback as evidence and distinguish it from confirmed official rules.
- Do not inherit ST3/ST5 requirements automatically; validate ST3 content only where this ST4 workflow requires it.
- Do not approve based only on the existence of steps; check the required evidence.

## Machine-Readable Rule IDs

| Rule ID | Rule | Validation | Severity |
|---|---|---|---|
| ST4-001 | Project visual | Relevant project GIF/image is present. | Required Fix |
| ST4-002 | Dashboard-only visual | Where required, Dashboard GIF excludes Power BI interface. | Required Fix |
| ST4-003 | Project tags | Relevant tags are present; observed target about 7–8 pending official confirmation. | Needs Attention / Confirm |
| ST4-004 | ST3 business content | Required ST3 content is carried through References. | Required Fix |
| ST4-005 | Business-before-technical | Business content precedes technical build steps. | Required Fix |
| ST4-006 | Expected Dashboard | Final expected output appears before technical steps where required. | Required Fix |
| ST4-007 | Step completeness | No required step is empty. | Required Fix |
| ST4-008 | Step screenshots | Relevant images are present. | Required Fix |
| ST4-009 | KPI/chart images | KPI/chart images appear at start of relevant steps where required. | Required Fix |
| ST4-010 | GIF placement | GIFs are embedded in corresponding steps. | Required Fix |
| ST4-011 | GIF implementation view | GIF shows relevant application and implementation. | Required Fix |
| ST4-012 | Formatting consistency | Steps use consistent formatting. | Needs Attention |
| ST4-013 | Direct project link | Link directly opens intended project and includes Project ID. | Required Fix |
| ST4-014 | Correct destination | Link points to correct project instructions/final review destination. | Required Fix |
| ST4-015 | Duplicate link cleanup | Duplicate project links are removed. | Needs Attention |
| ST4-016 | Step-level critique | Feedback can be associated with relevant step where supported. | Needs Attention |
| ST4-017 | Final approval | Approve only after required corrections are complete. | Final |

## Human Review Boundary

The application may identify missing evidence and draft feedback, but final approval remains a human reviewer decision.
