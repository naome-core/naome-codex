---
name: naome-lab-research
description: Record and trace authorized research questions, measurements, claims and corrections in a local Naome lab. Look up prior evidence or create a requested project.
---

# Naome lab research

Use the turn's binding token only in Naome tool arguments. The binding identifies the local lab. Follow the user and workspace instructions for recording permission. Select a requested lab with `select_lab` before recording. Use `remember` only for a requested chat default. If a token is missing in an enrolled workspace, check hook approval and start a new turn.

## Record research as it happens

During authorized research, call `capture_research` in the background at material milestones. A confirmed receipt has a `local_record`. Reuse that ID. Keep private transcripts, credentials and raw tool bodies outside research notes. Successful routine tool events are archived silently. To cite one later, pass its tool_call_id to inspect_research in the same chat and lab.

1. Record the question and the method separately before the investigation. Include the comparison and what would change your conclusion. Record an untested prediction as a hypothesis.
2. Tool calls keep the question and plan active when they start. To continue a study in another turn of the same chat and lab, call `resume_research` with its confirmed `question` and optional `plan` before starting experiments. For an individual record use explicit `inputs`. Each link has a `role` and a `target` record ID.
3. Use a structured tool measurement receipt directly as a `reading`. For a selected measurement JSON file in this turn’s workspace, use `capture_research` with `category: "measurement"`, `measurement_file` and `sources`. The plugin reads and archives the original bytes. For other material observations, capture the meaning while the output is available. Cite the hook receipt with role `evidence`, plus the source revision, file or URL as appropriate. Treat an unknown execution status as unverified. A scientific measurement also needs the observed quantity, value, unit and provenance. For paired instrument readings retain both positions, gauge, mode, event, unit and source.
4. Verify the source, unit, measured object and method before writing. Label estimates, controlled faults and uncertainty. For a direct numeric claim, supply one `reading` and an `assertion` with its quantity, value and unit, or a signed integer `difference_above` and unit for paired positions. Omit title and summary. A counterexample rejects the write. For interpretation or arithmetic beyond these profiles, record the derivation and its premises first, then cite that `result` as evidence. Qualitative claims need a supported observation or derivation.
5. For a corrected source, capture a `correction` with one `source-version`, one distinct `evidence` and the known affected `coverage`. Cite the same source on dependent records via `source-input`, attaching the actual extent used. Supported extents are half-open table row ranges with optional columns, or instrument time intervals with a mode and time basis. Omit unknown coverage. A general editorial correction can cite a `target`. To replace a whole measured reading, identify the original with `source-version`, the checked replacement with `replacement-reading` and the verification with `evidence`. Preserve its subject, quantity, unit and instrument coordinates. Inspect affected claims returned by the write. Report an ambiguous or partial review as open. A paired difference can produce a replayable Protocol assessment of the recorded arithmetic. Independently verify the acquisition and interpretation.

If a write is denied, continue authorized work and report the limit. A pending receipt stays queued at its original destination. Hooks retry automatically. Use `research_status` for unresolved delivery or `retry_research_delivery` when recovery is appropriate.

## Inspect evidence

Use `lookup_research` without a query for recent confirmed research across chats, or with a query for scoped snapshot search. The default read responses are compact. Use `detail: "full"` for a full lookup or write receipt and `inspect_research(view="record")` for complete fields and direct dependents. A record from another writer can be inspected at the approved snapshot in its scope. Its `live_impact` view identifies claims needing attention in the confirmed journal before a new search pin is approved. Use `assess_research` to recheck a claim and replay its native assessment when available. The `inspect_research` snapshot views `question` and `impact` use the lab's approved snapshot. Check the review basis, snapshot and coverage. A correction to a replacement's justification can reopen the claim. Remaining claim reviews stay queued across retries. Correction impact is advisory.

For user-requested displays, set `display: true` on `lookup_research` or on `capture_research` for a new write. Return the card for a simple lookup. Specify enrolled project and lab names for explicitly requested cross-project reads. Use `create_project` when asked to provision a workspace and archive.
