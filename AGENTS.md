# NAOME Codex

## Responsibility boundary

NAOME Codex is the host adapter between Codex and local NAOME Protocol archives.

- The plugin owns Codex MCP tools and skill guidance, workspace and lab binding, capture of agent-selected findings and evidence, the local delivery queue, and presentation. It validates host inputs, translates requests, and presents the structured results returned by Protocol. Keep capture and queued delivery local.
- NAOME Protocol owns canonical research records, archive permissions, generic assessment and replay, and search over Protocol archives.
- The plugin coordinates the existing measurement-claim and correction checks, including its use of Protocol's generic verification operations.

Put new shared research rules in the owning component and consume its structured contract from the plugin. Avoid parallel implementations or host-specific fallbacks for shared reasoning or experiment selection. If a capability is unavailable, report the gap and preserve local capture and access to recorded evidence.

The research system is entirely agent-first. Keep complete structured evidence, provenance, internal identifiers, and diagnostics in the agent tools and Protocol records.

Research cards are the only human-facing interface to the research system. Show only the essential information a person needs to read, in clear natural language. Use the actual research content, including material findings, measurements, uncertainty, and open work. Keep IDs, paths, snapshots, raw status codes, graph links, and other machine data in the agent interfaces.

Open a card only when the user explicitly asks for one. Keep routine checks silent, including when an older installed skill suggests opening a recording card at startup. Use `research_status` for diagnostics and report material issues in the reply.
