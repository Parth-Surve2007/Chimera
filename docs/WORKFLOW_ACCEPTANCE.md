# Workflow acceptance

Run these commands from a checkout with the project installed. Test dependencies are available via `python -m pip install -e ".[test]"`. The Windows desktop package must be rebuilt to include the spreadsheet and presentation dependencies.

## Fast runtime checks

```sh
python -m chimera.workflow_benchmark
python -m chimera.workflow_benchmark --case pair
python -m unittest discover -s tests -p 'test_workflow_benchmark.py'
```

The CLI prints JSON and exits nonzero if any selected case fails, is blocked, or encounters an error. Cases cover a text file, a Word document, a PDF, a copy from a seeded file and a two-output Word/PDF request, and a quote derived from Word and Excel inputs. The runtime, approval store, document writers and independent verifiers are real. Default decisions come from a deterministic script.

Each case uses a temporary workspace and an isolated conversation database. The harness only forwards exact fixture actions and approves each expected write once. This limited fixture authority applies inside the benchmark only. A claim of success without matching verified tool events fails. The report includes decisions, attempts, verified actions, approvals, elapsed milliseconds and any token counts supplied by the adapter. Reported token usage may be estimated.

## Local model check

```sh
python -m chimera.workflow_benchmark --ollama gemma4:31b --case pair
```

Supply the exact tag of a locally installed Ollama model. The adapter may start an installed server on loopback. There is no pull step or alternative provider. The local-mode score measures precise tool use on these fixtures. It includes a narrow tool catalogue and strict content, argument and ordering checks. It does not measure general language quality, unrestricted planning, UI manipulation or latency on other hardware.

## Live Blender and document checks

On Linux or macOS, run the following with a local Blender installation.

```sh
CHIMERA_TEST_BLENDER=1 python -m unittest discover -s tests -p 'test_blender_evidence.py'
CHIMERA_TEST_BLENDER=1 python -m unittest discover -s tests -p 'test_blender_workflow.py'
```

On Windows, run these commands in PowerShell.

```powershell
$env:CHIMERA_TEST_BLENDER = "1"
python -m unittest discover -s tests -p "test_blender_evidence.py"
python -m unittest discover -s tests -p "test_blender_workflow.py"
Remove-Item Env:CHIMERA_TEST_BLENDER
```

Set `CHIMERA_BLENDER_EXECUTABLE` if Blender is outside the search path. The tests use a real CPU Cycles render and a second process with automatic script execution disabled. A private staging directory contains the initial files. Inspection compares saved mesh topology, names, transforms, shader values, bevels, camera bounds and render settings against the validated recipe. PNG checks cover decoding, dimensions and color variation. Exclusive publication protects existing output names. Read-back compares both published files with their fingerprints. No assessment of artistic quality is implied.

The integration test drives the real runtime with a scripted planner and a separate approval for each fixed action. It renders a 16-mesh gate, writes a per-component Excel inventory with a cached count, embeds the measured mesh count and file fingerprint prefixes in a PDF, and assembles a PowerPoint review with the rendered image and a comparison of geometry counts. It checks the saved spreadsheet, report, image bytes in the deck and settled dependency plan. The spreadsheet lists modeled objects, not electrical procurement quantities or a validated circuit.

### Recorded development run

On 27 December 2026 the Linux environment with Blender 4.3.2 passed the six-primitive render, altered-preview rejection and the three-action gate workflow. The scripted cases passed. The Ollama transport was checked using a simulated HTTP response. Live model reasoning, physical Windows input, Office desktop interaction and portable packaging still require separate runs.

## Workbook action

`workspace.create_workbook` takes a new workspace-relative `.xlsx` path and a JSON string named `recipe_json`. The following example shows the decoded recipe.

```json
{
  "sheets": [{
    "name": "Parts",
    "headers": ["Component", "Quantity", "Unit price"],
    "rows": [["Servo", 1, 145], ["Indicator", 2, 2.5]],
    "product": ["Quantity", "Unit price", "Amount"],
    "totals": ["Amount"]
  }]
}
```

The writer computes product formulas and column totals and stores their cached values. An independent reader checks sheets, dimensions, formulas and values after writing. Raw strings stay literal, including text beginning with an equals sign. The writer requires a new file. Use `workspace.read_workbook` to inspect existing worksheets. Formulas are never executed and cached values may be stale. Use `workspace.read_document` for Word body text or the text layer of a PDF.

## PowerPoint creation

Use `workspace.create_presentation` in Build Mode with a new workspace-relative `.pptx` path and a `recipe_json` string. This decoded example produces a cover and two content slides.

```json
{
  "title": "Gate assembly",
  "subtitle": "Review of the modeled components",
  "slides": [
    {"title": "Assembly", "points": ["16 meshes", "16 inventory entries"]},
    {"title": "Geometry by type", "bars": [["Cubes", 13], ["Cylinders", 3]]}
  ]
}
```

For an illustrated slide, add an `image` object alongside `points` with a workspace-relative `path` and exact `sha256` from file inspection. Images are embedded unchanged, including metadata. A changed source invalidates approval. Supply up to 15 content slides. Each accepts 1–4 points, 1–3 points with an image, or 2–5 bars. Bars are editable shapes.

The writer reopens the in-memory deck before exclusive creation. The verifier reads the saved file and checks its fingerprint, ordered text, image fingerprints, bar widths and shape bounds. These checks do not assess font substitution or wrapping in desktop PowerPoint.

```sh
python -m unittest discover -s tests -p 'test_presentations.py'
```
