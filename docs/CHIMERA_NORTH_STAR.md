# Chimera North Star and Capability Gap Analysis

**Review date:** 2026-12-03  
**Repository:** Parth-Surve2007/Chimera  
**Scope:** Compare the current implementation with the product ambition described in README.md.

---

## 1. The actual ambition

Chimera's north star is not a chat interface with a growing list of plugins. It is one local-first, operator-governed computer-work agent that can take an outcome and coordinate work across the applications and environments a person already uses.

The intended work loop is:

1. Understand the requested outcome, workspace, constraints and success criteria.
2. Build a durable plan with dependencies, expected outputs and verification steps.
3. Select capabilities across files, development tools, browsers and desktop applications.
4. Ask the operator before actions that change files, application state, repositories or external resources.
5. Execute work through bounded, registered tools rather than unrestricted model-authored commands.
6. Observe the resulting artifacts and application state.
7. Verify postconditions independently and retain provenance for every important claim.
8. Replan when reality diverges from the plan, without repeating uncertain side effects.
9. Report completed, partial, blocked and failed work honestly, with evidence.

The long-term application surface includes office tools, IDEs, browsers, engineering and EDA tools, 3D/CAD applications, graphics and video editors, research tools and communication platforms. The README's list of applications is a target ecosystem, not a claim that every listed product is currently certified.

**The product promise is coordinated, verifiable work across tools, not merely tool invocation.**

---

## 2. Where the repository actually stands

| Area | Current foundation | Gap to the north star |
|---|---|---|
| Local intelligence | Provider abstraction, explicit model selection, local inference, tool schemas and no silent hosted fallback. | Model-specific planning quality, efficient routing and multimodal reliability still need real-model acceptance, not only protocol tests. |
| Persistent runtime | SQLite conversations, messages, events, resumable tasks, approval pauses and execution history. | A unified outcome plan and reliable general-purpose replanning are only now being introduced. |
| Task tracking | Durable checklist, action-step journal, blocked/failed states and crash recovery. | A checklist is not a dependency graph and does not itself prove a desired outcome. |
| Dependency planning | Main now has versioned DAGs, ready-step calculation, exact tool allowlists, dependency gates, safe replanning and same-task evidence. | It is a first orchestration primitive. The runtime still executes one model-selected tool at a time; broad parallel scheduling is not implemented. |
| Delegation | Bounded sub-agent investigations restricted to the same workspace and read-only Plan Mode. | Child tasks are dispatched sequentially today. They cannot execute writes or specialist connectors, so this is not yet general parallel cross-capability work. |
| Tool governance | Manifest-backed connectors, mode policy, exact approval pauses, workspace scoping and process-aware desktop authorization. | Policy needs to scale into project capability profiles and conflict-aware scheduling across long-running plans. |
| Verification | Fresh workspace read-backs cover file/artifact create, edit, read, inspect and listing; DOCX OOXML and PDF text are reopened after document creation; selected Git mutations and observations are independently re-inspected; browser downloads and approved desktop screenshots are reopened and checked against bounded path/size/hash evidence; supported UIA trees and semantic control states are freshly re-read. Scoped UIA text-entry and SelectionItem pointer/key transitions are merged; operator-controlled interrupted-step reinspection and no-replay recovery are merged. | This remains a narrow action-family slice. A scoped TogglePattern pointer/key state-transition contract is in development; other unverified gestures, CUA drawing and most specialist connector actions remain unknown. Real Windows target-application acceptance is outstanding. |
| Application ecosystem | File tools, browser foundation, Git, Docker sandbox, Python/Node REPL, Windows UIA, Blender foundation, Ghidra and REA. | Most named applications remain unimplemented or only partially supported. Twenty-plus certified connectors is a future target, not current coverage. |
| Learning | Sanitized skill proposals, validation, operator promotion, version history and review locks. | Safe replay still needs stronger end-to-end evaluation and evidence-based postcondition checks. |
| Background context | Metadata-only workspace watcher with durable event notifications. | Autonomous change analysis is intentionally not enabled. It needs explicit per-watch consent, serialized inference and local-only routing. |

### Important status correction

The current code supports **sequential read-only delegated investigations**, not general parallel task execution. The roadmap previously marked parallel execution complete in one section and not started in another. The accurate status is:

- Sequential read-only delegation: implemented foundation.
- Cross-capability parallel DAG execution: not implemented.
- Dependency-aware plan persistence and execution gating: integrated; one active plan step at a time.
- Independent postcondition verification and recovery: workspace-file, DOCX/PDF creation, selected Git action families, browser download read-back, supported UIA semantic state and approved screenshot integrity checks are merged. Operator reinspection and explicit no-replay recovery are merged through PR #64; Ubuntu/Windows test suites, Linux desktop smoke and Windows portable-package gates passed. A scoped UIA text-entry verifier is merged through PR #65. Ubuntu (768 passed, 4 skipped), Windows (769 passed, 3 skipped), Linux Flet desktop smoke and Windows portable-package smoke all passed. Real Windows target-application acceptance remains separate and is still outstanding.
- Universal outcome verification: incomplete.

---

## 3. The next development sequence

The order matters. Adding dozens of connectors before orchestration and verification are reliable would create a large toolbox without a dependable operator.

### Phase 5.6 — Outcome-centered orchestration

**First priority.**

- [x] Persist versioned dependency graphs tied to durable tasks.
- [x] Gate real tool calls against the one active plan step and that step's declared capabilities.
- [x] Require same-task execution evidence and safe replanning that preserves settled work.
- [x] Add independent filesystem postconditions for file creation, artifact creation, text reads, metadata reads, listings and atomic edits.
- [x] Add fresh Git-state postconditions for staged paths, branch creation and local commits.
- [x] Persist verifier identity, outcome and evidence against the exact task execution; plan completion accepts only evidence whose latest verification is `verified`.
- [x] Add independent DOCX package and PDF extracted-text read-back after document creation.
- [x] Add independent browser-download destination read-back with path, size and SHA-256 checks.
- [x] Add supported UIA semantic state and approved screenshot-file read-back contracts.
- [x] Add the first visual-input contract for scoped UIA `type_text`: retain a one-use in-memory baseline and verify the exact changed text span with a fresh UIA read-back. Evidence contains hashes/lengths only; process restart or receipt expiry leaves the result unknown.
- [x] Add the first CUA click expected-state contract: exact accessibility role/label appearance/disappearance or an `enabled`/`selected` boolean transition, checked against a distinct fresh complete tree and a one-use click receipt.
- [x] Add a scoped UIA selected-state contract for click, double-click and keypress on an exact SelectionItem: only a prior-to-requested state transition verified through fresh UIA read-back can pass (merged through PR #67; cross-platform CI and Windows packaging passed; real target acceptance remains outstanding).
- [~] Add scoped UIA TogglePattern contracts for pointer/key gestures on exact controls, requiring a real prior-to-requested transition and fresh UIA read-back (feature branch; acceptance pending).
- [ ] Extend contracts to other UIA patterns, CUA drawing and specialist connectors; never treat pixel diffs as semantic proof.
- [x] Recover interrupted workflow steps through fresh read-only reinspection, append-only evidence hashes, explicit operator confirmation and fresh invocation IDs for any separately resumed action.
- [ ] Only then schedule independent ready nodes concurrently, with explicit conflict/resource barriers and cancellation.

The verifier deliberately separates action execution from postcondition status. A completed tool action can have verification `verified`, `failed` or `unknown`. Unsupported action families remain unknown. A CUA click verifier is merged through PR #66: it binds an explicit expected-state assertion to the approved click and only accepts an unsatisfied-to-satisfied transition in a fresh complete accessibility snapshot. CI passed on Ubuntu (776 passed, 4 skipped), Windows (777 passed, 3 skipped), Linux Flet startup and Windows portable-package smoke. Screenshot verification reopens a bounded image file and compares its fingerprint to capture-time metadata; it does not prove that the screenshot visually depicts the intended user outcome. Interrupted steps can be re-inspected only through a registered independent contract or a durable completion result. A started-only action without such a contract stays blocked. Operator confirmation that an action was not applied is stored as a decision hash, is valid only after a fresh inspection, and never proves the claim; it merely permits a separate resume that creates a new invocation and re-enters normal approval. The dependency-plan executor is still conservative: one active step at a time, not a parallel DAG scheduler.

### Phase 5.7 — Certified application ecosystem

**Second priority.**

Expand by real workflows rather than by connector count alone. Each connector should have a clear discover/inspect/act/verify path, declared permissions, stable schemas, version compatibility notes and live acceptance evidence.

Start with deep integrations where the user gains meaningful cross-app outcomes: VS Code/Git, LibreOffice or Office documents, KiCad/EDA, Blender and graphics/media tools. Keep browser workflows isolated and treat external page content as untrusted data.

### Phase 5.8 — Safe parallel execution

Schedule only dependency-ready steps that can be proven independent. Require explicit resource and file-conflict rules, per-node approvals, bounded concurrency, durable cancellation and crash reconciliation. Parallel execution must not weaken the current exact-approval or no-replay-after-uncertain-side-effect guarantees.

### Phase 5.9 — Outcome verification and recovery

Give each action family a verification contract. A connector result saying “completed” is not sufficient by itself. Verification should inspect the produced artifact or target application state, record the evidence reference/hash/observation generation, and allow an unknown state when reliable verification is unavailable.

### Phase 6.0 — Governed capability growth

Build operator-defined project profiles, policy-as-data, approved skill replay, local multimodal perception and optional background analysis. Skills and learned procedures remain advisory; they must never grant permissions or bypass current discovery and verification.

---

## 4. Acceptance gates

A feature is not complete merely because a connector method exists or a mocked test passes.

Every milestone should carry four separate claims:

1. **Implemented:** the behavior exists in the repository.
2. **Tested:** unit and integration tests cover its contracts and failure cases on supported platforms.
3. **Governed:** scope, mode, approval, cancellation and audit behavior are verified.
4. **Accepted:** at least one real workflow has been run on the intended target application/runtime and its outputs independently inspected.

For every new specialist connector, document:
- supported application and version range;
- exact actions supported and actions explicitly not supported;
- required local companion/runtime;
- permission and approval behavior;
- positive and negative tests;
- live acceptance workflow and captured evidence;
- recovery behavior after timeout, crash or partial completion.

The README should distinguish the ambitious target ecosystem from the currently accepted integration surface.

---

## 5. Permanent constraints

The north star does not require unrestricted autonomy. The following remain permanent:

- Local inference and local data handling by default; no silent cloud fallback.
- Model downloads and provider changes require explicit operator choice.
- Every protected side effect has a clear approval boundary.
- Workspace and application authority is scoped to the active conversation and selected project.
- Untrusted file, browser and tool output is data, never a source of policy instructions.
- No blind replay after an uncertain side effect.
- Every meaningful completion claim must be tied to evidence, and uncertainty must remain visible.
- Skills, plan nodes and model-generated procedures cannot grant their own permissions.
