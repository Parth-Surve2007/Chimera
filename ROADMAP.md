# Chimera Roadmap

> **Last updated:** 2026-12-03
> **Current integrated phase:** Phase 5.6.2 — Independent Action Verification (partial integrated scope)
> **Next milestone under development:** Phase 5.6.2 extension — Scoped UIA TogglePattern state transitions for pointer and keyboard actions
>
> See [docs/CHIMERA_NORTH_STAR.md](docs/CHIMERA_NORTH_STAR.md) for the current-vs-target capability gap analysis.

Chimera is an open, local-first AI agent platform. This roadmap describes its engineering direction and capability maturity across eight strategic pillars.

---

## Pillars

| # | Pillar | Current Maturity | Target |
|---|--------|-----------------|--------|
| A | General Intelligence & Agent Orchestration | 🟡 Foundation | Full multi-step planning + dependency graph |
| B | Model Provider Agnosticism | 🟢 Complete | Stable (all protocols covered) |
| C | Computer Use & Desktop Automation | 🟡 Foundation | Cross-app automation with governed approval |
| D | Development Tool Integration | 🟡 Foundation | IDE, debugger, version control, CI |
| E | Application Ecosystem | 🟡 Foundation | 20+ certified connectors |
| F | Cybersecurity Research Tools | 🟡 Foundation | Governed Ghidra + network analysis |
| G | Self-Learning & Workflow Memory | 🟡 Foundation | Approval-gated skill promotion + replay |
| H | Governance, Safety & Auditability | 🟢 Strong | Continuous hardening |

**Maturity key:** 🔴 Not started · 🟠 Planned · 🟡 Foundation · 🟢 Complete

---

## Phase Milestones

### ✅ Phase 4.5 — Universal Model Provider Architecture
- 8-adapter provider registry (OpenAI, OpenAI Responses, Anthropic, Gemini x2, Meta, llama.cpp, Custom)
- Provider Compatibility Lab with 5-level progressive assessment
- Adapter SDK (`chimera_provider_sdk/`) with type validation and reference implementation
- SSRF remediation: DNS rebinding protection, 0.0.0.0 rejection, IPv4-mapped IPv6 blocking
- Synthetic benchmark suite + failure injection tests
- **Outcome:** 161 tests passing, provider independence proven

### ✅ Phase 5.0 — General-Purpose Agent Platform Foundation
- Application Integration SDK (`chimera/applications/`) with manifest, risk levels, and governance
- GhidraConnector: headless binary analysis, PE/ELF string extraction, function enumeration

- ExperienceLearningEngine: skill extraction from traces, approval lifecycle, secret redaction
- **Outcome:** 166 tests passing, application platform foundation established

### ✅ Phase 5.2 — Reverse Engineer Anything (REA)
|- REA: General-purpose reverse-engineering intelligence domain
|- Artifact detection: PE, ELF, Mach-O, .NET, APK, DEX, firmware, archives
|- Built-in static analysis: zero-dependency PE/ELF parsers, strings, entropy, exports/imports
|- Backend architecture: modular adapters for Ghidra, radare2, Rizin
|- Security controls: read-only analysis, size limits, path validation
|- Normalized results: evidence provenance, confidence scoring, structured findings
|- Application SDK integration: REA actions governed through AgentRuntime
|- **Outcome:** REA as first-class capability, Ghidra preserved as specialized backend

---

### 🟡 Phase 5.3 — Cross-Capability Agentic Workflows (implemented foundation; CI: 204 passed, 2 skipped)
- Dependency-aware sequential workflow templates across workspace and REA
- Each step routed through AgentRuntime tool validation and permission enforcement
- Protected artifact writes pause for explicit operator approval and resume
- Result verification and truthful completed, failed and blocked states
- Synthetic workflow-executor success removed; no automatic approval
- The AgentRuntime still uses a sequential one-tool-at-a-time loop. Durable dependency plans and tool gating are introduced in Phase 5.6; general-purpose replanning and safe parallel execution remain future work

### Phase 5.3.1 — First-Run Agent Workspace & Local Runtime Verification
- Persistent chat workspace with conversation history, resumable sessions, and first-run prompt suggestions
- Inline user/assistant timeline, visible tool-result cards, active-task indicator, stop control, and exact-action approval cards
- Chat opens directly by default; intro animation is opt-in
- Local-model status distinguishes configured assets from a verified inference path
- A local-only self-test exercises the active conversation model's structured AgentRuntime decision protocol; hosted profiles are rejected by this check
- Linux and Windows CI matrix for the automated test suite
- Desktop control uses exact process authorization and supported UI Automation patterns; a scoped foreground-only input broker handles bounded pointer/keyboard actions for observed UIA targets, with explicit approval and post-action evidence.

### Phase 5.3.3 — Oxide Agent Workbench & Persistent Local Runtime
- Three-panel continuous chat workspace inspired by coding-agent workbenches: thread/tool rail, conversation composer, and live session-intelligence rail
- Oxide / Fieldwork visual system uses warm graphite, parchment, signal-lime and kiln-coral instead of blue-violet AI styling
- Persistent `llama-server` model is loaded at app startup and kept resident; server health and model readiness are visible in the workbench
- Runtime choice is strict: a selected server failure stops the request; there is no silent server-to-CLI, model-to-model, or hosted fallback
- CLI-only inference remains an explicit one-shot mode and is labelled as such
- Model Bay persists GGUF/runtime paths and context, output-token, thread and GPU-layer tuning; Q4_K_M is documented as a balanced starting point for compact models
- CI runs the automated test suite on Windows and Linux and builds a portable Windows desktop bundle
- Scope remains bounded by installed connectors and governed tools; universal support for every desktop task is not claimed

### Phase 5.3.2 — Governed Blender Scene-Creation Connector
- Discover a locally installed Blender executable without downloading binaries or add-ons
- Accept a bounded JSON scene recipe instead of model-authored Python
- Create primitive-based .blend projects and PNG previews through a fixed background script
- Require Build Mode and exact operator approval before writing either artifact
- Verify both output files after Blender exits; automated connector tests mock the Blender process
- Scope limitation: primitive scene assembly only; general modelling, advanced materials, animation and unrestricted GUI control remain future work

### Phase 5.3.4 — Scoped Windows App Control & Canvas Interaction

- [x] Add foreground-scoped pointer and keyboard input grounded in fresh UI Automation element rectangles, exact HWND/PID identity, operator approval and per-packet foreground checks.
- [x] Add multi-stroke drawing: up to 16 separate pen-up paths and 256 normalized points in one approved action.
- [x] Capture before/after pixel evidence and abort safely on foreground or process identity changes.
- [x] Bind an approved application launch to the exact visible HWNDs observed by the launcher; restrict later observations and actions to those HWNDs.
- [x] Continue the local agent loop after approval when a launch is successfully authorized; expose canvas interaction early in the compact-model tool catalogue.
- [ ] Run live Windows acceptance for Paint: identify its real canvas element, draw disconnected shapes, save a PNG, reopen it and verify its dimensions/content.
- [x] Add advisory application profiles for common Windows desktop apps; profiles provide target hints only and grant no permissions.
- [x] Add an opt-in local vision GGUF provider and bounded multimodal llama-server transport for custom-control screenshot descriptions.
- [x] Require explicit screenshot approval and fresh UIA/process/window/foreground checks before local visual inspection; remote image URLs and hosted fallback are disabled.
- [ ] Add real vision-model acceptance on the target RTX 3050 with a user-selected compatible multimodal GGUF; verify control targeting and drawing semantics on live Paint.
- [ ] Expand app-specific adapters for Office, editors, file managers, graphics tools, CAD/EDA and media tools.

**Acceptance boundary:** Automated tests validate the scoped input and authorization contracts. They do not prove that every installed Windows application or Paint workflow succeeds on a user's desktop. Application/version/action support must be certified with live acceptance evidence.

### Phase 5.3.5 — Crash-Safe Workflows & Execution History

- [x] Persist workflow invocation IDs before dispatching actions through AgentRuntime.
- [x] Reconcile interrupted plans at application startup using the durable agent lifecycle journal.
- [x] Restore exact pending approvals and adopt completed tool results only after verification.
- [x] Mark started-but-unfinished side effects for operator inspection; never replay uncertain actions automatically.
- [x] Resume only plans whose remaining steps are proven not to have started.
- [x] Show persisted plans, recovery notes, and safe-resume actions in Workflow Studio.
- [x] Persist plan and step transitions in an append-only SQLite event timeline, atomically with each plan snapshot.
- [x] Keep timeline events metadata-only and expose bounded chronological history in Workflow Studio.
- [x] Validate on Linux and Windows CI, with a live Flet startup smoke test and Windows portable-build smoke test.

## Near-Term (Phase 5.4)

**Theme: Workspace Agent Maturity and Persistent Operator Goals**

- [x] Persistent per-turn task checklist with stable item IDs, explicit statuses, SQLite persistence, and live workbench rendering
- [x] Persistent task context across sessions (resume interrupted jobs and continue the same multi-turn task)
- [x] Operator-owned goal and ambition ledger: local SQLite storage, active/paused/completed/archived states, priorities, success criteria and evidence references
- [x] Distinguish long-term goals, project milestones and individual task runs; completion requires operator-supplied evidence and is never inferred from an assistant message or task state
- [x] Attach bounded active/paused goal summaries to local model reasoning as ephemeral read-only context; do not send persistent goals to hosted providers by default
- [x] Add project-scoped offline goal relevance retrieval and operator-controlled hosted context sharing (per conversation, disabled by default; only bounded matching summaries are shared)
- [x] Dependency-aware plan visualization in UI (task graph, prerequisites, approvals, and evidence)
- [x] Dynamic capability routing that exposes only the smallest relevant tool set to compact local models
- [x] Bounded read-only sub-agent investigations with exact workspace/mode scope; child investigations are dispatched sequentially and cannot use write tools or specialist connectors
- [x] Agent-generated sub-task delegation (spawn governed sub-agents)
- [x] Token-budget awareness: estimate and report context costs before long tasks
- [x] Skill lifecycle: versioned proposals, isolated regression tests, explicit promotion and rollback before reusable execution

---

### Phase 5.4.2 — Project-Scoped Goal Context and Hosted Privacy

- [x] Rank active and paused goals against the current request using explainable, offline weighted term and phrase relevance across titles, tags, success criteria and descriptions.
- [x] Restrict retrieval to the selected workspace's exact project label; unscoped conversations retrieve only explicitly global goals.
- [x] Keep hosted-model goal sharing disabled by default and persist an explicit opt-in per conversation.
- [x] Share only up to three bounded goal summaries after opt-in; never attach workspace paths, files, evidence references, task state, tool history or transcript through this setting.
- [x] Record sharing changes as metadata-only runtime events.
- [x] Optional local Ollama embedding reranker for a bounded project-scoped candidate pool; model must already be installed and is selected explicitly in Goals & Ambitions.
- [x] Cache goal vectors in SQLite by model and indexed-content hash; edited goals invalidate only their own cached vectors.
- [x] Enforce loopback-only `127.0.0.1:11434` access, refuse missing models without pulling, and fall back to offline lexical ranking on timeout, unavailable service or invalid vectors.

**Retrieval boundary:** the current ranker is deterministic and fully offline. It is an explainable relevance foundation, not a claim of neural-embedding semantic search.

### Phase 5.4.1 — Small-Model Agent Harness

- Persistent checklist state is owned by SQLite/runtime, not left only in model context.
- The model creates and updates concise todo items through registered internal tools.
- Checklist bookkeeping does not grant filesystem or application permissions.
- The workbench renders the persisted checklist.
- DOCX cleanup removes partial files only when the current invocation created them.
- A checklist is progress metadata, not proof of a requested outcome.

**Model boundary:** a 3B model can still misplan, choose the wrong tool, or report an incorrect result. The runtime improves structure and governance; it does not turn the model into a frontier model.

## Medium-Term (Phase 5.5)

**Theme: Development Workflow Integration**

- [x] Git connector: exact workspace-root scoping, status/diff/log/local branches, explicit-path staging, local branch creation and staged-only commits; all mutations require approval, with no remote operations
- [x] Local container sandbox: explicit argv in pre-installed local Docker images, no network or image pulls, read-only workspace/root filesystem, non-root identity, resource bounds and approval-gated execution
- [x] Python/Node REPL connector: persistent per-conversation interpreters inside the local Docker sandbox, per-cell approval, read-only workspace, no network, bounded resources/output, owner/workspace isolation and idle cleanup
- [x] Workspace file watcher foundation: debounced metadata-only create/modify/delete events, exact workspace/conversation ownership, bounded queues, and durable runtime notifications
- [ ] Opt-in automatic change analysis: explicit per-watch consent, serialized Plan Mode inference, and local-model-only execution
- [ ] Dependency vulnerability scanning (pip-audit / npm audit wrappers)

---

## Medium-Term (Phase 5.6)

**Theme: Outcome-Centered Agent Orchestration**

### ✅ Phase 5.6.1 — Durable Dependency Plans and Tool Gates

- [x] Add versioned, SQLite-persisted dependency-plan graphs tied to durable tasks.
- [x] Gate non-planning tool calls against the one active plan step and its exact declared tool allowlist; dependency-ready steps only.
- [x] Require same-task successful tool-execution IDs and a verification note before a plan step can be completed.
- [x] Preserve unchanged completed/skipped steps across append-only replans; refuse edits or removal of settled steps.

**Execution boundary:** the plan executor intentionally allows one active step at a time. It is not a parallel DAG scheduler.

### 🟡 Phase 5.6.2 — Independent Action Verification

- [x] Introduce a structured verification result with distinct `verified`, `failed` and `unknown` states, verifier identity and bounded evidence.
- [x] Independently reopen and compare workspace file creation, artifact creation, text reads, metadata reads, file listings and atomic text edits.
- [x] Independently inspect Git index state after staging, branch refs/current branch after branch creation, and stored commit objects/messages after commits.
- [x] Attach verification outcomes to the exact same-task execution record and expose the latest verification in plan evidence.
- [x] Require every execution ID used to complete a dependency-plan step to have a latest `verified` result. Unknown and failed results remain blockers.
- [x] Add format-aware read-back for DOCX package structure and PDF extracted text after document creation.
- [x] Independently reopen browser downloads, reject symlink/reparse-point paths, enforce the 50 MB limit and compare fresh byte-count/SHA-256 evidence.
- [x] Independently re-traverse UIA element trees and verify fresh Text, Grid, RangeValue, Value, Toggle, SelectionItem, ExpandCollapse and Scroll pattern postconditions.
- [x] Reopen approved desktop screenshots, reject symlink/reparse-point paths, enforce bounded image/file sizes, validate decoded image data and compare capture-time path, dimensions, format and SHA-256 evidence.
- [x] Add scoped UIA `type_text` postcondition verification: a one-use in-memory baseline receipt and fresh UIA read-back must confirm the exact inserted or replaced text; evidence stores hashes/lengths only. The receipt is process-local and cannot be reconstructed after expiry or restart.
- [x] Re-inspect interrupted workspace create-file/artifact/DOCX/PDF actions from argument-defined postconditions without replaying the original invocation.
- [x] Re-run current independent verifiers for durable completed results; unsupported or unavailable action families remain `unknown` and blocked.
- [x] Record recovery evidence hashes and operator decisions in the workflow timeline without storing free-form note contents.
- [x] Require a fresh target reinspection (10-minute window) and explicit operator confirmation before retiring an uncertain invocation as not applied.
- [x] Keep recovery confirmation separate from resume; only a subsequent explicit resume creates a fresh invocation and repeats the normal approval boundary.
- [x] Add a bounded CUA click contract: exact role/label presence or absence, or `enabled`/`selected` boolean, must transition from unsatisfied in the source snapshot to satisfied in a distinct fresh complete accessibility tree. The one-use receipt is bound to the exact authorized click and cannot be replayed.
- [x] Add scoped UIA selected-state postconditions for grounded `click`, `double_click` and `press_key`: exact target SelectionItem state transitions to the requested boolean through fresh UIA read-back (merged in PR #67; CI passed on Ubuntu 783/4 skipped and Windows 784/3 skipped, plus Linux desktop and Windows portable-package smoke).
- [~] Extend scoped UIA pointer/key expected-state verification to TogglePattern controls using exact `toggle_state` values (0 off, 1 on, 2 indeterminate), fresh pre-dispatch checks, one-use receipts and independent UIA read-back (feature branch; CI and real target acceptance pending).
- [ ] Add semantic postconditions for other non-SelectionItem pointer/key gestures, CUA drawing and specialist connector actions; pixel changes alone remain non-semantic.

**Verification boundary:** this remains a certified action-family slice, not universal verification. File creation/read/edit/list, DOCX/PDF creation output, selected Git operations, browser download files, dedicated UIA semantic operations, scoped UIA text entry, SelectionItem pointer/key transitions and approved screenshot integrity checks have independent read-back contracts. Operator reinspection and explicit no-replay recovery are merged through PR #64. The CUA click contract uses a fresh complete accessibility tree; screenshot integrity checks verify file bytes and format, not intended visual meaning. TogglePattern pointer/key gestures are the current feature branch. Generic gestures outside these contracts, CUA drawing and most specialist application actions remain `unknown`. CI exercises both Ubuntu and Windows paths and the portable executable, but real operator-driven target-application acceptance remains outstanding. Pixel changes alone do not prove their intended result. An interrupted side effect without a reliable postcondition contract remains `unknown`; operator confirmation records a decision, not proof.

**Still planned:** crash reconciliation and bounded parallel scheduling remain separate milestones. Parallel work must have resource/file-conflict barriers, cancellation, per-node approval and no replay after uncertain side effects.

---

## Medium-Term (Phase 5.7)

**Theme: Certified Application Ecosystem**

Priority connectors (each requires: discover → inspect → modify → approval chain):

- [ ] VS Code connector (extension API or LSP)
- [x] Browser connector foundation: isolated Chromium/Playwright sessions and governed page interaction; app-specific site workflows and wider certification remain planned
- [ ] Obsidian connector (vault file operations, note linking)
- [x] Blender connector foundation: bounded primitive-scene generation and PNG render preview; broader Blender API coverage remains planned
- [ ] OBS Studio connector (scene switching, source management)
- [ ] JIRA / GitHub Issues connector (read-only first, write with approval)
- [ ] KiCad/EDA connector for PCB projects, schematic inspection and design-rule-check workflows
- [ ] LibreOffice Writer/Calc/Impress connector for governed document, spreadsheet and presentation workflows
- [ ] Graphics-editor connector for bounded image and layer operations

---

## Long-Term (Phase 6.0)

**Theme: Autonomous Capability & Self-Improvement**

- [ ] Skill library with versioning, provenance, and rollback
- [ ] Automated regression testing of promoted skills
- [ ] Operator-defined capability profiles (restrict surface by project/context)
- [ ] Natural-language policy engine (operator describes what is and isn't allowed)
- [ ] Federated skill sharing (opt-in export/import of anonymized workflows)
- [ ] Multi-modal inputs: screen capture analysis, audio transcription, image understanding

---

## Governance Principles (Permanent)

These constraints are non-negotiable at every phase:

1. **No silent cloud fallback.** Model selection is always explicit and operator-controlled.
2. **No capability escalation without approval.** Every write, render, or execute action requires either pre-authorization or real-time operator approval.
3. **No unscoped input injection.** No PyAutoGUI, clipboard injection, background-window input, or global hooks. Windows SendInput is permitted only inside the approved scoped broker: fresh UIA target, exact HWND/process identity, target bounds contained in the authorized window, exact foreground ownership before every event, bounded event sequences, and post-action evidence.
4. **No automatic commits or pushes.** All VCS operations require explicit operator confirmation.
5. **No model downloads without consent.** The operator must explicitly authorize any model acquisition.
6. **Audit trail always on.** Every tool invocation, approval decision, and provider call is logged with provenance.
7. **SSRF protection always active.** Provider endpoint validation enforced for every outbound request.
8. **Local-first by default.** Remote inference only when operator chooses a remote provider.

---

## Capability Maturity Matrix

| Capability | Implemented | Tested | Governed | Production-Ready |
|-----------|-------------|--------|----------|-----------------|
| Multi-provider inference | ✅ | ✅ | ✅ | ✅ |
| Local GGUF inference | ✅ | ✅ | ✅ | ✅ |
| Provider Compatibility Lab | ✅ | ✅ | ✅ | ✅ |
| Adapter SDK | ✅ | ✅ | ✅ | ✅ |
| SSRF protection | ✅ | ✅ | ✅ | ✅ |
| Workspace read tools | ✅ | ✅ | ✅ | ✅ |
| Workspace write tools (governed) | ✅ | ✅ | ✅ | ✅ |
| Task policy enforcement | ✅ | ✅ | ✅ | ✅ |
| Application connector SDK | ✅ | ✅ | ✅ | 🟡 |
| Ghidra static analysis | ✅ | ✅ | ✅ | 🟡 (needs Ghidra installed) |
| Experience learning | ✅ | 🟡 | ✅ | 🟡 (proposals, not executable replay) |
| Cross-capability sequential workflows | ✅ | ✅ | ✅ | 🟡 |
| Dependency-aware outcome plans | ✅ | ✅ | ✅ | 🟡 (single active step; live workflow acceptance pending) |
| Independent postcondition verification | ✅ | ✅ | ✅ | 🟡 (workspace, document, Git, browser-download, UIA state, screenshot integrity and scoped UIA text entry are CI-tested; live Windows app acceptance and other gesture/specialist contracts remain open) |
| Read-only delegated investigations | ✅ | ✅ | ✅ | 🟡 (sequential dispatcher; no writes or specialist connectors) |
| Cross-capability parallel execution | 🔴 | 🔴 | 🟡 | 🔴 |
| Git connector | ✅ | ✅ | ✅ | 🟡 (workspace-local operations; no remote actions) |
| Container sandbox | ✅ | ✅ | ✅ | 🟡 (requires local Docker Engine and pre-installed images) |
| Python/Node REPL | ✅ | ✅ | ✅ | 🟡 (requires local Docker, pre-installed language image; read-only workspace and ephemeral sessions) |
| Workspace file watcher | ✅ | ✅ | ✅ | 🟡 (metadata-only notifications; autonomous analysis is a separate opt-in item) |
| Browser connector | ✅ | ✅ | ✅ | 🟡 (requires local browser/runtime) |
| Skill library versioning and approved replay | 🔴 | 🔴 | 🟡 | 🔴 |

**Key:** ✅ Done · 🟡 Partial/Foundation · 🔴 Not started

---

## Contributing a Connector

See [`docs/provider_integration_guide.md`](docs/provider_integration_guide.md) for the provider adapter SDK.

For application connectors, implement `BaseApplicationConnector` from `chimera/applications/base.py`:

```python
from chimera.applications.base import BaseApplicationConnector
from chimera.applications.manifest import ApplicationManifest, ApplicationAction, ActionRiskLevel

class MyAppConnector(BaseApplicationConnector):
    def discover(self) -> ApplicationManifest: ...
    def execute_action(self, action_id, arguments, approved=False) -> dict: ...
```

Register via `ApplicationRegistry.register(MyAppConnector())`.

---

*Chimera is a local-first platform. The roadmap reflects what can be built without cloud dependencies, proprietary licenses, or surveillance infrastructure.*
