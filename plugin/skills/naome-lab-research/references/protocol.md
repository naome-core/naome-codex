# Protocol research operations

This adapter accepts only the [pinned Protocol release](../../../protocol-release.json). Use the chosen local lab and respect its scope. An enrolled workspace with `protocol.archive_access=true` permits archive-wide requests under the archive's own permissions. Do not change settings to make a request work. Preserve rejected inputs, prior archives and pending queues separately. There is no migration.

## Understand a response

Use `inspect_research(view="capabilities")`, `view="commands"` and `view="commands",command="science admit"` for the installed contract. The adapter verifies the release version, specification and profile. Look up exact JSON shapes with `view="specification",definition="ResearchStep"` or a module and `resolve=true`. The schemas define the scientific vocabulary. Tool results include the CLI's actual `status`, `effect`, `next_action` and any continuation. Keep an open result open. On uncertain delivery, inspect the archive and confirmed prefix before retrying.

Use full IDs for durable evidence. Expand local references with `inspect_research(view="refs",names=[prefix],at_head=H)`. For private unsealed items, registered snapshots or custody receipts use `collection="local"`, `"snapshots"` or `"receipts"` instead. A short name cannot establish a trusted input. Use `view="history"` to inspect parentage or visibility of a `record_id` at `at_head`. Use `view="tips",source=S` for the tips of one source.

## Search a pinned inventory

`lookup_research(topic="drift")` uses Protocol's text and link predicates within permitted scopes. `methods_only=true` selects plans, decisions, method records and scientific definitions. For one approved scope use `query` with an exact title or ID. With `source="codex_archive_receipts"` results must also have confirmed local submission receipts. A configured pin always constrains automatic receipt lookup. For native queries select a full `head` or explicitly use `at_head="@"` for a unique working tip.

Automatic topic and correction searches sample at most eight pages of 512 steps per predicate and inventory. A separate exact-title check can reorder candidates. A result marked `native_incomplete` leaves further matches possible.

A bounded topic result may offer `resume_search`, even when it already contains hits. Pass that object unchanged to `lookup_research` for one more native page. Its explicit project and lab keep the active project's scope. Check the returned head against `resume_head`. This continues one predicate at the configured pin. It does not resume a receipt or method search, check corrections or cover other projects. Inspect the original and notices separately. Restart within the approved scope if the pin or access changes.

This `search` argument requests a field range together with an outgoing link to a named plan. Change the field path and the role to match the actual records.

```json
{
  "filter": {"all": [
    {"kind": "occurrence"},
    {"field": {"path": ["readings", 0, "steps"], "test": {"range": {"min": 100}}}},
    {"link": {"direction": "out", "role": "plan", "filter": {"subject": "Walk test"}}}
  ]},
  "limit": 10
}
```

Combine `all`, `any`, `not`, `id`, `kind`, `scope`, `subject`, `text`, `field` and `link`. For text use `{"text":{"phrase":"manual count"}}`, `{"text":{"all":"slow walking"}}` or `{"text":{"prefix":"accelerom"}}`. A numeric range and equality of exact numeric tokens answer different questions. `since` inside the search identifies an earlier inventory to exclude. Reverse the pins to look for removals.

Continue with the same full head, query, permissions and top-level `after`, including on an empty page. For record inventories use `inspect_research(view="inventory",head=H,budget=512,filter=F)` with document-local predicates. For readable record and blob IDs use `view="custody_inventory"` with `head` and `limit`. Preserve the union of hits and any `limited` flag across the whole walk. Hidden counts are unavailable. A cursor establishes a position only. The adapter marks a resumed page with `limited_coverage` even if that page alone is clean. A terminal work or byte stop leaves the answer open. Narrow the request or use a larger authorized budget. Restart after any change of visibility or supply.

For repeated queries at a stable pin, request an authorized local build with `capture_research(category="index",head=H,blocks=16)`. A block can scan, finish a large record or merge postings. Repeat at the same head on `continue_index`. Check `complete` and `limited` separately. No lookup builds an index. `lookup_research(search=Q,head=H,require_index=true)` refuses a missing or unusable index. A broad predicate can still consider every readable document. Compare `examined`, hits, costs and coverage with `scan=true` in a separate call when useful.

## Check original evidence

Obtain the expected full head independently. For a finding keep its observation, original source occurrence, payload descriptor, exact bytes and citation links distinct. Select the IDs relevant to the question. Use `inspect_research(view="custody_verify",head=H,request={"members":[R,B]},limit=16,max_bytes=67108864,max_steps=10000)` to check one page of original bytes, grants and profile bindings. These are the per-call defaults. Size the request to the available budget. If `after` is present, pass that object inside `request` with the same members and head. Keep the returned request ID, all verified IDs, unavailable IDs, interpretation and input gaps across pages. Each continuation has its own cost. When Protocol withholds `used`, costs are unknown and coverage remains limited even if all selected members were readable.

An unavailable member may be absent or hidden. An uninterpreted blob can still have verified bytes. For a research record check `interpreted` and `verified_profile`. Even `inputs_selected=true` only says that the declared inputs were requested. Check that they were actually verified. Inspect the content with `record` or `artifact` and check corrections separately. Proof of bytes alone leaves scientific validity, independence and notice coverage open.

## Choose a procedure

See [Study design](studies.md) for choices, observations and revision. The agent determines what counts as an improvement. `inspect_research(view="study",definition="methods")` describes native choices. `definition="checker"` gives a worked case with competing interpretations. For a study using local names, `policy.permissions` accepts `arguments`, `checkers`, `judgment`, `synthesis` and `interpretations`. Each interpretation is a pair such as `["pairs","double"]`. Admit a checker in both definitions and checkers when authorized. A checked contribution has no vote on its own.

An admitted generator can supply plans using `propose_research(head=H,policy=P,request=R)`. Inspect the `ProposalRequest` schema. Supply the actual question, generator, named inputs, limit and budget. With `seal=true` retain up to eight proposals and their generation at one selected head. Check the alternatives and their costs. Only the agent chooses what to pursue. Use `resume_research(question=Q,plan=M,head=H)` for an authorized imported plan. Preserve the actual outcome, any stopping reason and resources spent, including on unsuccessful attempts.

## Save exact evidence and evaluate it

### Plan before measuring

Use a topic search first. `science.plans` and `science.methods` suggest methods by Protocol search or by direct citation from a matching finding (`cited_by`). Candidates are bounded and checked against accessible Protocol records. Inspect a candidate with `view="study"`, its head and record ID. A plan returns the declared test, named definition IDs, an inspection with linked definitions and a run template. Read notices and verify that the domain and permitted uses cover this project. A match never grants permission. Use a new rule only if no appropriate method is available.

For a single scale, call `inspect_research(view="study", definition="plan")`. Adapt the example and submit this first call before collecting data. If a criterion was supplied after the fact, retain that history.

```json
{
  "category": "study",
  "study": {
    "subject": "Pulse width over three ticks",
    "responsible": "Local timing group",
    "rule": {
      "unit": "ticks",
      "parameters": ["start", "end"],
      "steps": [
        {"op":"greater","left":0,"right":1},
        {"op":"not","input":2},
        {"op":"subtract","left":1,"right":0},
        {"op":"constant","value":[3,1]},
        {"op":"greater","left":4,"right":5}
      ],
      "requires": [3]
    },
    "plan": {
      "question": "Did the pulse exceed three ticks on a nondecreasing clock?",
      "predicate": "long-pulse",
      "budget": 4096
    }
  }
}
```

In the shorthand the parameters supply the first steps in order, starting at zero. Append only subsequent native operations. Constants have the stated unit. This creates a base dimension, quantity, unit and rule for this scale. The project is the default domain. Only set `rule.domain` when the declared method genuinely applies to that domain. For distinct types, multiple units or dependency graphs use explicit definitions and named inputs from the series example below. A plan uses the same question, predicate, budget, rule and inputs without observed values, controls, policy or source name. Supply the original procedure in `files` if available. The plan includes its exact bytes.

Use `plan.design` to record the approach, scope, criterion and actual outcome access. Declare `unseen` only if you have not seen the outcomes. Reading the data before running a program counts as access. Use `seen`, `unknown` or `not_applicable` where appropriate. A saved plan has no test verdict.

For categorical inputs call `inspect_research(view="study", definition="categories")`. The [typed plan](categories.json) links two datatypes to evaluators, checks two prerequisites and tests the final label. A masked signal or a pending session remains open. A readable absence in a qualified session is a negative observation. Adapt all constructors, links and cases to the actual question. Table labels become single-element constructor arrays. Use these arrays explicitly for manual observations and controls.

Inspect `prior_issue` on suggested plans and methods. It points to a native receipt where a previous application reported `invalid_science_definition`. Read it with `inspect_research(view="record",head=prior_issue.head,record_id=prior_issue.receipt)`, preserving any project restriction. Check the precise cause, any later revisions and the new data. Its absence cannot establish that the rule works. An unresolved assessment can replay exactly. If you repair a method after seeing the results, retain the original failure and declare the actual access in the new plan.

In the rule shorthand, input steps occupy the first positions. Constants normally use the input unit. A pure factor such as three fifths uses `{"op":"constant","value":[3,5],"scale":"scalar"}`. For `multiply` and `divide` specify the result scale as `unit` for the input quantity or `scalar` for a dimensionless quantity. Protocol checks compatibility. For quantities with different dimensions, function calls or typed data, supply full definitions instead.

When actual readings are available, use the returned `run` as the next `study`. Its `test.plan` is the exact record ID. Review the proposed policy and replace it with an authorized one before running. For instance, for a CSV with header `sample,lo,hi`, set these fields on the run.

```json
{
  "files": {"raw": "output.csv", "producer": "measure.py", "input": "readings.json"},
  "test": {
    "plan": "<returned plan ID>",
    "source": "raw",
    "table": {"key": "sample", "columns": {"start": "lo", "end": "hi"}},
    "controls": {"backwards": {"start": [4,1], "end": [1,1]}}
  }
}
```

Keep the subject and explicit policy. The adapter does not execute the script. It reads the selected output once, binds the same bytes to the observations and links the supporting files to the question. Use `table={}` for matching column names. A missing key setting uses zero-based row numbers. Supply unique case labels when joining later work. Use `rows` for a named array in a JSON object. A JSON object alone represents one row. For unit readings the adapter converts decimals and rational pairs to reduced pairs and retains the original table bytes. Typed columns accept constructor names, arrays or structures. For manual transcription replace `table` with `cases`. Supply reduced fractions in manual readings and rule constants. Never insert invented data as observations.

Use up to eight cases including controls per call and up to 48 local names. For larger sources set zero-based `start` and positive `count`. Check the returned table total and slice. A complete call on a slice can have incomplete file coverage. Keep the same source digest across pages. For a large comparison, retain the independent comparator, raw evidence and totals before checking a summary. Test for missing cases as well as differences. The check on the totals cannot establish correctness of the comparator.

Use `record_finding` with the returned `finding.study_head` to cite the observed case receipts, plan and rule. To continue a partial file pass the returned `next_table` as `test.table`. Supply up to eight reviewed page or run heads as `study_head=[first,second]` in one finding. Inspect `verification.tables` for missing and repeated rows. Different source bytes, selectors or methods produce separate counts. The original standings in `verification.reported_results` count distinct observed receipts only. Review later notices in `verification.review`. Keep synthetic controls separate. Specify an observed `assessment` only when it tests the finding's exact proposition. Mixed outcomes cannot establish a single verdict on their own. Review open tasks, notices and conflicting evidence. For an author-only judgment, consider the suggested methods and, if useful, continue with new evidence. Distinguish counterevidence from a correction that actually revises an earlier conclusion.

### Author or reuse a local rule

1. Start with `lookup_research(topic=...)`. Check exact matches and `science.available_definitions`. The latter is a bounded sample of visible profiles. A title alone says nothing about validity. A configured pin, a project restriction or an absent Codex submission receipt can exclude an imported profile. For an explicitly authorized native inventory, use `lookup_research(head=H, kind="profile", scope="science-definition/1")` and follow the cursor.
2. Read a candidate rule with `inspect_research(view="study", head=H, record_id=R)`. The response expands its linked profiles once. The `use` map gives local names for exact IDs. Check sources, authors, versions, units, limits and notices. Compare every domain with `target_scope`. Definitions default to the active project. Use a broader domain only when the method genuinely applies there and its use is authorized. If Protocol returns `outside_science_scope`, retain that attempt. A separate local adaptation requires its own scientific basis. Cite the original and the change. With a project restriction keep `project_only=true`.
3. Use `inspect_research(view="study")` for a complete call for a series. For explicit records and typed computation, use `definition="records"` in the same view. The [example](study.json) uses the start and end readings 10 and 14 ms in run.csv. The [series](series.json) adds a reading ending at 13 ms, exactly at the threshold. A separate synthetic control ends at 8 ms. The rule requires step 5 to be true and leaves this backwards interval open. Adapt the question, subjects, sources, definitions and prerequisites to the real evidence. A valid signed displacement may allow either direction.
4. Call `capture_research(category="study", study=...)`. A study takes a subject, workspace files, existing IDs in `use`, new `definitions` with a responsible party, and either `test` or explicit `records`. Omit sections you do not need. Within one request use up to 48 distinct local names and eight checks. Inputs are arrays of role, name or ID, and optional qualifier. Only links and explicit references resolve names. Forward references work. Field contents remain literal. Protocol receives ordinary documents with exact links. An authored definition retains its JSON source and its responsible label as blobs. These are declarations, not signed attestations.
5. In a series, give every case its original label. Each input names a unit or type. A scalar uses an exact rational pair. A constructor uses an array beginning with its name. For a structure supply its fields as an object. Each case produces its own claim, occurrences, argument and assessment. For incomplete observations consider an explicit missing state or separate records. Never fill gaps with invented measurements. Retain exclusions and the basis for transcribing or transforming the source. Save the original with the finding too.
6. For checks select an authorized policy ID or a receiver with a list of the exact definitions permitted in this local evaluation. Discovery makes no grant. No special execution privileges, keys, signatures or policy settings are inferred. Use the individual native operations for restricted inputs, advanced grants, competing judgments or larger investigations.
7. Check `complete` for delivery and `matches` for historical replay. Check each separate result, open task, notice and coverage reason. The study pins only the selected evidence and leaves the working tip alone. Check `review` for warnings about its inputs at authorized project snapshots. This bounded check can miss corrections. Reassess at the appropriate horizon. A successful replay can still leave the question open. Prior assessments listed for the same study may cover other rules. Inspect dependencies before citing. If a call fails, check the returned IDs, failure and queue before retrying. Use `detail="full"` for all generated record IDs.
8. Finish with `record_finding`. For one exact proposition, supply the receipt ID as `assessment` and the corresponding `outcome`. For other evidence list `references` with the actual relationship. A conclusion about several samples needs all relevant receipts, including negative and open results. Report limits and check delivery.

Check validity before reuse. A rule for nonempty populations may return a plausible answer on an empty one unless it checks that condition. Inspect `requires` and the steps it names. If a necessary condition cannot be established, leave the question open. Preserve old definitions when creating a corrected version and cite the change.

Use `test.cases` only for observations from `test.source`. For additional synthetic checks supply `test.controls` with distinct case labels and the same inputs. Omit it when unnecessary. The adapter stores these exact control values in their own JSON blob, reports its ID as `ids.control_source` and labels the control assessments. Inspect the blob as an artifact. The eight checks include controls. The adapter cannot determine whether a transcription is faithful or a caller labeled a control correctly.

### Individual operations

For an original `source-input` or `responsible` blob submitted through Codex, call `inspect_research(view="artifact", head=H, record_id=B)`. Keep `project_only=true` when restricted. The adapter checks the digest against an authorized local submission and reads the bytes from Protocol. Verify the source separately. A responsible label does not prove identity. Use `view="explain"` to trace a native record's links.

Use the convenient Codex categories for notes and host measurements. For the full Protocol vocabulary use these `capture_research` categories.

| Category | Inputs and evidence to retain |
| --- | --- |
| `document` | Supply the exact Protocol `document` with `kind`, `subject`, `scope`, `fields` and typed `inputs`. Preserve qualifications, scientific definitions, argument bindings and the appropriate access descriptor. Host event metadata stays in the queue. |
| `blob` | Supply UTF-8 `text` or an authorized `artifact_file`. The receipt identifies the original bytes. |
| `file` | Supply `artifact_file` for an exact, recoverable file descriptor. Capture is queued up to 16 MiB. For a whole working file up to the lab transfer limit, use `direct=true` and `artifact_file.expected_sha256` for synchronous capture without a queue. On interruption, inspect the archive and retry with the same digest. Record the source, media type and version separately. |
| `policy` | Supply `receiver`, exact `definitions` and optional native `permissions`. Inspect `Permissions`. Nested `limits` and arrays such as `checkers`, `arguments`, `adoptions`, `trial_keys` and `interpretations` have the same structure as in Protocol. Require explicit authority for every grant. |
| `custody` | Append one `artifact_file` with `source`, optional `parent`, `access`, `expected` and `record_wire`. For an atomic batch supply `batch` entries with `id`, `access`, `artifact_file` and optional `position`. Use `linear=true` for one resumable import batch at the sole source tip. |
| `stream` | Append `artifact_file` to `source`, `stream` and `parent`. For a continuation set the exact `append_at`. Preserve `stream_progress` on failure. Retry with the identical file and original boundary. |
| `wire` | Retain a canonical binary record from `artifact_file`. Protocol checks the encoded record. |
| `snapshot` | Supply `source` with optional `roots` and `parents`, or `continue=true` for the sole full tip. Omitted roots select the full inventory. For selected roots, `max_bytes` and `max_steps` can bound that selection. Check the returned `head`. |
| `index` | Use a full `head` and a positive `blocks` allowance. The default is 16. Use `rebuild=true` only for intentional regeneration. |
| `signature` | Only under explicit authorization, supply a configured `signer` alias, exact `record_id` and `head`. Retain the resulting signature ID. Never supply private bytes or a key path to a tool. |

Only document, blob and file submissions use the native delivery queue. Check `local_record`, `pending_local`, `local_retry` and `research_status`. A rejected document is not a receipt. Policy, signature, snapshot, comparison and evaluation commands run synchronously. Inspect the archive before retrying an interrupted operation.

For linear imports keep the original files and ordered requests. Pin a single file with `expected` or `artifact_file.expected_sha256`. Omit `parent` only at the beginning. Continue from each confirmed head. A commit can precede a lost reply. Retry identical bytes and order from the original parent. A confirmed replay has the same batch and head, `replayed=true`, `added=0` and effect `none`. It need not be the latest tip. A changed batch or parent is a different delivery. Stop on a competing tip and inspect the lineage. Never silently fork or advance past an unconfirmed batch.

For a current signature use `assess_research(operation="verify_signature",head=H,signature=S,record_id=R,role=ROLE,scope=SCOPE,public_key=K)` with an independently trusted ML-DSA-44-v1 public key. The same current key format applies to trusted readbacks, witnesses and controllers. Preserve historical Ed25519 material and its identity for archive integrity only. Never promote an archived key to current trust or infer an event, signing time, independence or authorization from a signature. Check the applicable policy, horizon and notices.

Keep scientific content in the Protocol documents. A definition can express a unit, criterion, transformation, proof obligation, relation, evaluator or bounded portable program. Bind its exact source, responsible party, input types and dependencies. Keep a consistent subject and scope where a rule requires them. Use `permissions.arguments`, `selectors`, `relations`, `mappings`, `auditors` and `procedures` for explicit grants. For example, `wasm` accepts `[[ID,{"fuel":10000,"pages":2}]]` and `machines` accepts `[[ID,50]]`. Each grant requires explicit authorization. Use `judgment`, `synthesis` and named `interpretations` as warranted. Preserve the distinction between primary and alternative interpretations.

- In a study, `compute=["value"]` returns the native value. To report in a chosen unit use `compute=[{"record_id":"value","unit":"ms"}]`, where both names bind to the corresponding records. Protocol applies the selected policy and checks the conversion. Check the exact value, unit, source links and notices. Use the relevant computation and unit IDs from `finding.references` when available. Reserve assessments for receipts checking the proposition. To check the value again use `assess_research(operation="compute", head=H, policy=P, record_id=V, unit=U)` with the original computation head and exact IDs.
- For a claim, use `operation="assess"`, `head=H` and an `AssessmentQuery` in `request` with `target`, `arguments`, `policy` and `budget`. Request `explain_warrants=true` for the contributing evidence. A typed judgment can have no scalar result. Inspect the actual judgment, synthesis, interpretations, limits and open tasks.
- For independent questions at one full head with structured sessions, use `assess_research(operation="assess_session", head=H, requests=[Q1,Q2])`. Supply up to eight queries. Read each `frames` entry in input order. Inspect the receipt and CLI status or failure. A rejected request leaves other receipts intact. If `stream_error` or `unconfirmed` indicates an interruption, inspect the archive before retrying.
- For a defined rule in one context, use the same `subject` and `scope` on the claim, argument and input occurrences. Link the claim, admitted rule and parameter-qualified inputs. For genuinely different contexts, preserve them and use an admitted mapping or leave the inference open. A successful computation on one input alone does not establish a claim about a different subject.
- For a formal proof, use a closed typed goal and a `defined-rule` checker. Add the `goal-type` link with the field name when the goal uses a named field. Check admitted assumptions, the result type, the resource grant and unfinished checks. An exhausted budget can leave the proof open. An explanation alone cannot establish the goal.
- Use `operation="replay"` and `record_id` to reproduce an earlier assessment. Check `matches` and any limitations. For a correction, inspect `view="impact"` with the notice, later head and receiving policy. Keep the request and full report together. Compare `policy_applied` with the requested policy and check authority separately. The effective `budget` bounds steps and `byte_limit` bounds logical reads. A refused read discards classifications. Retry the whole request at the same head within the authorized allowance. A step stop leaves an unscanned suffix. Neither stop certifies that a source is unaffected. A scoped view hides other scopes and can withhold `bytes_read`. Distinguish affected, uncertain and excluded uses. Reassess the exact prior receipt at a later `head` with `operation="reassess"` and any additional `arguments`. Check the successor and carried tasks before recommending reuse. Never count multiple versions of one finding as independent evidence.


Use `view="custody_head"` and `head` to inspect a lineage. Set `manifest=true` for the snapshot manifest. Use `view="custody_receipt"` with `record_id` for a locally retained structural receipt. A custody trace identifies structural dependencies and corrections. Scientific standing requires an assessment.

Bind the advertised measurement profile for coordinate-dependent corrections. Check `authored_text` separately from typed reports. Inspect `relation_problems`, `relation_operations` and coverage reasons. Replay computes a past receipt. A later notice can still require reassessment. For an independently authorized signed readback use `assess_research(operation="verify_execution",head=H,policy=P,plan=M,signature=S)` and check the execution status. A failed or interrupted attempt may consume resources without producing an observation.

## Evaluate a proposed improvement

Ask whether a new method or selection procedure works on new material. Preserve the previous version, observed weakness, change, actual resources, prior outcome access and relevant exclusions. Keep genuinely unseen evidence separate. Assess both practical impact and failures under the same conditions. Equally sound results at lower cost can count. An untested procedure or a favorable result after tuning remains exploratory.

Use `compare_research(rule=...,head=H,policy=P,controller_key=K,request=R)` only for the corresponding registered comparison. Supply the independently trusted public key. Both rules require explicit selection.

- `defined-study` checks a protected trial under its registered design, control and reported resource limits. Check held-out cases, exposure and completeness. A changed candidate needs fresh cases. Keep an exploratory continuation labeled.
- `evidence-comparison` evaluates specified signed inputs under the chosen validator and criterion. It cannot establish independent control, concealed outcomes or matched resources by itself. Never switch rules to turn an unsuccessful trial into a success.

Read the decision, reported criterion, costs, unknown values and status. `seal=true` requests a full local snapshot for immediate readback. A readback error is separate from the comparison itself. Preserve evidence of actual method use and later contradictory observations.

For `review_research(request=R)` inspect `ReviewRequest` and `Case`. A completed study can supply a starting `review_request` excluding synthetic controls. Specify horizon, policy, cases and actual standing requirements. `commitment` can bind a cutoff, plan, exact inputs and concealed roles. Cases can identify additional inputs, a group, an origin common to all arguments or an origin map, attestations and a condition. Check `argument_origins`, independence and every row's rejection. A missing commitment establishes no prospective cutoff. Use historical standing only for an explicitly historical question.

## Work in a shared archive

Two agents can use distinct Codex threads and the same enrolled workspace, journal and lab. Keep one `evidence.nao`. Use unique study identifiers and cite the same question, definitions and sources by ID. Check each `local_record` and any pending delivery. Coordinate the final full snapshot after both contributors finish. Verify all expected IDs at that head and inspect errors, missing inputs and duplicate source coverage. Separate inventories from selected roots can coexist with the full tip. Do not assume that a working tip includes later unsealed writes.

## Transfer evidence locally

The `exchange_research` operations below use the lab's local exchange directory. Choose new plain filenames. Never upload, sign or change grants implicitly.

- For `preview` or `extract` choose `head` with exactly one selection of `roots`, `members`, `omit` or explicit `full=true`. Review fields and identity metadata. Supply `receipts` for replay and follow all disclosure pages. `extract` needs a new `.nao` filename.
- Use `open` with `file` and an independently known `expected_head`. For `merge` supply `sources=[{"file":"sample.nao","expected_head":"H","receipts":["R"]}]` with actual IDs. Each source is staged and verified before one atomic merge. Select `members` only for a single source. Check gaps and missing histories even with `allow_partial=true`. `join` takes explicit local `heads`.
- `trace` takes pinned `sources` without receipts and a `record_id`. Optional `corrections=true` and `trace_budget` control the structural search. Preserve source errors.
- `recover` with `head`, `descriptor`, `bytes` and `file` restores an entire file. For a stream use `stream` and `offset` in place of `descriptor`. `show` with `head`, `record_id` and `file` publishes verified member bytes. For a source reconstructed from occurrences see [Evidence operations](evidence.md).
- With explicit signing and disclosure authorization, `project` takes a replayable assessment `record_id`, `head`, `file` and configured `signer`. Use `selection` for named values and a `selected-fields` signer, or `registered=true` for a registered projection signer. Each selected path contains its entire subtree. Keep the private mapping in the source archive. A later full inventory containing the mapping can have incomplete notice coverage. Preserve any `input_unavailable` rejection. Verify a disclosed equation under an independently admitted policy with `assess_research(operation="verify_disclosure",head=H,policy=P,record_id=projection,signature=attestation)`. This checks only the disclosed computation.
