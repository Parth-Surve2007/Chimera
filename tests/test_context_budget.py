from types import SimpleNamespace

from chimera.agent_runtime import AgentMessage, AgentRuntime, AgentSessionStore
from chimera.context_budget import estimate_context_budget, estimate_tokens


def test_estimate_tokens_is_deterministic_and_utf8_aware():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 2
    assert estimate_tokens("नमस्ते") >= estimate_tokens("abc")


def test_context_budget_includes_messages_tool_schemas_and_output_reserve():
    provider = SimpleNamespace(
        profile=SimpleNamespace(model_id="fixture-model", context_limit=4096),
        config=SimpleNamespace(max_tokens=512),
    )
    messages = [
        AgentMessage("m1", "s1", "system", "trusted local context", "now"),
        AgentMessage("m2", "s1", "user", "Inspect this project", "now"),
    ]
    catalog = {
        "tools": [
            {"id": "workspace.list_files", "description": "List workspace files", "arguments": {}},
            {"id": "workspace.read_text", "description": "Read file text", "arguments": {"path": "string"}},
        ]
    }

    report = estimate_context_budget(messages, catalog, provider)

    assert report["status"] == "ok"
    assert report["confidence"] == "rough_estimate"
    assert report["model"] == "fixture-model"
    assert report["message_count"] == 2
    assert report["tool_count"] == 2
    assert report["estimated_message_tokens"] > 0
    assert report["estimated_tool_schema_tokens"] > 0
    assert report["estimated_prompt_tokens"] == (
        report["estimated_message_tokens"] + report["estimated_tool_schema_tokens"]
    )
    assert report["available_input_tokens"] == 3584
    assert report["reserved_output_tokens"] == 512
    assert report["remaining_input_tokens"] == 3584 - report["estimated_prompt_tokens"]


def test_context_budget_thresholds_warning_critical_and_exceeds():
    def report_for(content, limit=1024):
        provider = SimpleNamespace(config=SimpleNamespace(context_limit=limit, max_tokens=128))
        messages = [AgentMessage("m", "s", "user", content, "now")]
        return estimate_context_budget(messages, {"tools": []}, provider)

    assert report_for("x" * 2600)["status"] == "warning"
    assert report_for("x" * 2800)["status"] == "critical"
    assert report_for("x" * 4000)["status"] == "exceeds"


def test_context_budget_unknown_limit_does_not_invent_a_window_or_log_model_path():
    private_path = r"C:\Users\Private\Models\fixture.gguf"
    provider = SimpleNamespace(config=SimpleNamespace(model_path=private_path))
    report = estimate_context_budget(
        [AgentMessage("m", "s", "user", "Hello", "now")],
        {"tools": []},
        provider,
    )

    assert report["status"] == "unknown"
    assert report["context_limit_tokens"] is None
    assert report["available_input_tokens"] is None
    assert report["utilization_percent"] is None
    assert report["estimated_prompt_tokens"] > 0
    assert report["model"] == "Local GGUF"
    assert private_path not in str(report)


def test_context_budget_reads_legacy_local_model_settings():
    provider = SimpleNamespace(
        config=SimpleNamespace(model_path="model.gguf"),
        local_provider=SimpleNamespace(config=SimpleNamespace(context=8192, max_tokens=768)),
    )
    report = estimate_context_budget(
        [AgentMessage("m", "s", "user", "Hello", "now")],
        {"tools": []},
        provider,
    )

    assert report["context_limit_tokens"] == 8192
    assert report["reserved_output_tokens"] == 768
    assert report["available_input_tokens"] == 7424


def test_agent_runtime_emits_context_budget_before_provider_request(tmp_path):
    class CapturingProvider:
        config = SimpleNamespace(context_limit=2048, max_tokens=256, default_model="fixture")

        def decide(self, messages, catalog, session=None):
            return {"type": "message", "content": "Budget was estimated."}

    provider = CapturingProvider()
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(tmp_path)
    session = store.session(session_id)
    runtime._protocol_catalog = lambda _session: {
        "version": 1,
        "tools": [
            {"id": "workspace.list_files", "description": "List files", "arguments": {}},
        ],
        "authorized_applications": [],
        "interaction_inventory": {},
    }
    messages = [
        AgentMessage("m1", session_id, "user", "Inspect the workspace", "now")
    ]

    decision = runtime._decide(messages, session, turn_id="budget-turn")

    assert decision["type"] == "message"
    events = store.events(session_id)
    route_index = next(i for i, event in enumerate(events) if event.event_type == "capability.route.selected")
    budget_index = next(i for i, event in enumerate(events) if event.event_type == "context.budget.estimated")
    assert route_index < budget_index
    payload = events[budget_index].payload
    assert payload["turn_id"] == "budget-turn"
    assert payload["status"] == "ok"
    assert payload["estimated_prompt_tokens"] > 0
    assert payload["available_input_tokens"] == 1792
    assert "content" not in payload
    assert "messages" not in payload
