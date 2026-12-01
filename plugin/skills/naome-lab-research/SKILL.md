---
name: naome-lab-research
description: Plan, conduct, evaluate, and archive authorized research in NAOME. Use for an investigation requiring evidence, such as a controlled comparison, proof, source interpretation, or synthesis.
---

# NAOME lab research

Use the turn's binding token only in NAOME tool arguments. Follow recording permissions, use `select_lab` for a requested lab, and set `remember` only for a requested chat default. If an enrolled workspace has no token, check hook approval and start a new turn.

## Frame the investigation

- Identify what each material conclusion needs to establish. A mixed question can call for different methods for measurement, causation, interpretation, prediction, or proof. Use the smallest check that can distinguish the plausible answers. For unfamiliar methods, mixed cases, or external standards, read [Choosing a method](references/methods.md).
- Reuse evidence in the enrolled lab. Start with a focused `lookup_research`, then inspect only the records needed. A partial search bounds any claim of absence. Continue a known question with `resume_research`, optionally with its confirmed plan from this chat. Routine work can continue without creating an investigation.
- Capture the question and method before the decisive check. Link the method to the question with a typed `question` input. Use `design` with `approach`, `scope`, `criterion` and `outcome_access` (`unseen`, `seen`, `unknown`, or `not_applicable`). Add the stopping rule and the versioned method reference when they affect the conclusion. Explain the reason for a consequential threshold.
- Keep exploration visible and label judgments formed from already seen outcomes. For prospective confirmation, set the comparison and decision rule before access to the relevant outcomes. Record the evidence of restricted access if the conclusion depends on it. A time-stamped plan records its creation time. Link material changes with `previous-version` and explain what was visible when they were made.

## Record and evaluate

- Capture evidence quietly at material milestones and reuse confirmed `local_record` IDs. Hooks bind tool calls to the question and plan active at invocation. To cite a completion, resolve its `tool_call_id` with `inspect_research` in the same chat and lab. A hook receipt establishes available execution metadata. Capture the material observation and its source when that metadata leaves the finding undetermined. Keep raw tool bodies, transcripts and credentials out of research notes.
- Preserve the exact input revision or passage, method and available result artifact. Record relevant units, counts, uncertainty, exclusions and failed or inconclusive checks. For a replayable computation, include the code or command, environment and randomness when they matter. Use a structured measurement receipt directly as a `reading`. For file measurements, corrections and checked claims, read [Evidence operations](references/evidence.md).
- Record each material judgment as a `result` with `evaluation`. Supply typed `question`, `plan` and supporting evidence links. Set `outcome` to `supported`, `refuted`, `inconclusive` or `descriptive`. Explain the `basis` against the plan criterion, state material `limits` and add a concrete `next_check` when useful. Preserve contrary evidence and distinguish an author's judgment from the output of a verifier. Claim native replay only when the matching verifier actually ran.
- A denied write stays denied. A pending receipt stays queued at its original destination. Use `research_status` for unresolved delivery and report material gaps.

## Report and continue

Use `inspect_research` for exact provenance and coverage, including `view="question"` for the scoped study. Report the finding, its scope and uncertainty, and any open check that could change it. Use `show_research` for a requested card after confirming the record. Keep IDs, exact links and machine diagnostics in agent tools. Use `create_project` only when asked to provision a workspace and lab.
