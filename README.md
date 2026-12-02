# NAOME Codex

NAOME Codex creates research projects and records, searches, and displays evidence in local NAOME Protocol archives. It uses Python 3.9 or later on macOS (Apple silicon), Windows x64 or Linux x86-64 and the standalone [`nao` v0.1.12 CLI](https://github.com/naome-core/naome-protocol/releases/tag/v0.1.12). Recording and ordinary archive reads work without NAOME Network.

Hooks and the MCP server both launch `python3` from the Codex process PATH.

## Windows setup

1. Install Git for Windows and Python 3.9 or later. The plugin launches `python3` from PATH. In PowerShell, verify that `python3 --version` starts the interpreter. The Python Install Manager provides this command through its app execution aliases. Restart Codex after changing PATH or aliases.
2. Download the **Windows x86-64 MSVC** ZIP and its SHA-256 file from the [Protocol v0.1.12 release](https://github.com/naome-core/naome-protocol/releases/tag/v0.1.12). Verify the ZIP with `Get-FileHash`, extract it, and put the directory containing `nao.exe` on PATH or set its absolute path as `nao` in the configuration.
3. Add this checkout as a marketplace, install the plugin and approve the hooks as described below. In PowerShell use a Windows path, for example `codex plugin marketplace add "C:\Research\naome-codex"`.
4. Ask Naome to create a project or enroll an existing workspace. Windows stores configuration, the journal and managed archives under `%LOCALAPPDATA%\NAOME Codex`. To enroll manually, create `config.json` there using absolute paths such as `C:/Research/work` and `C:/Research/lab`. Managed workspaces default to `NAOME Projects` under the user's Documents directory.

## Linux setup

Install Git, a Python 3.9+ interpreter available as `python3`, and the x86-64 GNU/Linux Protocol CLI. Verify the archive against the SHA-256 file in the [v0.1.12 release](https://github.com/naome-core/naome-protocol/releases/tag/v0.1.12) and put the extracted `nao` on PATH. Install the local marketplace and approve the hooks in Codex.

Linux keeps `config.json` in `$XDG_CONFIG_HOME/naome-codex`, the journal in `$XDG_STATE_HOME/naome-codex`, and managed archives in `$XDG_DATA_HOME/naome-codex/Archives`. The default base directories are `~/.config`, `~/.local/state`, and `~/.local/share`. If only a pre-release Linux config exists under `~/Library/Application Support/NAOME Codex`, the plugin continues using that installation.

## Create a project

Ask Naome to create a project with a short name such as `calibration-study`. The `create_project` tool creates a workspace under `~/Documents/NAOME Projects`, initializes its `archive.sqlite` in the plugin’s `Archives` directory, and enrolls the workspace. Open the returned workspace in Codex to record evidence. Repeating the same managed project name returns the original workspace and archive. Optional `provisioning.workspace_root` and `provisioning.archive_root` settings override the parent directories.

## Use in Codex

1. Make the standalone `nao` executable available on the plugin's PATH or set its absolute path in `config.json`. Find this file under `~/Library/Application Support/NAOME Codex` on macOS, `%LOCALAPPDATA%\NAOME Codex` on Windows, or the Linux config directory above. To enroll an existing workspace, specify its working directory and the lab directory containing `archive.sqlite`.

   ```json
   {
     "nao": "/absolute/path/to/nao",
     "projects": {
       "research-project": {
         "workspace": "/absolute/path/to/project",
         "lab": "/absolute/path/to/lab"
       }
     }
   }
   ```

   To initialize an archive for manual enrollment, run `nao --db /absolute/path/to/lab/archive.sqlite init`. A project key also identifies its archive scope by default. To rename an enrollment, set `archive_scope` to the previous identifier so the archive, journal receipts, and chat routes stay accessible. Linked Git worktrees share their repository's enrollment.

2. Add the repository as a local marketplace. Install **Naome** in Codex desktop or use the Codex CLI.

   ```sh
   codex plugin marketplace add /absolute/path/to/naome-codex
   codex plugin add naome-codex@naome-local
   ```

3. Review and trust the bundled hooks in **Settings → Hooks** or **Review hooks** in the Codex composer. Open or resume a local Codex session in the workspace. If Codex marks the hooks as modified after a plugin upgrade, review and approve them again. Send a new message so the prompt hook can supply that turn's lab token.

### Upgrade existing projects

For a project created by an earlier release, replace its `"mode": "local"` or `"mode": "network"` setting with `"managed": true`. Keep the enrolled workspace, archive scope, lab directories and snapshot pins. If provisioning uses `node_root`, rename it to `archive_root` while keeping the directory.

Protocol v0.1.12 opens v0.1.11 archives in place. Keep their existing workspace enrollment, archive path, scope and snapshot pin. Keep the original CLI for exact replay of older receipts as described in the [Protocol upgrade notes](https://github.com/naome-core/naome-protocol/releases/tag/v0.1.12).

For an older archive that the current CLI cannot open, keep it at its original path with its matching executable and snapshot. Check `research_status` in chats with outstanding writes and flush them with the matching CLI.

1. Install the v0.1.12 binary at a separate path. Create a new lab directory and run `/path/to/nao-v0.1.12 --db /path/to/new-lab/archive.sqlite init`.
2. Keep the workspace, project scope and journal. Enroll the new lab with its own binary as shown below and make it the default for new work. Keep the previous directory enrolled with its matching CLI for historical searches and retries. In chats with a remembered lab, select the new lab before recording and use `remember: true` to keep that selection.
3. To search the native archive inventory, create and approve a snapshot of the new archive and configure its `search_head`. Keep any previous head with its original lab. Without a snapshot, `lookup_research` can still search confirmed Codex receipts. Use the matching CLI to inspect the original evidence in a historical archive.

A lab with an `archive` object uses that absolute `nao` path for writes, retries, searches and managed-project checks. A lab with a top-level `directory` uses the global CLI. Install the updated plugin before using pinned archives.

Some v0.1.9 archives map an earlier snapshot ID to a new ID for the same inventory. To check an old pin, run `nao --db /path/to/old-lab/archive.sqlite discover OLD_HEAD --budget 1` with that lab's v0.1.9 executable. If the returned `head` differs, verify the archive's historical mapping and use the mapped ID as that lab's search pin.

```json
{
  "workspace": "/absolute/path/to/project",
  "default_lab": "current",
  "labs": {
    "current": {
      "archive": {"directory": "/absolute/path/to/new-lab", "nao": "/absolute/path/to/nao-v0.1.12"}
    },
    "historical": {
      "archive": {"directory": "/absolute/path/to/old-lab", "nao": "/absolute/path/to/nao-v0.1.10"}
    }
  }
}
```

### Switch projects or labs

To read another project or lab, ask Codex to pass its enrolled names as `project` and `lab` arguments to the read tool. These arguments apply to that read. Codex records evidence in the project where the workspace is enrolled.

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

## Read and search records

Use `lookup_research` without a query to read confirmed Codex research receipts from the selected lab, including earlier chats. It works without a search snapshot and includes acquired measurements. Routine hook receipts and pending writes are omitted. The default gives record IDs, titles, short summaries, measured values and claim reviews. Set `detail: "full"` for source lists and links. Use `show_research` for a card.

For snapshot search, set `search_head` beside the single `lab` path or on the relevant entry in `labs`. Use an inventory whose records and dependencies may be indexed locally for that project. To include newer evidence, review and approve a newer snapshot. The plugin uses the configured snapshot and verifies each returned link in the same snapshot and scope.

Search defaults to the project's archive scope. If an approved snapshot contains study records filed under a different Protocol scope, set `search_scope` next to that lab's `search_head` to the exact scope to read. This sets the search scope for both exact IDs and text queries. Codex continues to record new evidence under the project's archive scope.

Supply a `query` to `lookup_research` for a background search or to `show_research` to display the matches. Search uses a question, keywords, or a complete Record ID and reports incomplete coverage even when the current result is empty. With no approved snapshot configured, the same request searches confirmed Codex receipts in the selected lab and scope by title, summary, or exact Record ID. Set `source: "codex_archive_receipts"` to search these receipts explicitly when a snapshot is configured. An exact ID passed to `show_research` opens the matching record card from the search source. The response reports limited coverage and lexical mode, including when semantic or hybrid mode was requested. Changing the approved snapshot reuses the native worker. The plugin checks the configuration again before returning results.

Exact IDs and keyword search work without a model. For hybrid or semantic search, configure a local EmbeddingGemma 2 checkpoint and a Python environment with the [Protocol search dependencies](https://github.com/naome-core/naome-protocol/blob/v0.1.12/requirements-search.txt). With an approved snapshot, automatic search uses keywords in the same snapshot if it detects an unavailable model or Python runtime. The response identifies the executed mode and the fallback reason. Explicit semantic and hybrid queries report the model error.

```json
{
  "search": {
    "model": "/absolute/path/to/embeddinggemma-2",
    "python": "/absolute/path/to/inference-environment/bin/python"
  }
}
```

## Capture and cards

- The recorder binds each tool call to the question and plan active at invocation. It stores tool completion metadata and turn interruptions or stops. It records identities, content digests, and available machine status. A routine completion outside research is archived silently when delivery succeeds and the tool did not report failure. Retrieve it with `inspect_research(tool_call_id=…)` in the same chat and lab. Research events, reported failures, unresolved invocation context and queued writes return hook context. Text-only Bash output has an unknown execution status. A tool start without a matching completion appears in `research_status` for that turn. Full prompts, raw tool bodies and transcripts stay outside automatic capture.
- During authorized research, Codex captures questions, methods, hypotheses, observations, measurements, claims, results, limitations and corrections in the background. It preserves explicitly selected evidence files such as datasets, run logs, documentation excerpts and research outputs. Records are written with `nao put` and acknowledged in the local journal. If the CLI cannot acknowledge a record, the journal retains it for retry.
- Cards present the research in plain language. Read the title, summary, essential measurements, and material caveats on the card. Use the agent tools for identifiers, provenance, scope, and linked records.
- Use `capture_research` for quiet writes. To display a confirmed write, pass its receipt ID as `record_id` to `show_research`. Use `research_status` to see outstanding work and `retry_research_delivery` to retry it locally.
- The repository contains synthetic integration fixtures. User archives, configuration, and the journal remain on the local machine.

### Plan and evaluate an investigation

NAOME Network evaluates study contrasts, correction impact, shared evidence and follow-up plans at an approved Protocol snapshot. Put a Network build that supports `naonet request evaluate_study` on PATH, or set `"network": {"command": "/absolute/path/to/naonet"}` in the plugin configuration. The CLI reads the selected lab archive and runs without a daemon or model credentials.

If the evaluator is unavailable, the workflow reports `workflow_analysis_unavailable` and still returns authored designs and evaluations. A journal-only question has `study_snapshot_required`. Recording, journaling and ordinary archive reads continue locally. Set `NAOME_CODEX_NETWORK=/absolute/path/to/naonet` when running `tests/research_graph.py` and `tests/correction_review.py` to exercise shared analysis.

For continuous analysis, run `naonet --config network.json` separately. Choose a dedicated source lab, point Network at its `archive.sqlite`, configure the study scope and admission in Network, and give it a separate result archive. Create a full Protocol snapshot when the selected source archive is ready for the watcher. The plugin continues recording between snapshots and while Network is stopped. Starting the watcher and publishing snapshots are operator actions.

The [research skill](plugin/skills/naome-lab-research/SKILL.md) chooses a method for each material conclusion and provides references for studies that need more guidance. An optional `design` on a `method` records the approach, scope, decision criterion, and the author's declared access to the outcome. Link it to one confirmed question. A recorded declaration describes the author's account of timing.

An optional `evaluation` on a `result` records the outcome, evidence basis, material limits, and an open check when useful. Link one question, a plan for that question, and typed evidence such as an observation, reading, or premise used. A revised design or evaluation can link to one predecessor of the same kind for that question. The result remains a Protocol Derivation. A native assessment is available through the supported verifier. Use `inspect_research` to read the structured design and evaluation. The skill includes guidance on tracing evidence into a [scientific report or manuscript](plugin/skills/naome-lab-research/references/writing.md).

Use `inspect_research` with `view: "question"` and `include_workflow: true` to read the available structured designs and evaluations in one response. The view prioritizes evaluations with no visible successor and the plans they cite. A `revised_by` link describes a visible revision. The author of the evaluation still owns its judgement and open checks. If the view reports `workflow_details_incomplete`, inspect specific records for the remaining detail.

An `evidence_review` on an evaluation presents Network's correction check at the approved snapshot. It lists readable notices for the evidence or cited method and flags incomplete coverage. A source correction can propagate through supporting evidence. Protocol checks the recorded extents and keeps uncertain uses open. The recorded evaluation retains its original outcome.

The workflow view also reports `shared_evidence` when included evaluations without a visible successor reach the same readable observation or derivation through declared evidence links. This includes indirect reuse, such as different extracts from one dataset. Source overlap concerns the recorded evidence. Establishing independence of the actual samples, experiments, analyses, or witnesses requires separate evidence. A bounded or unreadable trace is reported as `shared_evidence_incomplete`.

A method with a structured design can declare a `contrast`. Its `outcomes` map short codes to observable definitions. Its `predictions` map each explicitly linked claim ID to the codes possible under that alternative. All alternatives must belong to the same question. The workflow view reports separated pairs, outcomes that distinguish some alternatives, outcomes predicted by none, and the maximum number of compatible alternatives for any declared outcome. Compare plans on the same alternatives and account for measurement and sampling limitations.

A result can record the cited plan's outcome code in `evaluation.observed_outcome` alongside its evidence. The view then reports which alternatives allow the observed code under that exact plan. Outcome coding, timing of access and the scientific warrant remain part of the author's evidence and evaluation. Record an unclassifiable observation and explain the gap in the evaluation. Give later changes to the plan their own revision.

Pass `focus_result` with `view: "question"` and `include_workflow: true` to rank follow-up plans for one classified result. The view compares candidates in the same declared scope that predict all remaining alternatives and have no visible linked result or successor. It orders plans by the fewest compatible alternatives in the least informative declared outcome, then by the number of alternative pairs they separate. A visible revision, relevant correction, conflicting outcome code on the same plan and evidence, or incomplete basis stops the ranking. The ranking is conditional on the selected result and declared predictions. Consider feasibility, uncertainty and cost when choosing what to run.

Use `focus_results` to compare two to six results with the same declared scope and hypothesis records. The view identifies the hypotheses compatible with every selected result and shows which results exclude each hypothesis that drops out. If no declared hypothesis fits the combination, it returns a smallest conflicting subset and stops ranking. Recheck the observations, assumptions and proposed alternatives in that subset. The comparison uses logical compatibility. Shared evidence still needs review when making claims about independent corroboration.

### Preserve evidence files

Use `artifact_file: {"file":"results/counts.csv","media_type":"text/csv","locator":"Table 2"}` on a method, observation, or result to archive one explicitly selected file up to 256 KiB. The file must be inside the current turn's workspace and project. The optional locator identifies the relevant part. Cite the originating source and revision in `sources` when applicable. Link an observation containing the source to the later analysis with a typed `source-input` or `evidence` link.

The archive retains the exact bytes with their digest, length, media type and native Protocol payload link. Retries reuse bytes already queued. Use `inspect_research` for provenance and the payload descriptor, and `nao recover` to recover the bytes from a snapshot. The journal upgrades in place and retains queued measurement files.

### Acquire a measurement

During an active study, the completion hook recognizes a supported measurement in an MCP result's `structuredContent`, either directly or under `measurement`. A scalar carries `quantity`, `value` and `unit`. A paired reading carries `gauge`, `mode`, `event`, `positions`, `unit` and `source`. The hook archives the validated reading, the call ID and the response digest. Failed results and unrecognized shapes produce metadata-only observations. Cite the returned measurement ID as a `reading`. Two independent calls have separate receipts even when their values agree.

To read an explicitly selected JSON result file, call `capture_research` with the current token, `category: "measurement"`, `measurement_file: "results/latency.json"` and `sources: []`. The file must be a UTF-8 JSON object matching a supported measurement schema, at most 16 KiB, inside this turn's working directory and project. The plugin derives the value, stores the file digest and links the exact Protocol payload descriptor. Pending writes keep the original bytes through retries. Inspect the measurement receipt to obtain its descriptor for `nao recover`. A submitted value that disagrees with the file or its directly cited acquired reading is rejected.

### Trace a claim and correct its source

Use `resume_research(question=…, plan=…)` to continue a confirmed question from any Codex chat in the selected project and lab. An optional plan may come from the current chat and must belong to that question. A fresh turn starts without a selected question. Starting a new question switches the research context. A late tool completion keeps the question and plan saved by its start hook. Explicit question or plan links take precedence. A tool receipt retains execution metadata and content digests. Codex interprets the observation during the research turn and records the exact evidence behind each claim.

For example, pass `measurement: {"quantity":"temperature","value":21.5,"unit":"degC"}` on a measurement with its source. For an exact measurement claim, pass that quantity, value and unit as `assertion` together with one `reading` input. Omit title and summary. The server generates the statement and checks it against the cited measured occurrence before enqueueing it. A metadata-only tool event cannot serve as a reading. Typed targets must resolve to a confirmed receipt in the lab or a readable document in its approved snapshot and scope. For general citations, pass an input with role `references` and the cited record ID as `target`. This role records a citation without treating it as supporting evidence for a claim. Use role `target` to identify the record a general correction concerns.

For an exact source correction, supply one `source-version` and one distinct `evidence` link. Optional coverage describes which part of the source changed, for example `{"profile":"table-rows","selector":{"ranges":[[10,15]],"columns":["temperature"]}}`. Attach the same type of coverage to a dependent record's `source-input` link to describe what it used. Protocol stores a native notice and can distinguish affected, uncertain and disjoint uses.

Use `inspect_research` with a receipt or tool call ID for a short record summary. A measurement includes its units and provenance. A claim includes its standing and any correction notices. Use `view: "record"` for the full fields, inputs and direct dependents. For a record written by another Protocol client, `view: "record"` returns its fields and visible input links from the approved snapshot and scope, with their provenance. The `question` view reads the native question graph at the approved snapshot. It includes reasons for partial coverage and tasks carried over from a visible prior assessment. Without a snapshot, it shows the confirmed Codex question and its directly linked confirmed research in the selected lab and scope, and reports limited coverage. Use `show_research(record_id=…, view="question")` for an inline card. The `impact` view returns its advisory correction report. Both filter results to the selected scope and flag partial coverage. A previously approved snapshot retains the earlier view. Use `live_impact` to find confirmed Codex claims affected by a local notice or a notice in the approved snapshot. Reading a claim also shows its live review. An explicit `replacement-reading` on a whole-reading correction triggers a check against the replacement. Missing evidence, conflicting replacements, unknown scope and incomplete traversal can leave a claim open. A bounded review lists its coverage. Scope-limited native search views retain their pinned history.

For paired positions, a claim with `assertion: {"difference_above": 10, "unit": "tokens"}` checks whether the final minus initial position exceeds ten tokens. It binds the proposition to the subject, gauge, mode and event. The initial measured occurrence is linked with qualifier `initial-reading`. Each native `recorded-difference` argument binds its exact reading. The local Protocol executable checks the arithmetic before deposit, saves the assessment and verifies its replay. If that executable is temporarily unavailable, the journal retains the proposal for checking. A proposal refuted on retry stays in the journal with the rejection reason and receives no archive receipt. A replacement can yield a linked successor receipt with a different standing. `assess_research` can rerun verification. Verifying source acquisition, identity and scientific interpretation remains the researcher's responsibility.

Live reviews combine confirmed Codex evidence with readable notices. The local Protocol executable checks correction scopes even without an approved search snapshot. The response identifies the snapshot and scope or reports a journal-only basis. The native question view reconstructs the review at its pinned horizon. A correction to the justification for a replacement reopens the claim. Unreadable inputs and bounded scans can leave the current standing open. After a correction, the plugin persists the claim work before processing up to 16 candidates. Hooks and explicit retries continue the remaining work in the original chat and lab. Operator-approved search pins and signing remain under operator control.

Automatic question and method links are saved when the entry is queued. After an interruption, delivery resolves those links in the original lab. Repeating a capture under the same question and method returns its original receipt. Reusing the same method or observation under a new question records its new context.

## Verify

The plugin and CI use the same [Protocol release pin and platform archive checksums](plugin/protocol-release.json). Set `NAO_TEST_BINARY` to the verified executable or put its directory on PATH.

```sh
python3 tests/plugin_launch.py
python3 tests/integration.py
python3 tests/research_graph.py
python3 tests/network_contract.py
python3 tests/measurement_review.py
python3 tests/correction_review.py
python3 tests/archive_search.py
python3 tests/agent_responses.py
python3 tests/experiment_capture.py
python3 tests/journal_context.py
python3 tests/platform_runtime.py
python3 tests/turn_routing.py
python3 tests/project_setup.py
python3 tests/legacy_archives.py
node tests/research_card.mjs
```

The tests use isolated archives. The upgrade test verifies that two legacy archives retain their exact bytes, confirmed receipts remain readable, pending writes keep their original destinations, and new evidence can be recorded and found in a fresh archive. Set `NAOME_TEST_SEARCH_MODEL` and optionally `NAOME_TEST_SEARCH_PYTHON` to exercise real semantic and hybrid queries.

Run `tests/research_graph.py` with `NAOME_CODEX_NETWORK` set to the absolute path of the intended Network executable to verify a release pair. The **Codex study contract** workflow in NAOME Network runs the same study tests with its selected Network revision and an exact Codex commit.

Run `python3 tests/agent_responses.py --tokens` with the optional `tiktoken` package to compare full and compact MCP content on identical records using `o200k_base`.

To measure write-schema cost, run `python3 tests/measure_write_schema.py BASELINE CANDIDATE` with the optional `tiktoken` package. Supply a stdio entry point or saved catalog JSON for each build. The report counts compact sorted catalogs with `o200k_base`, including a same-feature split-tool comparison.

To measure hook context, run `python3 tests/measure_hook_context.py OLD_ENTRY NEW_ENTRY` with `tiktoken` available. It counts the turn prompt and 50 completions per status in each build, using the same tokenizer and identifiers. It compares the full Protocol records after excluding their capture times.
