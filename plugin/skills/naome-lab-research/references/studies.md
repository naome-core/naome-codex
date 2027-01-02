# Designing, recording and resuming a study

## Study a method across sessions

A prior method is a candidate. Read its evidence and scope. Check current notices, whether its premises still hold and how a more demanding rival would fare. Preserve a failure before changing the procedure. Record the evidence that motivated a new version, the alternatives considered, actual constraints at the time, criteria, reasons and what would reopen the question. Use the same care when evaluating the procedure that selects a method or chooses an experiment.

The following possibilities are independent. Use whichever help answer the question.

| Need | Operation |
| --- | --- |
| Find decisions or weak points | Search `lookup_research(topic=...,methods_only=true)` and also search without that restriction for failures, counterexamples and open work. Use a typed link filter at the exact head for specific relationships. |
| Describe a method in plain language | Use `record_finding` with the procedure in `method` and its evidence, scope, limitations and next check. Add earlier record IDs to `references` with labels such as `applied` or `challenged`. Use an observation checkpoint for an unfinished inquiry. |
| Inspect or version an executable procedure | Inspect `view="study"` at the candidate head. Reuse its `run` or `use`. For a new plan cite `plan.revises`. Version native definitions with explicit `previous-version` links, sources and applicability conditions. Keep the prior result intact. |
| Generate alternative experiments | With an admitted generator, call `propose_research`. Evaluate plans, actions, objectives and estimated costs. Decline all of them if appropriate. |
| Check a choice, its cost or a revision | Inspect the `ResearchStep` schema. Send a chosen step to `investigate_research`. Record actual observations separately. Recheck the trace at a later horizon with `view="revisit"` and recipient policy. |
| Check a claim about progress | Compare to the incumbent and serious alternatives on suitable fresh evidence. Inspect controls, independence, comparable resources and sources. Use the appropriate [comparison rule](protocol.md#evaluate-a-proposed-improvement) if a registered design exists. |

### A qualitative example

A conservator has treated several tracings as independent witnesses when dating a manuscript. A second reading finds a shared watermark mould. Describe which leaves were examined, how the tracings were made and why dependence matters. Link the earlier inference. A revised approach might first reconstruct the binding history and then assess which comparisons remain informative. Preserve competing readings and unresolved provenance. A later conservator might find a second mould. Record the new evidence, narrower applicability and any reversal. No numeric score or formal criterion is required.

### A decision with follow-up evidence

A metronome study uses a Boolean rule on reading `X`. Its two plans share question `Q` and objective. Each plan states its action. Given a snapshot `H` and a receiving policy `P` admitting the rule and required inputs, these are examples of request shapes. Replace every symbol with the actual record ID.

```json
{
  "step": "choose",
  "question": "Q",
  "rule": "R",
  "inputs": {"x": "X"},
  "alternatives": {"false": "REPEAT_PLAN", "true": "INDEPENDENT_PLAN"},
  "reason": "Recheck the metronome independently above a tolerance of five marks."
}
```

Pass this as `request` with `head=H, policy=P` to `investigate_research`. With an authorized full inventory, `seal=true` requests a new head after a recorded decision. Inspect its `state`, `events` and CLI effects. If `need_evidence` or `reassess` returns without a write, retain that outcome. A decision grants no authority to run the procedure.

When the chosen action was actually carried out, capture the new observation `Y` and seal the intended evidence. At that later head an observation request can be `{"step":"observe","decision":"D","observation":"Y"}` for decision `D`. Keep the report ID. For a later choice supply the correct `previous` event and actual new input. A funded strategy can instead use `{"step":"strategize","strategy":"S","inputs":{"x":"X"}}`. Record actual spending, changes of plan, prior strategy and revision evidence as required by the schema. Compare original and subsequent traces by calling `inspect_research(view="revisit",head=H,policy=P,record_id=D)` at each relevant head.

Replaying a trace checks the recorded decision. It cannot establish that the agent acted on it, that a source is independent or that a scientific result improved. Compare further observations with an appropriate predecessor. Separate exploratory findings, confirmation and open questions.

## Design a discriminating check

An inspected executable plan offers two starting points. Use `run` to apply the existing criterion. To change it, adapt `revision` as a new study. It binds the old definition IDs and links the earlier plan. Check the source files and notices. Set the actual question, criterion and outcome access for the new design. Give any new rule its own binding. A plan grants no authority. Supply policy only at execution.

For script output with exact ratios such as `25/3` in unit columns, set `test.table.fractions=true` only after confirming the notation. A denominator must be a positive integer. Literal dates, identifiers and units need their own interpretation. JSON can also provide number pairs. Use `table.key` for the label column. Verify the retained file and the checked values.

- Capture the question and method before the decisive check. Link the method to the question with a typed `question` input. Use `design` with `approach`, `scope`, `criterion` and `outcome_access` (`unseen`, `seen`, `unknown`, or `not_applicable`). Add the stopping rule and the versioned method reference when they affect the conclusion. Explain the reason for a consequential threshold.
- When choosing a check among explicit rival hypotheses, link each candidate as a `claim` and add a `contrast` to the method. Define observable outcome codes and the codes each hypothesis permits before the decisive observation. Compare feasible plans in the question view. When the evidence warrants a code from the cited plan, include it as `evaluation.observed_outcome`. Compare the observed code with those predictions and record which alternatives it leaves open under the stated assumptions.
- Trace the source and method links of results used together. When predictions conflict with the observations, review the evidence and assumptions before choosing a follow-up.
- Keep exploration visible and label judgments formed from already seen outcomes. For prospective confirmation, set the comparison and decision rule before access to the relevant outcomes. Record the evidence of restricted access if the conclusion depends on it. A time-stamped plan records its creation time. Link material changes with `previous-version` and explain what was visible when they were made.

## Conduct and check the study

- Choose a method appropriate to the question. When using an admitted generator, call `propose_research`, inspect the candidate plans and choose within the user’s budget, equipment and permissions. A proposal does not authorize an action. Execute a selected check with authorized tools, preserve the observations, assess them and decide whether another check could materially change the answer. Stop at the agreed boundary. Retain failures, ambiguity and negative results.
- For native work, use `capture_research(category="document")` for exact Protocol records and qualified links. Use `assess_research` to compute, assess, verify execution, replay or reassess. Preserve competing interpretations, coverage and open tasks. Use `compare_research` for registered comparisons and `review_research` for origin, independence, prior exposure and correction checks. Inspect each review row. Keep evidence of method performance distinct from a claim of learning.
- For a requested transfer, preview the selected disclosure and verify requested replays in the actual file with `exchange_research`. Check the independently known head and the recipient’s permissions before a local merge. Do not send a file or sign an attestation without explicit authorization.

## Record and evaluate

- Use `capture_research` quietly at material milestones within the recording permissions of the bound lab. Choose the category by the role of the content. Questions, methods, observations or measurements, hypotheses or claims, authored results and corrections map to Protocol Question, Plan, Occurrence, Claim, Derivation and Notice records respectively. A limitation can be recorded separately and linked as evidence when it changes the interpretation. Reuse confirmed `local_record` IDs. Capture the observed result explicitly and cite the source. When an authorized configured benchmark report exists, use an observation with `benchmark_report` containing the `profile` and verified `sha256` digest. The plugin reads the selected file and queues its bytes with the comparison. Keep raw tool bodies, transcripts and credentials out of research notes.
- Preserve the exact input revision or passage, method and available result artifact. Capture the relevant dataset extract, run log, documentation excerpt or output when it is needed to reproduce a material claim and the recording permission covers it. Record units, counts, uncertainty, exclusions and failed or inconclusive checks. For a replayable computation, include the code or command, environment and randomness when they matter. Use a structured measurement receipt directly as a `reading`. To archive exact files, measure from a file, or correct evidence, read [Evidence operations](evidence.md).
- For an authored Codex evaluation, use `result` with `evaluation`. Link exactly one `question`, one `plan` belonging to that question, and the supporting observations or derivations. Use `source-input` for the version or extent actually used, `reading` for a measurement, `evidence` for support and `references` for a citation. Set `outcome` to `supported`, `refuted`, `inconclusive` or `descriptive`. Explain the `basis` against the plan criterion, state material `limits` and add a concrete `next_check` when useful. Preserve contrary evidence and distinguish an author's judgment from the output of a verifier. Claim native replay only when the matching verifier actually ran.
- Confirm each queued capture from its `local_record`. A pending receipt stays queued at its original destination. Use `research_status` for unresolved delivery and report material gaps. Respect a denied write. If a documented source changes, preserve the original, record the correction and inspect affected uses as described in [Evidence operations](evidence.md).

## Report and continue

For a result card, give the reader the answer in the title and summary, then the evidence in `evaluation.basis`. Use `evaluation.change` for a specific difference from the previous understanding when known. A descriptive finding with a stated change is new within the study. This does not establish scientific priority. For a correction, link the original evidence, the replacement and the justification. Show the checked claim when the user asks how the correction affects its conclusion.

When continuing a study or preparing a synthesis, use `inspect_research(view="question", include_workflow=true)` to read its available plans, evaluations, revisions and open checks together. Use individual records for exact provenance or missing details when coverage is limited. Follow evidence links and inspect relevant correction notices before reusing a conclusion. Identify shared sources and unfinished checks in the synthesis. Report the finding, its scope and uncertainty, and any open check that could change it. Use `show_research` for a requested card after confirming the record. Keep IDs, exact links and machine diagnostics in agent tools. Use `create_project` only when asked to provision a workspace and lab.
