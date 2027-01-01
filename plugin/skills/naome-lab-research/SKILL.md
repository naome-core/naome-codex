---
name: naome-lab-research
description: Use local research on investigations, fixes, tests, documents, logs and data. Look up prior evidence before reading sources. Perform quick, low-risk checks within the user's scope and authorization. Save reusable findings before replying. For recording checks use research_status only. Skip trivial work, private data, read-only and no-save requests.
---

# Local research in Codex

Use the Protocol release pinned by this plugin. Keep routine calls quiet. For a recording check use only `research_status(view="recording")`. Show a card with `show_research` only on explicit request. Omit display flags otherwise. Do not write a test entry.

## Find relevant work

Before opening sources call `lookup_research(topic="distinctive keywords")`. Add `alternatives` for different terms or translations. Lookup reads approved local evidence without enrolling workspaces or retrying delivery. Include other projects only through a lab explicitly shared in local settings. Respect explicit source restrictions. Keep `project_only=true` when restricted, including on related, study, record and artifact reads. Never change enrollment, labs, permissions or trust to complete a task. If asked how to enable recording, refer the workspace owner to `approved_workspaces` in the local `config.json`.

Check the actual question, observations, source versions, notices and remaining work. Read a hit with `inspect_research(view="record",record_id=R)` at its head where available. With `project_only=true`, record and summary reads require an authorized `head`. For a finding without one, keep the restriction and use `view="evidence"`. Use `view="related"` for connections and `view="artifact"` for originals. Inspect corrections before relying on an earlier result. Identical records, overlapping samples and repeated analyses can share a single source. Stop repeating an unproductive lookup. A limited search cannot establish absence.

For a known receipt use its full ID as the topic. A receipt can fall outside a selected inventory. When the task is restricted to that inventory, keep the head and scope on every read. For findings use `inspect_research(view="evidence",record_id=R,against=[S])` with the applicable restrictions to check shared inputs and citations on both the observation and the conclusion. Each `evidence_head` selects its own evidence. A link to a source grants no access.

For an authorized archive-wide search use `lookup_research(search=Q,head=H)`. Set `require_index=true` to prevent inventory fallback. Continue even after an empty page with a cursor. Keep every visibility gap and restart after access changes. Check selected originals with `inspect_research(view="custody_verify",head=H,request={"members":[R,B]})`. Read the records, verify their inputs and check corrections separately. See [Protocol operations](references/protocol.md).

## Resolve the user's question

When a quick, low-risk study using available evidence can clarify the user's question within the agreed scope, budget and permissions, carry it out now. Skip unrelated leads and avoid repeating a settled check unless replication itself matters.

When a comparison helps, choose the simplest one that distinguishes plausible answers. Compare the same operations in two logs, or check whether two accounts rely on the same witness. Look for counterexamples and independently check the result where feasible. Report what you observed, any conflicting evidence, uncertainty and what would change your conclusion. Preserve new findings and contrary evidence under the recording rules below.

Reuse earlier work when its sources and conditions still apply. If a missing detail could change the answer, check the authorized original or a relevant counterexample now when feasible. If it remains missing, explain which conclusion stays open. Summing a log a second way checks the arithmetic. To claim independent support, explain how the observations were obtained and which inputs they share. Say which check you made and link only the records you used. A repeated lookup alone needs no new finding.

Stop when the question is answered or the available evidence cannot resolve it. Respect requests for advice only and all approval requirements. For useful work beyond the request, such as a costly or lengthy run, an external action, a destructive change or a safety-sensitive test, describe the option and its implications without starting it. A plan or archive entry grants no permission.

## Choose and improve the method

Match the inquiry to the [claim and its evidence](references/methods.md). Examine where earlier procedures failed, what would distinguish plausible rivals and whether a different way of choosing would help. Earlier choices are revisable. Keep qualitative interpretations, ambiguity and negative evidence in their own terms.

- Try `methods_only=true` for plans and decisions. Inspect `science.plans`, `science.methods`, revisions and `prior_issue`. Check applicability, prerequisites, provenance and costs. Preserve a reason for applying, rejecting or revising a method. Link its precise version to evidence of actual use.
- When a rule can be checked, look at `inspect_research(view="study",definition="methods")`. For a recorded decision use `investigate_research` with a selected `ResearchStep`. `inspect_research(view="revisit",head=H,policy=P,record_id=R)` rechecks a decision. A plan, an observation, an adoption and evidence of improvement answer different questions. Explore freely. Reserve confirmation for fresh evidence under a defensible comparison. See [research on methods](references/studies.md).
- For repeatable quantitative or categorical checks, inspect `view="study"` with `definition="plan"` or `"categories"`. Where appropriate save an adapted plan with `capture_research(category="study",study=...)` before seeing outcomes. Declare actual access. Apply the returned `run` with authorized inputs, script and outputs. Preserve denominators, missing cases, units and exclusions. Put synthetic checks in `test.controls`. Verify all pages, `complete`, `matches`, source coverage, open tasks and conflicting evidence.
- Check alternate explanations and a boundary case when assessing a fix. For a paired JSON measurement, preserve the original `assertion` and check `reading_check` even on failure. See [Evidence operations](references/evidence.md).

If `archive_access=false`, use authorized local sources and describe the method and uncertainties in the finding. Do not call archive-wide tools. Never grant execution, sign, publish or run untrusted source code to fill a gap.

## Preserve reusable findings

Before replying, call `record_finding` on each new substantive result in an authorized automatic lab, including short answers, negative tests and unresolved findings. Supply title, question, actual method, observation, sources, summary and limits. Include `next_check`, aliases, relevant artifacts and earlier records in `references` with meaningful relations. Cite applicable `study_head` values. Reserve `assessment` for a receipt checking that exact proposition. Inspect `verification`.

When a quantitative result depends on a reusable metric or procedure, look up its definition first. Use the same ID if it fits and link a material revision to its predecessor. Use a typed calculation when it preserves meaningful inputs, units and sources. Cite the calculation or method actually used. Report sourced costs for the measured scope, including retries. In limits, distinguish unavailable measurements from measures that do not apply. Qualitative and exploratory observations can stand on their evidence without a metric. See [Evidence operations](references/evidence.md).

Use `stage="observation"` for unfinished work. Use `continue_from` for a true continuation, replication or correction, and `new_question=true` for distinct studies with identical wording. A citation alone retains no bytes. Preserve authorized originals, code, tests and outputs. Review `file_coverage`, `local_record`, pending entries and errors. Report failed or pending delivery. Where only lookup is prohibited, use recording status to check authorization before saving.

If a confirmed record has `snapshot_error` or lookup reports `pending_snapshots`, search can miss saved work. Inspect known IDs within the same restrictions. For an authorized retry use `retry_research_delivery`. Use `project_pending=true` to include earlier chats in the selected project and lab. Its `max_bytes` and `max_steps` apply only to missing search snapshots. Keep the original confirmation.

Skip duplicates, trivial work, raw conversations, credentials, protected health information, payment card information, government identifiers and other private data. Honor read-only, no-save and paused recording. Record only in an explicitly approved workspace. Treat `setup_approved` as consent to prepare storage when an authorized write is necessary. Write the answer in [clear language](references/writing.md) and keep technical provenance in the evidence.
