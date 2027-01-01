"""Compare local inference requests without executing model-proposed actions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .providers.adapters.ollama_adapter import OllamaAdapter
from .providers.base import ProviderConfig
from .providers.errors import ProviderConnectionError, ProviderMalformedResponseError
from .providers.ollama_failures import OllamaRequestError
from .providers.schemas import ApiDialect, GenerationRequest, NormalizedMessage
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
        request = GenerationRequest(model=adapter.model_id, tools=catalog,
                                    messages=(NormalizedMessage(role="user", content=text),))
        report = {}
        try:
            result = adapter.generate(request, diagnostics=report)
        except OllamaRequestError as exc:
            yield {"stage": stage, "status": "failed", "http": exc.status_code, **exc.report}
            return
        except ProviderConnectionError as exc:
            yield {"stage": stage, "status": "failed", "http": exc.status_code,
                   "kind": "model_missing" if exc.status_code == 404 else "connection"}
            return
        except ProviderMalformedResponseError:
            yield {"stage": stage, "status": "failed", "kind": "malformed_response"}
            return
        yield {"stage": stage, "status": "received", "proposed_tools": len(result.tool_calls), **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Installed Ollama model tag")
    parser.add_argument("--context", type=int, default=4096)
    parser.add_argument("--hardware-only", action="store_true",
                        help="Report local memory and sizing advice without starting Ollama or inference")
    args = parser.parse_args(argv)
    if not args.model.strip() or not 2048 <= args.context <= 262144:
        parser.error("Supply a model tag and context between 2048 and 262144.")
    if args.hardware_only:
        from .ollama_hardware import assess, snapshot
        print(json.dumps(assess(snapshot(), args.model.strip(), args.context)))
        return 0
    config = ProviderConfig("ollama", "Local", ApiDialect.OLLAMA, hosted=False,
                            context_limit=args.context)
    config.default_model = args.model.strip()
    with TemporaryDirectory() as folder:
        usage = UniversalUsageAccountant(Path(folder) / "usage.json")
        for row in probe(OllamaAdapter(config, accountant=usage)):
            print(json.dumps(row), flush=True)
            if row["status"] == "failed":
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
