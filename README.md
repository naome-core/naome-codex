# NAOME Codex

**This draft uses the local release candidate for [NAOME Protocol 0.1.21](https://github.com/naome-core/naome-protocol/commit/9619f738967fb2315603d747a7a9e720616bb5d5), tree `078dd10a4312ecedf0cbdc651583c18876beb517`.** The current artifact pin covers macOS ARM64. Linux and Windows packages for this exact revision are pending. Use the matching offline package in an isolated profile. Release qualification requires exact published platform assets and tests for those assets. See the [Protocol draft](https://github.com/naome-core/naome-protocol/pull/39).

Before Protocol 1.0.0, releases do not promise backward compatibility or built-in migration. Keep incompatible archives and journals untouched with their matching reader. For new evidence, start a separate local profile or configure separate paths for both the configuration and the journal. This adapter does not migrate files, redirect pending entries or change permissions to make an older lab usable.

## First use

Install the plugin in a local Codex profile. Research recording starts disabled. The workspace owner can approve one existing workspace by adding its absolute path to the `approved_workspaces` list in the local `config.json`. Use the repository root for a Git project. Read the [storage and controls](#storage-and-existing-installations) before approving.

```json
{
  "approved_workspaces": ["/absolute/path/to/research-workspace"]
}
```

Open that workspace in a writable Codex chat and check `research_status(view="recording")`. When it reports `setup_approved`, ask Codex to prepare the approved lab with `retry_research_delivery`, or let the first authorized capture prepare it. Each separately approved workspace gets a private lab in local application data. The one-time approval is consumed when the workspace identity and lab are registered. Lookup and status work without creating research records, a journal, an archive or a runtime.

- Linked Git worktrees use the approved repository's enrollment. A nested repository is a separate project. A folder rename can retain the original registered identity on the same filesystem.
- The [research skill](plugin/skills/naome-lab-research/SKILL.md) guides the agent to consult earlier work and preserve selected reusable findings in an approved lab. In managed workspaces, one exact and unambiguous match on question and method can reuse prior confirmed context. Use `new_question=true` when identical wording describes separate work.
- Codex supplies the workspace, thread and turn at invocation. If it omits the workspace, the adapter asks the local host for the thread directory without reading conversation turns. The plugin registers no lifecycle hooks. Selected evidence and search results enter the active Codex conversation as tool data.
- Codex read-only turns block setup, repair and other writes. Use the local recording pause for a setting that persists across chats. A no-save instruction in chat directs the agent to skip saving for that task. Codex tool activity can show which operations were invoked.

## Installation

The local marketplace builder supports Apple silicon macOS, x86-64 GNU/Linux and Windows x64. The current Protocol pin limits package assembly to the platform with a verified release asset. In Codex, add the extracted marketplace folder and install Naome. The equivalent CLI commands are

```sh
codex plugin marketplace add /absolute/path/to/marketplace
codex plugin add naome-codex@naome-local
```

Approve the workspace locally before recording. Git is optional for ordinary work and required for captures of historical Git revisions.

Developers using a source checkout as the marketplace need Python 3.9 or later as `python3` and the pinned `nao`. An unbundled source checkout can download the fixed public Protocol release only if the owner sets `allow_download` to true. The installer sends no research data and verifies both package and executable SHA-256 digests. A bundled build uses its local verified asset. An incompatible executable reports `protocol_mismatch`. Supply the pinned executable and use an explicit retry to finish interrupted setup.

Build an offline local marketplace into a new directory with `python3 scripts/package_plugin.py /path/to/marketplace`. For a desktop marketplace submission draft, choose a new `.zip` destination and add `--submission-zip`. Use `--cache` for pre-downloaded archives and `--offline` to require cached inputs. The builder verifies [standalone CPython](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215) and Protocol. The package includes the runtime dependencies and notices. Run `tests/offline_package.py` or `tests/submission_package.py` against the corresponding output on the intended platform. Both packages generate their MCP tool catalog from the source schemas. Desktop Marketplace distribution requires [approved local MCP submission access](https://developers.openai.com/plugins/deploy/desktop-only) and completed publisher review.

On a slow first launch, Codex may start a turn before the tools appear. Reopen the local chat and check `research_status(view="recording")`. If a write was already attempted, check its receipt and pending delivery before submitting it again. For a CLI profile that needs the initial catalog to wait for optional servers, see `mcp_optional_startup_grace_ms` in the [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

## Storage and existing installations

On macOS, the default data directory is `~/Library/Application Support/NAOME Codex`. Windows uses `%LOCALAPPDATA%\NAOME Codex`. Linux uses `naome-codex` under the XDG configuration, state and data roots. The profile contains `config.json`, `journal.sqlite`, managed archives under `Archives` and private executables under `Runtime`. A custom `NAOME_CODEX_CONFIG` places automatic archives and executables next to the configuration.

Keep older profiles and their matching reader for recovery. When a managed workspace predates the recorded approval required by this release, use its original profile and reader. The plugin never rewrites an existing archive to enable a new release. Manual enrollment records an explicit choice of workspace and destination.

Use `recording_paused: true` in the profile or a project to stop new writes and delivery. Stored findings stay readable within the existing grants and queued records keep their original destination. Use `excluded_workspaces` with absolute paths to block the plugin in a workspace and its descendants. Remove a project entry to withdraw its configured access. Changing the pause or access settings leaves retained records in place.

The queue retains accepted text, selected bytes, provenance and delivery status on the local device. Once Protocol confirms delivery, the journal retains the receipt and releases the pending bytes. The local archive retains committed evidence until the archive owner disposes of it. Review storage and retention separately from access controls. The plugin does not expire records or delete archives automatically. Keep the original profile and queue together when troubleshooting a missing archive.

To allow Codex to create an empty workspace and its private lab, set `provisioning.allow_project_creation` to true in local settings and explicitly request `create_project`. The workspace parent defaults to `~/Documents/NAOME Projects`. The settings `provisioning.workspace_root` and `provisioning.archive_root` can choose other parents. Repeating the same managed project name returns its verified original workspace and archive.

For manual enrollment, provide the workspace and lab directory containing `evidence.nao`. This example shares one lab between two projects and isolates a third.

```json
{
  "nao": "/absolute/path/to/nao",
  "projects": {
    "engine": {
      "workspace": "/absolute/path/to/engine",
      "lab": "/absolute/path/to/shared-lab",
      "shared_research": true
    },
    "viewer": {
      "workspace": "/absolute/path/to/viewer",
      "lab": "/absolute/path/to/shared-lab",
      "shared_research": true
    },
    "private": {
      "workspace": "/absolute/path/to/private",
      "lab": "/absolute/path/to/isolated-lab"
    }
  }
}
```

To initialize an archive for manual enrollment, run `nao --db /absolute/path/to/shared-lab/evidence.nao init`. A project key also identifies its archive scope by default. To rename an enrollment, set `archive_scope` to the previous identifier so the archive, journal receipts, and chat routes stay accessible. Linked Git worktrees share their repository's enrollment.

### What gets shared

In the example, the owner explicitly grants `shared_research` on both `engine` and `viewer`. Both projects must also select the same physical lab. This allows lookup across their approved scopes. Each project writes in its own scope. Managed projects remain private to their approved workspace.

- Use `automatic_research: false` on a project or a named lab to disable routine topic lookup, citation and finding capture. Explicitly requested tools retain the project's other grants. Use `recording_paused` to disable all writes.
- Tool requests retain the project identity, lab, Codex thread and turn for write routing and evidence provenance. Reads alone do not add journal routes. The plugin keeps the delivery queue and evidence archive local. Codex receives selected tool results as part of the task.
- Restrict new research to non-sensitive inputs. Omit credentials, health information, payment card information, government identifiers, raw conversations and other private data. The plugin rejects common restricted patterns and fields before accepting the input. Automated checks cannot reliably classify every document or unstructured passage. Use only material independently cleared for this purpose.
- Before a binary selection or incoming `.nao` file can be accepted, the owner must review those exact bytes and configure their SHA-256 in `approved_opaque_sha256` for this project. The tool request cannot grant itself that approval. A digest identifies bytes. Content classification still belongs to the owner.
- The native Codex marketplace can forward `NAOME_CODEX_CONFIG` and `NAOME_CODEX_STATE`. Use the standard platform locations with the portable package. Cross-project Codex receipt searches require the same journal. A permitted Protocol snapshot can also contain records from other clients.

### Archive requirements

Use one regular `evidence.nao` per lab directory. Protocol checks the archive layout. The adapter verifies the release, specification ID, profile and CLI contract with `nao describe --capabilities`, uses `--full-ids` and reads structured command reports. Incompatible, missing and temporarily unavailable destinations have distinct diagnostics. Do not rename an old file to provision a lab.

Workspaces created from local approval or through `create_project` enable native operations on their own dedicated archive. Manual enrollments use the grants recorded for their labs and approved views. To give an agent access to the whole selected archive, add `protocol` beside `lab` in a single-lab project or beside `directory` on an individual lab. Enable this only where the agent may read all Protocol-permitted scopes and append native records. Other projects and labs remain subject to their own configuration.

```json
{
  "workspace": "/absolute/path/to/project",
  "lab": "/absolute/path/to/lab",
  "protocol": {
    "archive_access": true,
    "exchange_directory": "/absolute/path/to/local-handoffs",
    "max_transfer_bytes": 1073741824
  }
}
```

The optional exchange directory defaults to `exchange` inside the lab. Keep it separate from private keys, live archives and automatically shared folders. The transfer limit bounds the aggregate physical size of incoming files. The Protocol limits on bytes and steps apply separately. A lab can pin its executable with `"archive": {"directory": "/path/to/lab", "nao": "/path/to/nao"}` in place of its `directory` property. The same exact release contract applies.

### Switch projects or labs

To read another mutually approved project in the same lab, ask Codex to pass its enrolled name as `project`. To read an entitled lab in the active project, pass the enrolled `lab`. These arguments apply to that read. Codex records evidence in the project where the workspace is enrolled. Folder names can differ from enrolled names. If a project filter is rejected, check the active workspace with `research_status` before retrying.

For a project with multiple labs, replace `lab` with `labs` and optionally set `default_lab`.

```json
{
  "workspace": "/absolute/path/to/project",
  "default_lab": "A",
  "labs": {
    "A": {"directory": "/absolute/path/to/a"},
    "B": {"directory": "/absolute/path/to/b"}
  }
}
```

To record in a particular lab, ask Codex to call `select_lab` before recording evidence. Use `remember: true` to keep the selection as that chat's default. The selected lab stays bound to that turn. Pending entries retain their original archive when another turn changes labs. If a lab is removed from the configuration, its entries remain queued until it is enrolled again.

## Find and check evidence

The journal records routing, evidence selected for delivery, pending payloads and receipts. Protocol searches the authorized evidence. A hit can identify a useful control, a negative result, a superseded method or an unresolved notice. Inspect the sources, the researcher's interpretation and the status of any independent check separately.

| Task | MCP request |
| --- | --- |
| Find earlier work in the lab | `lookup_research(topic="calibration drift", alternatives=["zero offset"])` |
| Search plans, methods and decisions | `lookup_research(topic="calibration", methods_only=true)` |
| Inspect an approved inventory or a confirmed receipt | `lookup_research(query=R)` with the full ID |
| Ask Protocol for a structured search | `lookup_research(head=H, search={"filter":{"field":{"path":["steps"],"test":{"range":{"min":100}}}}})` |
| Enumerate readable records, including counts of exclusions | `inspect_research(view="inventory", head=H, budget=512, filter={"kind":"occurrence"})` |
| Inspect the actual document | `inspect_research(view="record", head=H, record_id=R)` |
| Recover a study's context | `resume_research(question=Q, plan=P, include_workflow=true)` |
| Review the evidence behind multiple local findings | `inspect_research(view="evidence", record_id=A, against=[B])` |
| Check a previous research decision | `inspect_research(view="revisit", head=H, policy=P, record_id=D)` |

In a methods-only search, a keyword matching the method of a saved finding returns the method's own ID. Use `inspect_research(view="record", record_id=R)` to check the plan and its dependents. Ordinary topic search still groups matching parts of a finding under its conclusion or saved observation.

Use `project_only=true` when scope is explicitly restricted. `project` narrows results to one enrolled name without suppressing required cross-project checks. `source="codex_archive_receipts"` requires confirmation in the journal. With an approved `search_head`, automatic discovery respects that inventory. In its absence the adapter seals selected receipt roots and their inputs. For grouped discovery in an authorized project it can seal 32 of those roots together. Individual recovery pins remain unchanged. No full working tip is advanced by this optimization.

An exact record ID in a topic or its alternatives takes priority over broader text matches. A scoped miss leaves other inventories unexamined. Compact findings show the first citation and count any additional sources. Use `detail="full"` for the whole list. In `inspect_research(view="evidence")`, a completed observation retains its own citations under `evidence`. The saved `reference_heads` identify the inventories cited at capture. When a visible source is checked at a different inventory, `checked_reference_heads` identifies that later or historical check. Compare `shared_inputs` before treating results as independent.

Treat a miss as a bounded observation. A time limit, omitted source, correction or permission can prevent complete coverage. For an authorized archive-wide search use an explicit horizon and native `search`. Continue with the same full head, query and `after` even when a page has zero matches. Keep visibility gaps from every page and restart after access changes. Use `since` inside the query for changes between snapshots.

For repeated work at a stable pin, `capture_research(category="index",head=H,blocks=16)` builds a local index in bounded steps. Repeat at the same head on `continue_index`. Use `require_index=true` with native search to rule out inventory fallback, or `scan=true` separately to compare. Neither an index nor a first-page miss establishes completeness.

Use `inspect_research(view="custody_verify",head=H,request={"members":[R,B]})` to check selected records and original payloads against an independently obtained pin. Set `limit`, `max_bytes` and `max_steps` per page. Continue with the returned `after` object inside `request`. Account for unavailable inputs even when every input was selected. Check source content and later corrections before using a claim. A current ML-DSA-44-v1 signature binds a statement to the supplied key. It leaves event time and current authorization open. Historical Ed25519 signatures serve archive integrity only.

For typed fields, structural links, exact numbers, short reference expansion and custody histories, see [Protocol operations](plugin/skills/naome-lab-research/references/protocol.md).

## Research on methods and workflows

When a quick, low-risk check can resolve the user's question with available data and existing permissions, the plugin guides the agent to carry it out and preserve the evidence under the recording rules. For example, the agent can compare matching entries in two local logs, report an exception and leave a causal explanation open. It should skip redundant or unrelated work and stop when the answer is clear or the evidence runs out. A larger run or an external action requires its own authorization. This guidance adds no background execution.

An agent can study its own method, the rule by which it chooses a method and the cost of obtaining new evidence. It can revise any of them. A qualitative study may preserve competing readings, source criticism and the reason a decision remains open in ordinary language. There is no prescribed scientific sequence, score or winner.

- Read earlier limitations, failed trials, alternative explanations and the latest corrections. For a method found in `science.plans` or `science.methods`, inspect its exact revision and prerequisites with `inspect_research(view="study", head=H, record_id=R)`.
- For a reproducible procedure, `capture_research(category="study", study=...)` accepts a plan and later observations under an explicit policy. It can preserve a revision link, measured outcomes, scripts, checks, prior exposure and open work. Use `inspect_research(view="study", definition="checker")` for a checker with alternative interpretations.
- `propose_research` can generate alternatives. `investigate_research` accepts Protocol's `ResearchStep`. The agent can test applicability, choose between alternatives, record an actual observation, revise a strategy, reconsider a prior decision or leave the question open. A decision alone grants no permission to act. `view="revisit"` asks Protocol to recheck the trace at a selected horizon.
- `assess_research` supports individual and batched assessments, computation, signed evidence verification, replay and reassessment. `review_research` checks submitted evidence against the receiver's conditions, including origin, commitment and independence. Inspect every rejection.
- `compare_research` requires an explicit rule. Use `evidence-comparison` for named signed evidence. Only a `defined-study` checks protected trial conditions and reported resources. Retain the incumbent, competing approaches, costs and failures. Check generalization on fresh evidence before claiming an improvement.

See [Study design](plugin/skills/naome-lab-research/references/studies.md) for a qualitative example and a decision with an observation. See the [evidence guide](plugin/skills/naome-lab-research/references/evidence.md) for exact file selection, limits and measurement checks.

## One archive, multiple contributors

Use the same lab directory, configured project scope and shared journal with separate Codex thread identities. Contributors can cite the same previously confirmed question and write their own records and files. Assign distinct cases. Check local confirmations and any outstanding delivery before sealing a common inventory. Verify that every expected input, record and source is readable at the final head. Two analyses of the same observations still share evidence.

Use `capture_research(category="document",document=...)` for a native document and `category="file"` for a queued workspace input up to 16 MiB. For larger inputs add `direct=true` and `artifact_file.expected_sha256`. This writes a complete Protocol file synchronously up to the lab transfer limit (default 1 GiB). It has no retry queue. Check the receipt and repeat only with the same digest if interrupted. Keep a file's descriptor as an input of the record that interprets it. For verified bytes choose `exchange_research(operation="recover")` or `operation="show"`.

For a resumable import use `category="custody",linear=true` with a pinned file or ordered batch. Retain the originals. After a lost reply repeat the identical request from its original parent. Protocol identifies a confirmed replay by batch and head with zero additions. Continue from the confirmed checkpoint. Keep changed deliveries separate and review a stream's committed prefix before retrying.

For a separate local handoff preview a deliberate disclosure, verify it in the emitted file and use an independently obtained pin. `exchange_research(operation="merge",sources=[...])` verifies each staged file before one atomic multi-source merge. `operation="trace"` checks structural dependencies across pinned files. Signing a selected disclosure with `operation="project"` requires explicit authorization and a configured alias with the matching role and scope. The private mapping stays in the source archive and can limit later checks of full inventories. See [local transfer](plugin/skills/naome-lab-research/references/protocol.md#transfer-evidence-locally).

## Capture and cards

### Save evidence now and finish later

Use `stage="observation"` with title, question, method, observation, sources and relevant artifacts. Leave out the verdict and summary. The observation can include limits and a next check. Its confirmed ID can be used after the source file has been removed. To finish the investigation, pass `title`, `continue_from` set to the observation ID, `summary` and `limits` to `record_finding`. This deposits a result linked to the saved evidence, question and plan. Any additional `artifacts` supplied at completion attach directly to the result through `source-input` links and appear as `attached_to="result"` in lookup. The observation and its original inputs remain unchanged.

For follow-up evidence in the same project and lab, pass `continue_from` with a confirmed local observation, result, question or plan, and include the new observation and sources. A preceding observation or result becomes a reference. A supplied method adds a new plan. Without it, a matching existing plan is required. Starting from a question alone requires a method. Use citations for other projects. For example, `references=[{"record_id":R,"relation":"calibration used"}]` or `references=[{"record_id":R,"relation":"contrary evidence"}]` records the author's description on the Protocol edge. Proximity in a search never creates a citation.

Compact confirmations include the confirmed record, pending count and attachment count. The count describes archived occurrences, not completeness. Use `detail="full"` for all record IDs and attachment metadata. An unconfirmed write preserves partial acknowledgments and retry information. The local queue can recover observations already submitted, including before a conclusion exists. Work that was never submitted remains outside the archive.

When saving a supported `measurement_file` or finishing a confirmed reading with `continue_from`, the same call may include a separate `assertion`, for example `{"difference_above":15,"unit":"ticks"}`. The original finding and the optional reading check have independent outcomes. Inspect `reading_check` for the confirmed claim and review, any replayed assessment, rejection or deferred check. A rejected assertion does not erase the observation. A matching scalar is checked against its reading. Only an actual Protocol assessment supplies a replay receipt. Do not equate any of these checks with verification of the full authored conclusion.

Keep a strict threshold unchanged when testing a negative result. Set `outcome="refuted"` when the measurement refutes that proposition. A failed or incompatible check leaves a separate, linked notice when the proposed claim cannot be confirmed as reported. Pending checks and conflicting conclusions require review on subsequent lookup. Earlier snapshots retain their historical meaning. Unstructured prose alone cannot be checked this way.

### Record a completed finding

Use `continue_from` with new observations and `relation` to identify a follow-up, replication, counterexample or correction on the same question. Use `counterevidence` to disagree without changing an older finding's standing. Only `correction` issues a correction notice in this workflow. Provide `change` to explain the revision. The original remains readable in its historical inventory. Look for `follow_ups` when revisiting a result. For a different question, cite earlier work through qualified `references`.

For a new finding from ordinary work, the agent can call `record_finding` once with these fields. List earlier work in `references`. If omitted, standalone full record IDs in `sources` are interpreted as citations and checked for visibility in a participating scope of the same lab. An explicit list takes precedence, including an empty one for literal examples.

```json
{
  "title": "Repeated index builds",
  "question": "Why was the second search slow?",
  "method": "Run two searches against the same fixture and trace index construction.",
  "observation": "The constructor ran twice before the change and once after it.",
  "sources": ["tests/search.py::test_two_queries at fixture revision 2"],
  "artifacts": [
    {"file":"src/index.py","revision":"HEAD","lines":[10,28]},
    {"file":"src/index.py","lines":[10,30]},
    "tests/search.py"
  ],
  "summary": "Reusing the index removed the second build in this fixture.",
  "limits": "One fixture on one host. No latency measurements.",
  "next_check": "Check invalidation after edits."
}
```

This example writes a linked Question, Plan, Occurrence and Derivation, plus one source occurrence per attachment. All are labeled retrospective. Each source links to its archived payload. The result carries an authored evaluation, descriptive by default. A formal claim needs its own appropriate check. Optional `references` cite existing records from participating scopes. An optional `measurement_file` retains exact measurement bytes. Use `capture_research` for prospective plans, structured assertions, corrections and native inputs.

### Delivery and search recovery

The finding and all selected bytes enter the local journal in one transaction. Protocol acknowledges each record separately. Repeating the same finding and file revision in one turn returns the same IDs. A confirmed `local_record` identifies the result. A pending finding stays with its original project and lab.

- Topic lookup can report `pending_findings` and `pending_snapshots`. An accepted write can retry earlier findings in the same project and lab.
- Use `retry_research_delivery` for the chat's queued writes, reviews and missing search snapshots at their original destinations.
- Use `retry_research_delivery(project_pending=true)` for a bounded recovery across chats in the current project and lab. Use `findings_only=true` when only accepted findings need recovery. Recording pause and Codex read-only mode prevent recovery.

A confirmed deposit can still report `snapshot_error`. The selected snapshot includes the record and its transitive inputs, with a default budget of 64 MiB and 16,384 steps. `pending_snapshots` counts confirmed roots still awaiting a search snapshot separately from undelivered writes. A search can miss these records. Inspect a known ID directly with `inspect_research(view="record", record_id=R)`. Recovery retries the snapshot without depositing the record again or advancing the working tip. An approved `search_head` continues to determine visibility.

For a `byte_limit` on a long chain, a retry such as `retry_research_delivery(findings_only=true, max_bytes=134217728)` allows 128 MiB per missing snapshot. For a `step_limit`, use `max_steps`. Both budgets apply only to snapshot repair during that call. Check the remaining count. The time and batch limits still apply.

Use `research_status` for the local queue and `research_status(view="recording")` to check readiness silently. Report the observed access and queue state. A readiness check does not perform an end-to-end write. Create a test entry or open a card only on explicit request. Use `show_research(view="recording")` for a status card or `show_research(record_id=…)` for a finding. A recording card always uses the current workspace. If supplied, project and lab labels must match that selection exactly. Cards show the content, measurements, uncertainty and open checks. Agent tools retain provenance, identifiers and technical diagnostics.

For traceable findings, cite upstream records with explicit relations. A check of measured values cannot prove the suitability of the instrument, study design or sampling. Keep the actual evidence, any unverified transcription and the proposed interpretation separate. For prose and evidence attribution see [Scientific writing](plugin/skills/naome-lab-research/references/writing.md).

## Verify

The [CI workflow](.github/workflows/python-ci.yml) lists the full suite. Set `NAO_TEST_BINARY` to the absolute path of the pinned release if it is absent from PATH. These representative tests create disposable workspaces.

```sh
python3 tests/runtime_contract.py
python3 tests/first_use.py
python3 tests/archive_search.py
python3 tests/receipt_snapshots.py
python3 tests/shared_archive.py
python3 tests/archive_transfer.py
python3 tests/investigations.py
python3 tests/protocol_methods.py
python3 tests/native_research.py
node tests/research_card.mjs
```

`python3 tests/codex_host.py /path/to/codex` checks tool discovery in a temporary Codex profile. `python3 tests/codex_workflow.py /path/to/codex /path/to/marketplace` uses scripted replies through the real host to verify installation, delivery, reuse and checks. This tests the integration. A separate study with independent agents and held-out tasks is needed to measure scientific benefit.
