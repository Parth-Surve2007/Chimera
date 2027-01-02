# 🐉 CHIMERA

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/chimera_logo_white.png">
    <img src="assets/chimera_logo_black.png" alt="Chimera" width="660">
  </picture>
</p>

<h3 align="center">One local-first AI. Your whole digital workspace.</h3>
<p align="center">
  <strong>Think beyond chat. Delegate the work.</strong><br>
  From documents and spreadsheets to 3D scenes, code, browser workflows and desktop applications, Chimera is being built to turn natural-language intent into real, reviewable computer work.
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white">
  <img alt="Local first" src="https://img.shields.io/badge/AI-LOCAL--FIRST-9B7653?style=for-the-badge">
  <img alt="Windows" src="https://img.shields.io/badge/Desktop-Windows-0078D4?style=for-the-badge&logo=windows&logoColor=white">
  <a href="LICENSE"><img alt="GNU GPL v3.0 only" src="https://img.shields.io/badge/License-GPL--3.0--only-6D8B74?style=for-the-badge"></a>
</p>

<p align="center">
  <em>Your machine. Your models. Your permissions. Your agent.</em>
</p>

---

## Meet Chimera

Most AI assistants live inside a chat box. **Chimera is being built to work beyond one.**

Chimera is a local-first AI computer-workbench that brings together local language models, persistent agent reasoning, desktop control, application connectors, browser automation, document creation, workflow orchestration and evidence-aware verification.

Give it an outcome, not a twenty-step instruction manual. Chimera's architecture is designed to understand the goal, break it into work, choose from registered capabilities, request permission when an action matters, operate supported software, and check what actually happened.

The ambition is simple and unapologetic:

> **One agent that can move between the tools you already use, get useful work done, and show its receipts.**

Now imagine giving one prompt and moving between **Autodesk Fusion 360, 3ds Max, Maya, Blender, AutoCAD, Cadence, Proteus, Vivado, Word, Excel, PowerPoint, DaVinci Resolve, Photoshop, Illustrator, Premiere Pro, After Effects, VS Code, MATLAB, KiCad** and the rest of your digital toolbox. Build, calculate, design, edit, document, inspect, export.

And that's still just the warm-up. I'm running out of breath listing the apps. The bigger idea? Imagine describing the outcome once and having one agent coordinate the work across that entire toolbox, from the first design or document to the final render, report or export. **One prompt. One conversation. One coordinated workflow.** That's the scale of the Chimera ambition: not another app-specific copilot, but one agent designed to work across the apps where real work happens.

It is not tied to one model, one vendor, one application or one workflow. Run it with local GGUF models, connect an explicitly selected external provider when you choose, and grow its capabilities through an extensible connector system.

<p align="center">
  <img src="assets/chimera_workbench_top.webp" alt="Chimera desktop workbench, upper view" width="800"><br>
  <img src="assets/chimera_workbench_bottom.webp" alt="Chimera desktop workbench, lower view" width="800">
</p>

---

## The idea: from a prompt to completed work

Chimera combines the pieces that usually live in separate products:

| Layer | What Chimera brings together |
|---|---|
| **Intelligence** | Local LLMs, optional external model providers, structured decisions and persistent conversation context. |
| **Computer control** | Live application discovery, process-aware authorization, UI Automation, scoped keyboard and pointer input, and optional CUA transport. |
| **Application ecosystem** | Manifest-backed connectors and specialist workflows for applications and services. |
| **Creation** | Text files, Word documents, PDFs, browser downloads, Blender scenes and other bounded artifacts. |
| **Orchestration** | Plans, task checklists, multi-step workflows, dependencies, approvals and persisted run history. |
| **Verification** | Fresh observations, artifact inspection, independent checks and evidence-aware completion states. |
| **Governance** | Local-first execution, explicit permissions, operator-controlled skills and no silent hosted fallback. |

The work loop:

1. **Understand** the outcome and current context.
2. **Plan** the steps, dependencies and capabilities.
3. **Ask** before protected or state-changing actions.
4. **Act** through registered tools and application integrations.
5. **Inspect** the actual application or artifact state.
6. **Verify** the result and keep evidence.
7. **Report** what completed, what did not, and what remains.

A model response saying “done” is not the finish line. The file, application state or workflow result is.

---

## A desktop-wide ambition

Chimera is not meant to be another single-purpose AI for one application. Its target is the software ecosystem people already work in: office suites, creative tools, development environments, browsers, engineering software and 3D production.

### The kinds of applications Chimera is designed to work across

| Workspace | Examples |
|---|---|
| **Documents & office** | Microsoft Word, Excel, PowerPoint, Outlook, OneNote, LibreOffice Writer, Calc and Impress. |
| **Creative & video** | Adobe Photoshop, Illustrator, Premiere Pro, After Effects, DaVinci Resolve, Audacity, OBS Studio, GIMP and Krita. |
| **3D, CAD & design** | Blender, Autodesk Maya, 3ds Max, AutoCAD, Fusion, Inventor, Revit, SolidWorks, FreeCAD and KiCad. |
| **Development** | VS Code, Visual Studio, PyCharm, IntelliJ IDEA, Android Studio, GitHub Desktop, terminals and local development tools. |
| **Research & data** | Jupyter, MATLAB, spreadsheets, databases, technical viewers and analysis tools. |
| **Communication & productivity** | Microsoft Teams, Slack, Discord, Notion, Obsidian and supported web applications. |
| **Browsers & the web** | Microsoft Edge, Google Chrome, Firefox and isolated browser workflows. |

**This is the ecosystem Chimera is aiming at, not a claim that every application above already has a complete dedicated connector.** Today, the actual control surface depends on the integration available: a native connector, browser automation, Windows UI Automation or another supported interaction route. Some apps expose excellent controls; others need deeper, application-specific adapters.

The point of the architecture is that adding a new application should expand the same agent, not create another disconnected assistant.

---

## What is in the repository today

Chimera already has a growing set of working foundations and specialist integrations.

### Local-first model runtime

- Run downloadable open-weight models through the local Ollama runtime. The Model Hub quick setup targets **Google Gemma 4 31B Thinking** with native function calling, image input and a 4K memory-conscious default context profile (configurable up to the model's 256K context).
- Ollama must be installed separately. Chimera starts its loopback-only local server when needed; the roughly 20 GB Gemma 4 31B weights are pulled only after the operator presses **DOWNLOAD GEMMA 4 31B / SET AS DEFAULT** in Model Hub.
- Legacy GGUF models remain supported through configured llama.cpp `llama-server` or explicitly selected `llama-cli` profiles, but they are no longer the implicit agent fallback.
- Save model profiles, local defaults, runtime settings and conversation-level model selection.
- Use structured tool calls and provider-native message formats, including assistant tool-call history and returned tool results.
- Registered workspace, computer, application and agent tools are exposed to compatible local models through normalized JSON schemas. Gemma receives fresh screenshots as native image inputs so it can observe, act and re-observe through the same tool loop.
- No automatic hosted fallback when a local model fails.
- No silent model downloads or model switches.

Chimera's default agent path is **open-weight and local**. Hosted API profiles remain optional and must be explicitly configured and selected.

#### Check local hardware before loading a model

Open **Model Hub** for a memory snapshot. **Refresh memory estimates** repeats the check. For local Ollama profiles, **Save suggested context** appears when Chimera has a smaller recommendation. This changes only that profile's context for future requests. You can also enter an explicit context when creating a local profile. The selected model still needs to support the chosen context.

From a source checkout, run the same check without starting inference.

```powershell
python -m chimera.ollama_diagnostics --hardware-only --model gemma4:31b --context 4096
```

- The check reads available system RAM, the NVIDIA device with the most free memory via `nvidia-smi` where available, and installed and running models from Ollama's local `/api/tags` and `/api/ps` endpoints. It does not start Ollama, pull weights, change GPU settings or select another model. Unavailable measurements appear as unknown.
- For a fresh load, Chimera uses installed file size as a weight estimate, plus 1 GiB for runtime overhead and 256 KiB per context token. The built-in Gemma tag uses a 20 GB download estimate if the installed size is unavailable. These are planning assumptions. Actual memory use varies with architecture, quantization, cache format and concurrency.
- The estimate leaves 1 GiB of available RAM and 512 MiB of measured VRAM aside. It assumes an optimistic split across RAM and one GPU. For an already loaded model, Chimera shows reported GPU use and running context instead of charging the weights against free memory a second time. Check `ollama ps` for actual placement.
- A low-RAM warning suppresses automatic recommendations. If even the smallest context exceeds the budget, close other applications or choose smaller weights. A memory estimate alone cannot diagnose an HTTP 500.

#### Local tool discovery

For agent decisions, Ollama receives a shortlist based on the latest objective and the active plan. Chimera measures serialized tool definitions against a soft target of one third of the configured context. Named tools and eligible tools required by an active plan step can exceed that target. Explicit requests to list every capability retain the full eligible catalog.

When a tool is missing, the model can call `agent.find_tools` once per decision with an action, application or exact identifier. Chimera refreshes session eligibility and sends matching schemas for one more inference. Lookup performs no application action and creates no execution step. The `capability.lookup` event lists matching IDs without storing search text. Actions still pass through normal plan, permission and approval checks. Search ranking is lexical, so unusual wording can miss a tool. An exact identifier gives the most precise match.

#### Diagnose a local Ollama failure

From the repository root with the Python environment active, substitute your installed model tag and the context setting used by the failing session.

```powershell
python -m chimera.ollama_diagnostics --model gemma4:31b --context 4096
```

Chimera may start the installed Ollama server. It sends synthetic inputs through its local adapter and never executes proposed tools or downloads a model. The probe stops at the first failed stage with exit code 1. A received response only confirms that inference returned a usable message. It does not grade the answer.

| First failure | What to check |
| --- | --- |
| `short` | Check server availability, the installed model tag and the reported error kind. |
| `long` | The longer text failed without tools. Check context, memory and elapsed time. |
| `long_with_tools` | The same text worked without schemas. Check the extra request size and tool support. |
| All received | Compare the failing task's history, images and tool count with the synthetic requests. |

The JSON lines contain counters and classified errors. Request bytes include all serialized fields. Tool bytes measure the serialized tool list alone. Neither is a token count. Two attempts indicate that Ollama first returned HTTP 500 with an allocation error and Chimera retried once with a smaller batch. An unknown 500 alone cannot establish memory pressure.

The Ollama adapter budgets for the actual tool schemas and message formatting. It reserves space for replies and allows 512 tokens per image as a rough planning estimate. The model and resolution determine actual image cost. Under pressure, it first shortens older verified tool exchanges in the inference copy. If needed, it then retains marked excerpts of older assistant replies. It keeps the latest plain reply, user and system instructions, current turn, latest tool exchange, images, and failed or uncertain tool evidence. Stored conversations remain unchanged.

Check `history_bytes_saved` and `estimated_excess_tokens` in the diagnostic output. A positive excess means the estimate still exceeds the window after compaction. Chimera sends the protected content intact because the estimate is approximate. A zero excess cannot rule out a context error.

For a paused chat, match the UTC time in the notice with the Windows server log at `%LOCALAPPDATA%\Ollama\server.log`. The local `turn.paused` event also stores the diagnostic counters. Share the diagnostic rows instead of raw server logs, which may contain private information.

### Persistent agent runtime

- Conversations, messages and events stored locally in SQLite.
- Persistent model selection and Plan/Build mode.
- Registered tool dispatch with strict argument contracts.
- Approval pauses for protected actions, followed by controlled resumption.
- Bounded error feedback and correction attempts.
- Repeated identical failed calls are guarded against.
- Durable task and execution history.

### Project-scoped goal context and hosted-model privacy

- Local inference receives at most three relevant active/paused goal summaries from the exact project named by the selected workspace. Retrieval is deterministic and offline, weighting goal titles, tags, success criteria and descriptions.
- Hosted models receive **no persistent goal context by default**. The operator can explicitly enable sharing for the active conversation in **Goals & Ambitions**; every new conversation starts with sharing disabled.
- When enabled, only short summaries matching the current request and workspace project are included. The sharing setting does not expose workspace paths, files, evidence references, task history, tool results or the chat transcript.
- The current ranker uses local term and phrase relevance by default. An optional reranker can use an operator-selected **already-installed Ollama embedding model** through the loopback-only `/api/embed` endpoint. Chimera does not start Ollama, pull models or contact a remote embedding service for this feature.
- Local goal vectors are cached in SQLite by model name and a SHA-256 hash of the indexed goal text; changing a goal causes only its cached vector to be recomputed. If Ollama is unavailable, the model is missing, or an embedding response is invalid, the runtime falls back to the existing offline lexical ranking.
- Configure the model under **Goals & Ambitions → Optional Local Embedding Reranker**. Hosted goal sharing remains a separate per-conversation opt-in.

### Windows computer control

- Discover live applications and top-level windows.
- Bind authorization to the exact process and current conversation.
- Capture fresh Windows UI Automation observations.
- Read accessible text, values and supported grid information.
- Invoke controls, set values, toggle, select, expand, collapse and scroll where supported.
- Use foreground-scoped input for observed UIA targets when semantic actions are not available.
- Optional Cua Driver background snapshots and interactions when installed.
- Require separate approval for protected interactions and higher-risk escalation.
- Run general local shell commands for development tools, scripts and OS utilities. Every command requires Build Mode and a separate approval showing the exact command, absolute working directory and timeout; execution uses the signed-in user account without hidden elevation.
- Re-observe after actions instead of confusing input delivery with task completion.

A visible or installed application is not automatically authorized. Desktop control remains tied to a verified process and the operator's decision.

### Local Git workspace integration

Chimera includes a dedicated Git connector for the repository at the exact selected workspace root:

- Inspect branch/status, working-tree changes, staged and unstaged diffs, recent local commits and local branches.
- Stage up to 32 existing, explicitly named workspace-relative files per approval; directories and deletions are refused.
- Create and switch to a local branch, or commit only changes that are already staged.
- Keep every mutation behind a separate Build Mode operator approval.
- Use fixed Git argument vectors with no shell command construction; repository-root mismatches, path escapes and active clean filters are refused.
- Disable repository hooks and signing for connector-created commits and local branch switches.
- Expose no push, publish, remote credential, fetch or pull operation.

The connector does not replace the general terminal. It provides a narrower, auditable surface for common version-control work and is scoped to the selected workspace repository root.

### Local container sandbox

Chimera can run selected commands in a Docker-backed Linux container without replacing the existing approval-gated host terminal:

- Discover and inspect only images already present on the local Docker Engine, using full immutable `sha256` image IDs.
- Run an explicit argument vector, not a model-built shell command string.
- Require a separate Build Mode approval for the exact image ID, argv and timeout. The active session supplies the workspace, while mount/network/resource restrictions are fixed connector policy rather than model-controlled arguments.
- Disable container networking, image pulls, ports, health checks and privilege escalation; images with declared Docker `VOLUME` mounts are refused.
- Mount only the selected workspace, read-only at `/workspace`; the container root filesystem is also read-only.
- Run as an unprivileged UID with all Linux capabilities dropped, no-new-privileges, 1 GiB memory and swap limits, 2 CPU limit, 128-process limit, bounded temporary/shared memory and a 1 MiB rotating container log.
- Capture stdout/stderr with bounded buffers and terminate named containers on timeout.

The connector uses a fixed local Docker socket or named pipe and an empty per-call Docker CLI config. It does not use remote Docker contexts, registry credentials, image pulls, host home mounts, devices, or the Docker socket from inside the container. The boundary depends on Docker Engine and the host kernel, so it is not represented as a dedicated virtual machine.

### Python and Node REPL

Chimera also provides persistent, conversation-owned Python and Node.js REPL sessions inside the local container sandbox:

- Start a Python or Node.js interpreter using an image already installed in the local Docker Engine. Images are selected by immutable SHA-256 ID; no image pull or model download is performed.
- Execute code cells in the same interpreter session so variables and imports persist between approved calls.
- Require a separate Build Mode operator approval for session creation, every code cell, and session termination. Read-only session status does not require approval.
- Mount only the selected workspace, read-only at `/workspace`. Networking is disabled, the container root filesystem is read-only, and writable scratch space is limited to the bounded container `/tmp`.
- Apply the same non-root identity, dropped Linux capabilities, no-new-privileges, memory/swap, CPU, PID, shared-memory, log and output bounds as the container sandbox.
- Bind every REPL session to its creating conversation and exact resolved workspace. Sessions expire after 15 minutes of inactivity and are removed when stopped or when Chimera shuts down.

The REPL does not execute Python or Node.js on the host. It is an ephemeral analysis and execution surface, not a file-writing build environment; use a separately approved workspace operation for changes.

### Workspace file watcher

Chimera can monitor an explicitly selected workspace and publish debounced file-change events:

- Polls workspace metadata at a bounded 1–30 second interval (3 seconds by default) and debounces bursts before publishing events.
- Reports created, modified and deleted relative paths with timestamps and sizes; it never reads changed file contents or hashes.
- Skips common VCS, dependency, cache and build directories, and refuses to traverse symlinks or Windows reparse points.
- Binds every watch to the exact resolved workspace and conversation. Limits active watches to eight globally and two per conversation.
- Requires Build Mode operator approval to start and stop a watch. Polling queued events and inspecting status are read-only.
- Publishes change batches into the owning conversation's durable runtime event stream and retains a bounded in-memory queue for the agent to inspect. The agent can then use existing workspace read tools for analysis.

This first watcher release does **not** autonomously invoke a model when a change arrives. It sends a runtime notification and exposes a read-only event feed; analysis remains an explicit agent/user action. Watches are in-memory and end when Chimera exits. No new Python dependency is required.

### Browser automation

The browser connector uses an isolated Chromium session through Playwright rather than reusing the operator's everyday browser profile.

Supported operations include:

- Inspecting and navigating pages.
- Locating unique controls and interacting with supported elements.
- Filling ordinary text fields and selecting dropdown values.
- Uploading approved workspace files.
- Capturing screenshots and downloading files.

Browser mutations follow the runtime's approval policy. Page content is treated as untrusted input, and password fields are not filled by the agent.

### Files, Word documents and PDFs

Chimera includes bounded workspace operations for local file work:

- List files and inspect metadata.
- Search filenames and supported text content.
- Read text files within configured size limits.
- Create new text and source files.
- Generate genuine `.docx` Word documents.
- Generate PDFs and independently reopen them to verify extracted text and page structure.
- Refuse to overwrite an existing destination through built-in create operations.

This is the foundation for workflows such as reading a source text file, turning it into a formatted document, exporting a PDF and checking the finished artifact.

### Specialist application integrations

| Integration | Current role | Requirement |
|---|---|---|
| **Blender** | Validated primitive-scene recipes, saved BLEND projects, PNG previews, and approval-gated opening of an existing project in the interactive Blender window. | Blender installed locally; project creation/opening uses separate approval gates. |
| **Ghidra** | Installation discovery and bounded binary inspection, including supported strings and function analysis. | Ghidra and its required Java runtime. |
| **REA** | Built-in static artifact identification and inspection for supported binary formats. | No separate application for built-in analysis. |
| **Browser** | Isolated browser inspection and controlled web interaction. | Edge or Chrome executable and Playwright runtime. |

Connectors declare their identity, actions, argument schema, permissions, risk level, preconditions and availability. An installed application is not assumed to support every operation, and unavailable actions are reported rather than silently faked.

#### Try a local Blender scene

With Blender installed, select Ollama `qwen2.5:0.5b`, attach a writable workspace and use **Build** mode.

- “Create a blue ring in Blender.”
- “Render a red sphere left of a blue cube in Blender.”

The constrained route accepts one or two coloured primitives. Use **left of**, **right of**, **above** or **below** for pairs. Colours are red, green, blue, black and white. Shapes are cube, cone, cylinder, sphere, plane and torus. For pairs, Chimera parses the sentence and constrains each model response field to its expected value. It rejects any mismatch before proposing the tool call.

Review the project and preview paths before approval. Blender runs in the background. Repeat requests select a free matching pair of filenames, such as `blue-torus-2.blend` and `blue-torus-2.png`. To check both examples with the installed model in temporary workspaces, run `python -m scripts.blender_acceptance` from the repository root. This check automatically approves only the two exact test recipes.

### Workflows, goals and reusable skills

- Multi-step workflows with dependencies and persisted run state.
- Operator-owned goals with priorities, success criteria and attached evidence.
- Evidence-aware evaluation states: pass, fail, unknown and blocked.
- Execution trace review and secret redaction.
- Reusable skill proposals with declared steps, permissions and expected outputs.
- Operator approval before a proposed skill becomes an approved reusable capability.
- Automatic proposal extraction after a settled task has at least three completed tool actions across two distinct tools.
- Sanitized procedural memory: argument shapes, output-field names and generalized failure lessons; no run-specific file paths or document contents.
- Duplicate-trace detection that adds supporting task evidence instead of creating duplicate procedures.
- Append-only skill revision history, content rollback, operator locks and pinned procedures.
- Usage feedback. Two failed uses flag an approved skill for review and remove it from the agent's available skill catalog until an operator resolves the review.

The **Learning** workbench separates pending proposals from approved procedures. New skills are never auto-approved, do not grant permissions, and are loaded only on demand. Current tool contracts, fresh application observations, approval gates and postcondition verification remain authoritative on every run.

Chimera's learning direction is governed experience capture, not unrestricted self-modification. The current loop is event-driven at task completion; it does not run an autonomous background LLM curator or rewrite approved procedures in place.

---

## The workbench

The Flet desktop workbench brings the systems into one place:

| Area | What it is for |
|---|---|
| **Chat Workbench** | Persistent conversations, task requests, tool activity and Plan/Build controls. |
| **Model Bay** | Local model configuration, runtime status and provider profiles. |
| **Applications** | Installed/running application discovery and connector availability. |
| **Workflow Studio** | Structured workflow creation and execution. |
| **Capabilities** | Built-in capabilities and custom capability proposals. |
| **Learning** | Sanitized experience-to-skill proposals, operator review, version history and usage health. |
| **Goal Ledger** | Long-lived goals, success criteria and evidence. |
| **Run History** | Workflow runs, tool outcomes and execution events. |

The interface is designed around a clear distinction between planning, approved execution and verified outcomes.

---

## Approval, safety and evidence

Chimera's philosophy is not “let the model do whatever it wants.” It is **give the model useful capabilities, then make authority explicit**.

**Plan Mode** supports reasoning, preparation and permitted inspection. Protected operations remain blocked.

**Build Mode** enables governed execution. Actions that change files, application state or external resources are checked against their declared permissions and risk level. Where approval is required, Chimera pauses and shows the exact operation and arguments.

The runtime is built to:

- Validate tool arguments against registered contracts.
- Check application operations against connector manifests.
- Tie Windows interactions to a live process and fresh UI observation.
- Keep filesystem access within the selected workspace scope.
- Verify generated documents after writing.
- Distinguish success from attempted, failed, blocked or unverified work.
- Avoid silently changing model providers or escalating an action.

**The agent proposes. The operator authorizes. The runtime executes. Evidence decides.** General command execution is powerful by design, but it is never silently auto-approved: each exact command is reviewed and run as the current user, with no implicit administrator elevation.

---

## Local-first by design

Your computer should not need to send every thought, file or task to a remote service.

- Local GGUF inference is supported through llama.cpp.
- External model APIs are optional and explicitly selected.
- Model files and inference executables remain under operator control.
- Browser automation uses an isolated profile.
- Desktop and filesystem actions run with the current Windows user's permissions.
- No hidden elevation, silent model downloads or automatic hosted fallback.

Local-first is an architectural choice, not just a badge.

---

## Install on Windows

### Requirements

- Windows 10 or Windows 11, 64-bit.
- Python 3.11 or newer for a source checkout.
- Internet access during initial dependency installation.
- WinGet for optional companion-app setup.
- **Recommended local agent setup:** install the Ollama desktop runtime, then download Gemma 4 31B Thinking from Chimera's Model Hub (approximately 20 GB). Start at 4K context; raising context increases memory use substantially. Google's Q4 loading estimate is about 17.5 GB before additional context cache.
- **Legacy local setup (optional):** a GGUF model and matching llama.cpp executable.

### 1. Clone the repository

```powershell
git clone https://github.com/Parth-Surve2007/Chimera.git
cd Chimera
```

### 2. Run the setup helper

```bat
scripts\setup_windows.bat
```

The helper installs Chimera and its test/packaging dependencies into the active global Python user installation. It does not create a virtual environment.

When WinGet is available, the helper offers optional setup for Blender, Eclipse Temurin JDK 25 and Ghidra. Review installation prompts and Windows permission dialogs. The setup process does not download a GGUF model.

### 3. Launch Chimera

```powershell
python -m chimera
```

The first launch creates the local Chimera data directory. Source runs use `.chimera\` in the repository unless `CHIMERA_DATA_DIR` is set. Packaged runs use the current user's LocalAppData directory.

### 4. Configure a local model

1. Open **Model Bay**.
2. Select your GGUF model.
3. Select the matching `llama-server.exe` for persistent inference, or configure `llama-cli.exe` for one-shot mode.
4. Start with **APPLY LOW-MEMORY PRESET**: 4K context, 384 output tokens, 4 CPU threads and adaptive GPU offload. This is the safer starting point for a 16 GB RAM system.
5. Save the configuration and load the model. The llama-server must restart to apply changed settings.

Existing saved inference budgets are preserved. Larger context and output budgets are an explicit choice, not a silent migration.

Chimera does not silently change providers, download a model or fall back to a hosted service when local inference fails. Hosted API profiles can be configured separately and selected explicitly.

### Optional local vision

Configure a compatible local multimodal model and llama.cpp server before launching Chimera:

```powershell
$env:CHIMERA_VISION_MODEL_PATH="C:\Models\vision-model.gguf"
$env:CHIMERA_VISION_SERVER="C:\llama.cpp\llama-server.exe"
$env:CHIMERA_VISION_MMPROJ_PATH="C:\Models\mmproj.gguf"
```

The model, projector and llama.cpp build must be compatible. Vision is opt-in and does not grant desktop interaction permissions.

---

## Build a portable Windows application

From the repository root, run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\build_windows.ps1"
```

The script runs the configured tests and compile checks, prepares the Flet desktop client, creates the frozen application and writes:

```text
dist\
├── Chimera\
│   └── Chimera.exe
└── Chimera-Windows-portable.zip
```

To skip tests only when you have already run them and intentionally want to bypass them during packaging:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\build_windows.ps1" -SkipTests
```

The portable application bundles its Python runtime and Flet desktop client. GGUF model files, llama.cpp executables, Blender and Ghidra remain separate local installations.

---

## Development

Install source and test dependencies:

```powershell
python -m pip install --user -e ".[test]"
```

Enable the optional Cua Driver backend:

```powershell
python -m pip install --user -e ".[computer-use]"
```

To read visible English labels in an authorized Windows app, install Tesseract with English data. Put it on PATH or set the executable before launching Chimera.

```powershell
$env:CHIMERA_TESSERACT = "C:\Program Files\Tesseract-OCR\tesseract.exe"
```

Try “Read the current window with OCR and find Run Check. Tell me if there is more than one match.” The agent can call `computer.cua_capture_window` with `ocr_query` set to a label or `*` for up to 24 words. This requires Cua Driver, an authorized app and capture approval. OCR uses the original window pixels and skips JPEG export. Recognized text enters the session history and model context. Use a local provider for private content.

Each match gives confidence, bounds and a center in window screenshot pixels. Recheck duplicates and truncated results. The agent can propose a separately approved `computer.cua_click` with the same snapshot reference, then capture again. OCR can miss text or confuse labels and does not prove an action succeeded. Icons without text need accessibility or vision support.

For the optional real browser test, install Playwright Chromium and Tesseract, set `CHIMERA_TEST_OCR=1` and run `python -m pytest tests/test_window_ocr.py -q`. Set `CHIMERA_CHROMIUM` to use a specific browser executable.

Run the CI test selection:

```powershell
python -m pytest tests/ --ignore=tests/test_ui.py -q
```

Run the full local suite:

```powershell
python -m pytest -q
```

Compile-check the application and tests:

```powershell
python -m compileall -q chimera tests
```

### Repository map

```text
chimera/
├── agent_runtime.py        # Persistent sessions, tool policy and execution loop
├── local_model.py          # Local llama.cpp reasoning and prompt construction
├── model_hub.py            # Model profiles and explicit provider selection
├── tools.py                # Bounded workspace tools
├── task_execution.py       # Durable task, checklist and tool-evidence ledger
├── task_planning.py        # Versioned dependency plans and evidence-gated step transitions
├── documents.py            # Word document generation
├── pdf_documents.py        # PDF generation and verification
├── builtin_capabilities.py # First-party capability inventory
├── computer_use.py         # Windows desktop discovery and interaction
├── computer_runtime.py     # Process authorization and UIA evidence
├── cua_backend.py          # Optional Cua Driver transport
├── scoped_input.py         # Approved scoped pointer and keyboard input
├── applications/           # Connector SDK, registry and integrations
├── reverse_engineering/    # REA static analysis engine
├── learning.py             # Trace review and governed skill proposals
├── goals.py                # Operator-owned goals and evidence
├── workflow.py             # Governed workflow execution
├── evaluation.py           # Evidence-aware acceptance evaluation
└── ui.py                   # Flet desktop workbench

scripts/
├── setup_windows.bat       # Dependencies and optional companion setup
├── install_ghidra.ps1      # Official Ghidra release installer
└── build_windows.ps1       # Tests, Flet client prep and portable package
```

### Runtime architecture

```mermaid
flowchart TB
    USER["User goal / natural-language request"]
    UI["Chimera Desktop Workbench<br/>Chat · Model Bay · Applications · Workflow Studio"]
    RUNTIME["AgentRuntime<br/>Persistent session · task state · tool dispatch"]
    PROVIDER["Selected model provider<br/>Local llama.cpp / GGUF or explicitly configured API"]
    POLICY{"TaskPolicy<br/>Schema · mode · scope · risk"}
    APPROVAL["Operator reviews the exact protected action"]
    TOOLS["Registered capability tools"]
    ENV["Authorized digital environment<br/>Workspace · Windows apps · browser · specialist connectors"]
    VERIFY{"Postcondition and evidence checks"}
    STORE[("SQLite persistence<br/>Messages · events · runs · goals")]
    RESULT["Result reported with evidence<br/>Completed · partial · blocked · failed · unknown"]

    USER --> UI --> RUNTIME
    RUNTIME <-->|Context and structured decisions| PROVIDER
    RUNTIME --> POLICY
    POLICY -->|Low-risk / permitted| TOOLS
    POLICY -->|Approval required| APPROVAL
    APPROVAL -->|Approved| TOOLS
    APPROVAL -->|Rejected| RESULT
    TOOLS --> ENV --> VERIFY
    VERIFY -->|Observed outcome| RUNTIME
    RUNTIME --> STORE
    VERIFY --> RESULT
    RESULT --> UI
```

---

## The roadmap: a computer agent, not another chatbot

The long-term direction is to make Chimera a capable, extensible operator for the digital workspace:

- **More applications:** deeper native connectors for office, creative, engineering, development and productivity software.
- **Richer computer use:** better handling of complex interfaces, multi-window work and applications with limited accessibility support.
- **Stronger local intelligence:** efficient model routing, model-specific tool use and local multimodal perception.
- **Long-running work:** durable plans, resumable execution, dependencies and recovery from partial progress.
- **Better verification:** independent checks for documents, media, code, scenes and application state.
- **Reusable expertise:** operator-approved skills that capture successful workflows without granting themselves new permissions.
- **A larger ecosystem:** an open connector and capability SDK so developers can teach Chimera new tools without rebuilding the agent.

The goal is not to replace every application. It is to give one agent a useful, governed way to work across them.


### Current implementation boundary

The repository already has the local model/runtime foundation, governed workspace and desktop tools, browser and specialist connector foundations, a persistent task ledger, read-only delegated investigations and crash-aware tool recovery. The current executor is still primarily a **single active tool-call loop**. It does not yet provide unrestricted multi-application autonomy, broad parallel DAG execution or independent verification for every application action.

The next orchestration milestone introduces a durable dependency graph and evidence-gated step completion. It is deliberately one active step at a time: this makes dependencies and authority explicit before parallel execution is attempted. The application list above remains the target ecosystem; each connector's actual support must be certified by application/version/action and live acceptance evidence.

See [docs/CHIMERA_NORTH_STAR.md](docs/CHIMERA_NORTH_STAR.md) for the current-vs-target gap analysis and the recommended development sequence.

---

## Compatibility, honestly

Chimera is an ambitious computer-work platform, not a guarantee that every third-party application can already be automated in every situation.

- Windows desktop automation depends on the controls exposed by the target application.
- A visible application is not automatically authorized.
- Some applications expose incomplete or no useful UI Automation information.
- Blender scene generation currently targets validated primitive-based recipes rather than unrestricted modelling.
- Ghidra-backed operations depend on the external installation and Java runtime.
- Browser automation requires an installed Edge or Chrome executable and a working Playwright runtime.
- Gemma 4 31B is a large model. Its actual speed and memory requirements depend on quantization, Ollama backend, context length and CPU/GPU offload; a 20 GB model download is not a promise that it will fit in GPU memory.
- The Gemma 4 31B Ollama profile accepts screenshots as native image inputs. The separate GGUF vision path remains optional for legacy/local adapters.

When a capability is unavailable, Chimera should say so rather than pretend the task succeeded. That discipline is what makes broader computer control worth building.

---

## License

Chimera is distributed under the **GNU General Public License v3.0 only (GPL-3.0-only)**. The complete license text is available in [`LICENSE`](LICENSE).

This license applies to the Chimera project code covered by its respective copyright holders. Third-party dependencies, external applications, model weights, tools, and user-provided assets remain subject to their own licenses and terms.

---

## Contributing

Issues, focused pull requests, tests, connector improvements and documentation fixes are welcome.

A useful contribution includes:

1. A clear problem statement and expected behaviour.
2. Tests for new tool, policy or persistence behaviour.
3. Honest capability and failure reporting.
4. No hidden hosted fallback, silent downloads or unapproved protected changes.

For application integrations, prefer a manifest-backed connector with explicit permissions, argument validation, availability reporting and tests.

---

## Useful links

- [Repository](https://github.com/Parth-Surve2007/Chimera)
- [Issues](https://github.com/Parth-Surve2007/Chimera/issues)
- [Blender](https://www.blender.org/download/)
- [Ghidra releases](https://github.com/NationalSecurityAgency/ghidra/releases)
- [Ghidra installation guide](https://github.com/NationalSecurityAgency/ghidra/blob/master/GhidraDocs/GettingStarted.md)
- [Eclipse Temurin](https://adoptium.net/installation/)
- [WinGet documentation](https://learn.microsoft.com/windows/package-manager/winget/)

---

<p align="center">
  <strong>CHIMERA</strong><br>
  <em>Local intelligence. Desktop-wide ambition. Work with evidence.</em>
</p>


### Safe workspace source editing

`workspace.edit_file` patches one exact, unique text block in an existing UTF-8 source or text file. The caller must provide the file's current SHA-256 and the exact old/new text. Chimera rejects stale hashes, multiple matches, symlink/reparse paths, unsupported file types, and edits above 2 MB. It preflights the patch before showing the approval request, writes through a same-directory temporary file followed by an atomic replace, and returns before/after hashes plus an independent byte check. It never silently overwrites a file or applies a fuzzy patch.

### Bounded one-shot command execution

`computer.run_command` drains stdout and stderr concurrently instead of collecting unlimited output in memory. It retains at most 24,000 characters per stream, marks truncated output, applies the configured timeout, and attempts to terminate process identities observed below the approved shell if the timeout fires or descendants keep output pipes open. The result reports whether both output streams drained. Use the interactive session tools for servers, watchers, and programs that need ongoing input.

### Interactive local terminal sessions

Chimera can keep approved command-line processes alive for workflows that do not fit a one-shot shell call:

- computer.start_command starts a development server, watcher, REPL, or interactive CLI in an existing working directory. Build Mode and approval of the exact command, directory, and runtime are required.
- computer.command_status reads process state and bounded stdout/stderr output. Output is returned oldest-first in pages; pass next_sequence as after_sequence and keep reading while more_output_available is true. The session manager tracks observed child processes by PID and creation time, so a shell root can exit while process_status remains running for a surviving child. In that case root_exited is true and live_descendant_processes reports tracked children. An approved stop targets the tracked process tree, including descendants that outlive the shell. A process may enter draining after the full tree exits while its final output pipes close. process_tree_exited and streams_drained must both be true before treating it as fully finished. output_truncated signals that older output was evicted from the bounded buffer. Status is read-only and available in Plan Mode.
- computer.write_command_stdin sends exact text to a running process. Each input is separately approved.
- computer.stop_command stops the process tree after explicit approval.

Sessions are scoped to the Chimera conversation that created them, run as the signed-in user without implicit elevation, have a maximum runtime of 30 minutes, and retain at most 128 KB of output per process. Chimera limits the number of concurrent sessions and stops remaining sessions during runtime shutdown. These are local process controls, not a remote shell or privilege-escalation mechanism.
