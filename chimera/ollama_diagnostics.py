"""Compare local inference requests without executing model-proposed actions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .providers.adapters.ollama_adapter import OllamaAdapter
from .providers.base import ProviderConfig
from .ollama_benchmark import attempt_inference, benchmark, declarations
from .providers.schemas import ApiDialect, NormalizedMessage
from .providers.usage import UniversalUsageAccountant
from .tools import tool_catalog


def probe(adapter):
    """Yield one sanitized record per stage and stop at the first failure."""
    long_text = "\n".join(f"Row {i}: inventory count {i % 7}." for i in range(160))
    long_text += "\nReply only with the count for row 135. Do not use tools."
    tools = tuple({"id": "workspace." + key, **spec}
                  for key, spec in tool_catalog()["operations"].items()
                  if spec["permission"] == "workspace.read" and "." not in key)
    for stage, text, catalog in (("short", "Hi. Reply only OK.", ()),
                                 ("long", long_text, ()),
                                 ("long_with_tools", long_text, tools)):
        response, row = attempt_inference(adapter, stage, (NormalizedMessage(role="user", content=text),), catalog)
        yield row
        if response is None:
            return


def run_local_checks(model, context, *, grade=False):
    config = ProviderConfig("ollama", "Local", ApiDialect.OLLAMA, hosted=False,
                            context_limit=context)
    config.default_model = model
    with TemporaryDirectory() as folder:
        usage = UniversalUsageAccountant(Path(folder) / "usage.json")
        checks = benchmark if grade else probe
        yield from checks(OllamaAdapter(config, accountant=usage))


def benchmark_summary(model, context):
    lines = []
    for row in run_local_checks(model, context, grade=True):
        if row["stage"] == "metadata":
            features = ", ".join(row.get("declared", [])) or "unknown"
            maximum = row.get("max_context")
            lines.append(f"Declared features: {features} · Model context: {maximum or 'unknown'}")
            if maximum and context > maximum:
                lines.append("Selected context exceeds the declared model limit.")
            continue
        stage = row["stage"].replace("_", " ").capitalize()
        reason = f" ({row['kind']})" if row["status"] != "passed" else ""
        duration = f" · {row['elapsed_ms']} ms" if "elapsed_ms" in row else ""
        lines.append(f"{stage}: {row['status']}{reason}{duration}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Installed Ollama model tag")
    parser.add_argument("--context", type=int, default=4096)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--capabilities", action="store_true", help="Read local model declarations without inference")
    modes.add_argument("--benchmark", action="store_true", help="Grade synthetic inference and tool proposals")
    modes.add_argument("--hardware-only", action="store_true",
                        help="Report local memory and sizing advice without starting Ollama or inference")
    args = parser.parse_args(argv)
    if not args.model.strip() or not 2048 <= args.context <= 262144:
        parser.error("Supply a model tag and context between 2048 and 262144.")
    if args.capabilities:
        result = declarations(args.model.strip())
        print(json.dumps(result))
        return 0 if result["status"] == "reported" else 1
    if args.hardware_only:
        from .ollama_hardware import assess, snapshot
        print(json.dumps(assess(snapshot(), args.model.strip(), args.context)))
        return 0
    failed = False
    for row in run_local_checks(args.model.strip(), args.context, grade=args.benchmark):
        print(json.dumps(row), flush=True)
        if row["status"] == "failed":
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
