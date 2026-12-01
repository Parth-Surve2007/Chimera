import base64
import json

import pytest

from chimera.model_hub import ModelProfile, ModelProfileStore
from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.providers.adapters.ollama_adapter import OllamaAdapter
from chimera.providers.base import ProviderConfig
from chimera.providers.normalization import normalize_messages
from chimera.providers.registry import get_provider_registry
from chimera.providers.schemas import ApiDialect, GenerationRequest, NormalizedMessage, ToolResult
from chimera.providers.usage import UniversalUsageAccountant
from chimera.providers.tool_schemas import argument_schema, openai_tool

def test_optional_object_property_keeps_its_nested_json_schema_required_list():
    schema = argument_schema({
        "payload": {
            "type": "object",
            "optional": True,
            "properties": {
                "name": "string",
                "note": {"type": "string", "optional": True},
            },
            "required": ["name"],
            "additionalProperties": False,
        }
    })

    assert schema["required"] == []
    payload = schema["properties"]["payload"]
    assert payload["required"] == ["name"]
    assert "optional" not in payload
    assert "optional" not in payload["properties"]["note"]



class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class FallbackProvider:
    class Config:
        model_path = None

    config = Config()


def _ollama_profile(**overrides):
    values = {
        "profile_id": "gemma-local",
        "provider_id": "ollama",
        "model_id": "gemma4:31b",
        "hosted": False,
        "display_name": "Gemma 4 31B Thinking",
        "base_url": "http://127.0.0.1:11434",
        "context_limit": 4096,
        "tool_calling": True,
        "structured_output": True,
        "dialect": "ollama",
        "agent_capable": True,
    }
    values.update(overrides)
    return ModelProfile(**values)


def test_ollama_adapter_uses_loopback_and_normalizes_tool_call(monkeypatch, tmp_path):
    captured = {}
    response_payload = {
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "function": {
                    "name": "application.blender.create_scene",
                    "arguments": {
                        "output_blend_path": "C:/Work/scene.blend",
                        "output_render_path": "C:/Work/scene.png",
                        "recipe_json": "{\"title\":\"Scene\",\"objects\":[]}",
                    },
                }
            }],
        },
        "prompt_eval_count": 123,
        "eval_count": 24,
        "total_duration": 1000000,
    }

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse(response_payload)

    monkeypatch.setattr(
        "chimera.providers.adapters.ollama_adapter.OllamaModelManager.ensure_server",
        lambda self: None,
    )
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    config = ProviderConfig(
        provider_id="ollama",
        display_name="Ollama local",
        dialect=ApiDialect.OLLAMA,
        hosted=False,
        base_url="http://127.0.0.1:11434",
        context_limit=4096,
    )
    config.default_model = "gemma4:31b"
    provider = OllamaAdapter(config, accountant=UniversalUsageAccountant(tmp_path / "usage.json"))
    request = GenerationRequest(
        model="gemma4:31b",
        messages=(NormalizedMessage(role="user", content="Make a simple scene in Blender."),),
        tools=(
            {
                "id": "application.blender.create_scene",
                "description": "Create and render a Blender scene.",
                "arguments": {
                    "output_blend_path": "string",
                    "output_render_path": "string",
                    "recipe_json": "string",
                },
            },
        ),
        session_id="session-1",
    )

    result = provider.generate(request)

    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    assert captured["payload"]["model"] == "gemma4:31b"
    assert captured["payload"]["options"]["num_ctx"] == 4096
    assert captured["payload"]["think"] is True
    assert captured["payload"]["tools"][0]["function"]["name"] == "application.blender.create_scene"
    assert result.tool_calls[0].name == "application.blender.create_scene"
    assert result.tool_calls[0].arguments["output_blend_path"] == "C:/Work/scene.blend"
    assert result.usage.provenance.value == "LIVE_LOCAL"


def test_gemma_screenshot_tool_result_is_sent_as_a_local_image_turn(tmp_path):
    # A valid 1x1 PNG fixture, kept local and never uploaded elsewhere.
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/0VQAAAAASUVORK5CYII="
    )
    screenshot = tmp_path / "fresh-screen.png"
    screenshot.write_bytes(png)
    messages = (
        NormalizedMessage(
            role="tool",
            content="",
            tool_result=ToolResult(
                tool_call_id="screen-1",
                name="computer.screenshot",
                result={"status": "completed", "path": str(screenshot), "width": 1, "height": 1},
            ),
        ),
    )

    formatted = OllamaAdapter._format_messages(messages)

    assert formatted[0]["role"] == "tool"
    assert formatted[1]["role"] == "user"
    assert formatted[1]["images"] == [base64.b64encode(png).decode("ascii")]
    assert "Fresh screenshot" in formatted[1]["content"]


def test_gemma_cua_capture_result_is_sent_as_a_local_image_turn(tmp_path):
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/0VQAAAAASUVORK5CYII="
    )
    screenshot = tmp_path / "cua-screen.jpg"
    # Image loader validates image signatures rather than trusting file extensions.
    screenshot.write_bytes(png)
    tool_result = ToolResult(
        tool_call_id="cua-screen-1",
        name="computer.cua_capture_window",
        result={
            "status": "completed",
            "screenshot_available": True,
            "vision_image_path": str(screenshot),
            "snapshot_ref": "fresh-ref",
        },
    )
    formatted = OllamaAdapter._format_messages((
        NormalizedMessage(role="tool", content="", tool_result=tool_result),
    ))
    assert formatted[0]["role"] == "tool"
    assert formatted[1]["role"] == "user"
    assert formatted[1]["images"] == [base64.b64encode(png).decode("ascii")]
    assert "computer.cua_capture_window" in formatted[1]["content"]


def test_gemma_does_not_replay_a_screenshot_after_a_new_user_request(tmp_path):
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/0VQAAAAASUVORK5CYII="
    )
    screenshot = tmp_path / "old-screen.png"
    screenshot.write_bytes(png)
    messages = (
        NormalizedMessage(
            role="tool",
            content="",
            tool_result=ToolResult(
                tool_call_id="screen-old",
                name="computer.screenshot",
                result={"status": "completed", "path": str(screenshot)},
            ),
        ),
        NormalizedMessage(role="assistant", content="Previous turn completed."),
        NormalizedMessage(role="user", content="What should I do next?"),
    )

    formatted = OllamaAdapter._format_messages(messages)

    assert not any("images" in item for item in formatted)


def test_gemma_does_not_replay_a_screenshot_after_a_later_computer_action():
    messages = (
        NormalizedMessage(
            role="tool",
            content="",
            tool_result=ToolResult(
                tool_call_id="screen-old",
                name="computer.cua_capture_window",
                result={"status": "completed", "screenshot_available": True, "vision_image_path": "C:/unused.jpg"},
            ),
        ),
        NormalizedMessage(
            role="tool",
            content="",
            tool_result=ToolResult(
                tool_call_id="click-next",
                name="computer.cua_click",
                result={"status": "completed", "effect": "input_delivered"},
            ),
        ),
    )

    formatted = OllamaAdapter._format_messages(messages)

    assert not any("images" in item for item in formatted)


def test_ollama_adapter_rejects_non_loopback_urls():
    config = ProviderConfig(
        provider_id="ollama",
        display_name="Ollama local",
        dialect=ApiDialect.OLLAMA,
        hosted=False,
        base_url="https://example.com",
    )
    with pytest.raises(ValueError, match="loopback"):
        OllamaAdapter(config)


def test_ollama_adapter_formats_tool_history_for_continuation():
    messages = (
        NormalizedMessage(
            role="assistant",
            content="",
            tool_calls=(),
        ),
        NormalizedMessage(
            role="tool",
            content="tool result",
            tool_result=ToolResult(
                tool_call_id="call-1",
                name="application.blender.inspect_installation",
                result={"installed": True},
            ),
        ),
    )
    formatted = OllamaAdapter._format_messages(messages)
    assert formatted[-1]["role"] == "tool"
    assert formatted[-1]["tool_name"] == "application.blender.inspect_installation"
    assert json.loads(formatted[-1]["content"]) == {"installed": True}


def test_durable_tool_event_reconstructs_assistant_call_before_tool_result():
    raw = {
        "role": "tool",
        "content": json.dumps({
            "invocation_id": "call-7",
            "tool": "application.blender.create_scene",
            "arguments": {"output_blend_path": "scene.blend"},
            "result": {"status": "completed"},
            "status": "completed",
        }),
    }
    normalized = normalize_messages([raw])
    assert [item.role for item in normalized] == ["assistant", "tool"]
    assert normalized[0].tool_calls[0].id == "call-7"
    assert normalized[0].tool_calls[0].name == "application.blender.create_scene"
    assert normalized[0].tool_calls[0].arguments == {"output_blend_path": "scene.blend"}
    assert normalized[1].tool_result.name == "application.blender.create_scene"


def test_agent_tool_schema_supports_application_and_nested_agent_tools():
    app_tool = openai_tool({
        "id": "application.blender.create_scene",
        "description": "Create a scene.",
        "arguments": {"recipe_json": "string", "output_path": "string"},
    })
    todo_tool = openai_tool({
        "id": "agent.todo_write",
        "description": "Update the task checklist.",
        "arguments": {
            "todos": [{
                "content": "string",
                "status": "pending|in_progress|completed|blocked",
            }]
        },
    })
    assert app_tool["function"]["name"] == "application.blender.create_scene"
    assert app_tool["function"]["parameters"]["properties"]["recipe_json"]["type"] == "string"
    assert app_tool["function"]["parameters"]["required"] == ["recipe_json", "output_path"]
    todo_schema = todo_tool["function"]["parameters"]["properties"]["todos"]
    assert todo_schema["type"] == "array"
    assert todo_schema["items"]["properties"]["status"]["enum"] == [
        "pending", "in_progress", "completed", "blocked"
    ]
    assert todo_schema["items"]["required"] == ["content", "status"]


def test_provider_registry_resolves_explicit_ollama_local_profile():
    profile = _ollama_profile()
    provider = get_provider_registry().resolve_from_profile(profile)
    assert isinstance(provider, OllamaAdapter)
    assert provider.model_id == "gemma4:31b"
    assert provider.provenance.value == "LIVE_LOCAL"


def test_agent_runtime_inherits_only_local_default_profile(tmp_path):
    profiles = ModelProfileStore(tmp_path / "model_profiles.json")
    profiles.save(_ollama_profile())
    profiles.set_default("gemma-local")
    store = AgentSessionStore(tmp_path / "agent.db")
    runtime = AgentRuntime(store, FallbackProvider(), profiles)
    session_id = runtime.create_session(tmp_path)

    provider = runtime._provider_for(session_id)

    assert isinstance(provider, OllamaAdapter)
    assert store.session_model(session_id) == {
        "profile_id": "gemma-local",
        "local_only": True,
    }


def test_hosted_default_is_not_implicitly_selected(tmp_path):
    profiles = ModelProfileStore(tmp_path / "model_profiles.json")
    profiles.save(ModelProfile(
        profile_id="remote",
        provider_id="openai",
        model_id="remote-model",
        hosted=True,
        base_url="https://api.example.com",
        tool_calling=True,
    ))
    profiles.set_default("remote")
    store = AgentSessionStore(tmp_path / "agent.db")
    fallback = FallbackProvider()
    runtime = AgentRuntime(store, fallback, profiles)
    session_id = runtime.create_session(tmp_path)

    assert runtime._provider_for(session_id) is fallback
    assert store.session_model(session_id)["profile_id"] is None


def test_ollama_protocol_verification_requires_a_real_tool_call(monkeypatch, tmp_path):
    calls = []

    def fake_urlopen(request, timeout=0):
        payload = json.loads(request.data.decode("utf-8"))
        calls.append(payload)
        return FakeResponse({
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "computer.list_applications",
                        "arguments": {},
                    }
                }],
            },
            "prompt_eval_count": 30,
            "eval_count": 10,
        })

    monkeypatch.setattr(
        "chimera.providers.adapters.ollama_adapter.OllamaModelManager.ensure_server",
        lambda self: None,
    )
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    config = ProviderConfig(
        provider_id="ollama",
        display_name="Ollama local",
        dialect=ApiDialect.OLLAMA,
        hosted=False,
        base_url="http://127.0.0.1:11434",
    )
    config.default_model = "gemma4:31b"
    provider = OllamaAdapter(config, accountant=UniversalUsageAccountant(tmp_path / "usage.json"))

    result = provider.verify_agent_protocol()

    assert result["status"] == "ready"
    assert result["tool"] == "computer.list_applications"
    assert result["executed_tool"] is False
    assert calls[0]["tools"][0]["function"]["name"] == "computer.list_applications"


def test_local_runtime_context_includes_active_workspace_mode_and_platform(tmp_path):
    workspace = tmp_path / "agent-project"
    workspace.mkdir()
    store = AgentSessionStore(tmp_path / "agent.db")
    runtime = AgentRuntime(store, FallbackProvider())
    session_id = runtime.create_session(workspace=workspace, mode="build")

    messages = runtime._messages_with_goal_context(session_id)
    context = next(
        item.content for item in messages
        if item.role == "system" and item.content.startswith("Local execution context (trusted metadata):")
    )
    metadata = json.loads(context.split("\n", 1)[1])

    assert metadata["mode"] == "build"
    assert metadata["platform"] in {"nt", "posix"}
    assert metadata["active_workspace"] == str(workspace.resolve())


def test_local_runtime_context_does_not_invent_a_workspace(tmp_path):
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "agent.db"), FallbackProvider())
    session_id = runtime.create_session(workspace=None, mode="plan")
    messages = runtime._messages_with_goal_context(session_id)
    context = next(
        item.content for item in messages
        if item.role == "system" and item.content.startswith("Local execution context (trusted metadata):")
    )
    metadata = json.loads(context.split("\n", 1)[1])
    assert metadata["active_workspace"] is None
    assert metadata["mode"] == "plan"


def test_legacy_llama_default_is_not_inherited_or_selectable(tmp_path):
    profiles = ModelProfileStore(tmp_path / "model_profiles.json")
    profiles.save(ModelProfile(
        profile_id="old-llama",
        provider_id="llama_cpp",
        model_id="old-small-model",
        hosted=False,
        model_path="C:/models/old-small-model.gguf",
        tool_calling=True,
    ))
    profiles.set_default("old-llama")
    store = AgentSessionStore(tmp_path / "agent.db")
    fallback = FallbackProvider()
    runtime = AgentRuntime(store, fallback, profiles)
    session_id = runtime.create_session(tmp_path)

    assert store.session_model(session_id)["profile_id"] is None
    assert runtime._provider_for(session_id) is fallback

    with pytest.raises(ValueError, match="not enabled for AgentRuntime"):
        runtime.set_session_model(session_id, "old-llama", local_only=True)
