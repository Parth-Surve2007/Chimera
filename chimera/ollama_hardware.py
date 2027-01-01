"""Read-only machine measurements and conservative Ollama sizing guidance."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from .providers.ollama_manager import DEFAULT_MODEL, _hidden_process_kwargs

GIB = 1024 ** 3
MIB = 1024 ** 2


@dataclass(frozen=True)
class Memory:
    total: int
    available: int


@dataclass(frozen=True)
class Snapshot:
    ram: Memory | None
    gpu: Memory | None
    installed: dict
    running: dict


def _ram():
    try:
        import psutil
        vm = psutil.virtual_memory()
        if vm.total > 0 and 0 <= vm.available <= vm.total:
            return Memory(vm.total, vm.available)
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    return None


def _gpu():
    # Avoid resolving an executable from the user's current project directory.
    if os.name == "nt":
        paths = [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/nvidia-smi.exe",
                 Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation/NVSMI/nvidia-smi.exe"]
    else:
        paths = [Path("/usr/bin/nvidia-smi"), Path("/usr/local/bin/nvidia-smi")]
    for path in paths:
        try:
            if not path.is_absolute() or not path.is_file():
                continue
            output = subprocess.run(
                [str(path), "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3, check=True, **_hidden_process_kwargs(),
            ).stdout
        except (OSError, subprocess.SubprocessError, UnicodeError):
            continue
        devices = []
        for line in output.splitlines():
            try:
                total, free = map(int, line.split(","))
            except ValueError:
                continue
            if total > 0 and 0 <= free <= total:
                devices.append(Memory(total * MIB, free * MIB))
        if devices:
            return max(devices, key=lambda device: device.available)
    return None


def _inventory(endpoint):
    # Direct loopback GET only. No proxy, redirects, server launch or inference.
    conn = HTTPConnection("127.0.0.1", 11434, timeout=1.5)
    try:
        conn.request("GET", endpoint)
        response = conn.getresponse()
        if response.status != 200:
            return {}
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            return {}
        data = json.loads(body)
        rows = data.get("models") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return {}
        return {row["name"]: row for row in rows
                if isinstance(row, dict) and isinstance(row.get("name"), str)}
    except (OSError, HTTPException, ValueError, RecursionError):
        return {}
    finally:
        conn.close()


def snapshot():
    return Snapshot(_ram(), _gpu(), _inventory("/api/tags"), _inventory("/api/ps"))


def _number(value):
    return value if type(value) is int and 0 < value < 2 ** 60 else None


def _model(rows, tag):
    if tag in rows:
        return rows[tag]
    if ":" not in tag.rsplit("/", 1)[-1]:
        return rows.get(tag + ":latest", {})
    return {}


def _gib(size):
    return round(size / GIB, 2) if size is not None else None


def assess(machine, tag, context):
    """Estimate a fresh load, or describe an already resident model separately."""
    context = max(2048, min(262144, _number(context) or 4096))
    ram, gpu = machine.ram, machine.gpu
    installed = _model(machine.installed, tag)
    loaded = _model(machine.running, tag)
    weights = _number(installed.get("size"))
    source = "installed file" if weights else "unknown"
    if not weights and tag == DEFAULT_MODEL:
        weights, source = 20_000_000_000, "approximate Gemma download"
    # Planning allowances only. Cache layout, quantization and parallelism vary.
    def required(tokens):
        return weights + GIB + tokens * 256 * 1024 if weights else None

    needed = required(context)
    live_vram = loaded.get("size_vram")
    if type(live_vram) is not int or not 0 <= live_vram < 2 ** 60:
        live_vram = None
    pressure = bool(ram and ram.available < max(GIB, ram.total // 10))
    suggested = None
    if loaded:
        state = "loaded"
        advice = "Model already loaded. Check ollama ps for the actual CPU/GPU split."
        live_context = _number(loaded.get("context_length"))
        if live_context and context > live_context:
            advice += " The selected context is larger than the running context and may require a reload."
        if live_context and 2048 <= live_context < context and not pressure:
            suggested = live_context
    elif not ram or not needed:
        state = "unknown"
        advice = "Unable to estimate fit. Check available RAM and the installed tag in ollama list."
    else:
        # Use one GPU only. Combined headroom is an optimistic split, not a guarantee.
        headroom = max(0, ram.available - GIB) + (max(0, gpu.available - 512 * MIB) if gpu else 0)
        candidates = [n for n in (context, 32768, 16384, 8192, 4096, 2048)
                      if n <= context and required(n) <= headroom]
        if not candidates:
            state = "limited"
            advice = "Even 2048 tokens exceed the measured budget. Free memory or try smaller weights."
        else:
            suggested = max(candidates)
            state = "reduce" if suggested < context else "within_estimate"
            if gpu and needed <= gpu.available - 512 * MIB:
                advice = "GPU memory may cover this load. Check placement with ollama ps."
            elif gpu:
                advice = "Expect some CPU offload. Check GPU usage with ollama ps."
            else:
                advice = "Estimate uses available RAM only. GPU offload is unknown."
    if pressure:
        suggested = None
        if state == "within_estimate":
            state = "pressure"
        advice += " Low available RAM. Close memory-heavy apps and check again."
    if gpu and gpu.available < 512 * MIB:
        advice += " Less than 512 MiB of GPU memory is free."
    return {
        "state": state, "context": context, "suggested_context": suggested,
        "ram_gib": _gib(ram.total) if ram else None,
        "available_ram_gib": _gib(ram.available) if ram else None,
        "vram_gib": _gib(gpu.total) if gpu else None,
        "free_vram_gib": _gib(gpu.available) if gpu else None,
        "weights_gib": _gib(weights), "weight_source": source,
        "estimated_load_gib": _gib(needed), "low_ram": pressure,
        "running_context": _number(loaded.get("context_length")),
        "running_vram_gib": _gib(live_vram),
        "advice": advice,
    }


def summary(report):
    def memory(free, total):
        return f"{free:.1f} of {total:.1f} GiB free" if total is not None else "unknown"

    load = report["estimated_load_gib"]
    lines = [f"RAM {memory(report['available_ram_gib'], report['ram_gib'])}  ·  "
             f"NVIDIA VRAM {memory(report['free_vram_gib'], report['vram_gib'])}"]
    if report["state"] == "loaded":
        if report["running_vram_gib"] is not None:
            lines.append(f"Ollama reports {report['running_vram_gib']:.1f} GiB on GPU")
        live = report["running_context"] or "unknown"
        lines.append(f"Running context {live}  ·  Selected {report['context']}")
    elif load:
        lines.append(f"Rough load at {report['context']} tokens ≈ {load:.1f} GiB ({report['weight_source']} + allowances)")
    else:
        lines.append(f"Selected context {report['context']} tokens")
    if report["suggested_context"]:
        lines.append(f"Suggested starting context {report['suggested_context']} tokens")
    lines.append(report["advice"])
    return "\n".join(lines)
