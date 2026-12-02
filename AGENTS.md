# NAOME Codex

## Responsibility boundary

NAOME Codex is the host adapter between Codex, NAOME Protocol, and NAOME Network.

- The plugin owns Codex hooks and MCP tools, workspace and lab binding, capture of Codex events and explicitly selected evidence, the local delivery queue, and presentation. It validates host inputs, translates requests, and presents the structured results returned by Protocol and Network. Keep capture and queued delivery local and usable without Network connectivity.
- NAOME Protocol owns canonical research records, archive permissions, generic assessment and replay, and search over Protocol archives.
- NAOME Network owns research reasoning shared across clients, including study evaluation, evidence synthesis, and selection of follow-up work. Use its local CLI for shared study evaluation.
- The plugin coordinates the existing measurement-claim and correction checks, including its use of Protocol's generic verification operations.

Put new shared research rules in the owning component and consume its structured contract from the plugin. Avoid parallel implementations or host-specific fallbacks for shared reasoning or experiment selection. If a capability is unavailable, report the gap and preserve local capture and access to recorded evidence.

The research system is entirely agent-first. Keep complete structured evidence, provenance, internal identifiers, and diagnostics in the agent tools and Protocol records.

Research cards are the only human-facing interface to the research system. Show only the essential information a person needs to read, in clear natural language. Use the actual research content, including material findings, measurements, uncertainty, and open work. Keep IDs, paths, snapshots, raw status codes, graph links, and other machine data in the agent interfaces.
