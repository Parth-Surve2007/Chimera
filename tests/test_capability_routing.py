from __future__ import annotations

from chimera.agent_runtime import AgentMessage, AgentRuntime, AgentSessionStore
from chimera.capability_routing import route_tool_catalog


def _catalog():
    tools = [
        {"id": "agent.skill_list", "description": "List approved skills", "arguments": {}, "permission": "agent.progress"},
        {"id": "agent.skill_read", "description": "Read one approved skill", "arguments": {"skill_id": "string"}, "permission": "agent.progress"},
        {"id": "workspace.list_files", "description": "List files in workspace", "arguments": {}, "permission": "workspace.read"},
        {"id": "workspace.inspect_file", "description": "Inspect one file", "arguments": {}, "permission": "workspace.read"},
        {"id": "workspace.search_text", "description": "Search source text", "arguments": {}, "permission": "workspace.read"},
        {"id": "workspace.read_text", "description": "Read text", "arguments": {}, "permission": "workspace.read"},
        {"id": "workspace.create_file", "description": "Create a source file", "arguments": {}, "permission": "execution.write"},
        {"id": "workspace.edit_file", "description": "Edit a source file", "arguments": {}, "permission": "execution.write"},
        {"id": "workspace.create_document", "description": "Create a Word document", "arguments": {}, "permission": "execution.write"},
        {"id": "workspace.create_pdf", "description": "Create a PDF", "arguments": {}, "permission": "execution.write"},
        {"id": "computer.run_command", "description": "Run a command", "arguments": {}, "permission": "computer.execute"},
        {"id": "computer.start_command", "description": "Start a command session", "arguments": {}, "permission": "computer.execute"},
        {"id": "computer.command_status", "description": "Read command status", "arguments": {}, "permission": "computer.observe"},
        {"id": "computer.launch", "description": "Launch an installed app", "arguments": {}, "permission": "computer.launch"},
        {"id": "computer.list_installed_applications", "description": "List installed apps", "arguments": {}, "permission": "computer.observe"},
        {"id": "computer.inspect_window", "description": "Inspect an authorized window", "arguments": {}, "permission": "computer.observe"},
        {"id": "computer.inspect_elements", "description": "Inspect UI controls", "arguments": {}, "permission": "computer.observe"},
        {"id": "computer.cua_click", "description": "Click a fresh UI target", "arguments": {}, "permission": "computer.input"},
        {"id": "application.blender.render_scene", "app_id": "blender", "action_id": "render_scene", "description": "Render a 3D scene", "arguments": {}, "permission": "blender.render"},
        {"id": "application.ghidra.extract_strings", "app_id": "ghidra", "action_id": "extract_strings", "description": "Extract strings from a binary", "arguments": {}, "permission": "ghidra.read"},
        {"id": "extension.custom_action", "description": "A future plugin action", "arguments": {}, "permission": "custom"},
    ]
    return {
        "version": 1,
        "tools": tools,
        "authorized_applications": [],
        "interaction_inventory": {"backend": "uia"},
    }


def _ids(catalog):
    return {item["id"] for item in catalog["tools"]}


def test_workspace_inspection_uses_read_tools_and_keeps_core_agent_tools():
    original = _catalog()
    routed = route_tool_catalog(original, "Inspect this project and explain its files.")
    ids = _ids(routed)

    assert routed["routing"]["mode"] == "focused"
    assert {
        "workspace.list_files", "workspace.inspect_file",
        "workspace.search_text", "workspace.read_text",
        "agent.skill_list", "agent.skill_read", "extension.custom_action",
    }.issubset(ids)
    assert "workspace.edit_file" not in ids
    assert "computer.run_command" not in ids
    assert "computer.cua_click" not in ids
    assert "application.blender.render_scene" not in ids
    assert len(original["tools"]) == routed["routing"]["candidate_count"]


def test_source_edit_keeps_read_and_write_tools_but_not_desktop_or_connectors():
    routed = route_tool_catalog(_catalog(), "Edit the source file and fix the implementation.")
    ids = _ids(routed)

    assert {"workspace.read_text", "workspace.inspect_file", "workspace.edit_file"}.issubset(ids)
    assert "workspace.create_pdf" not in ids
    assert "computer.launch" not in ids
    assert "application.ghidra.extract_strings" not in ids


def test_terminal_task_exposes_command_lifecycle_and_workspace_context():
    routed = route_tool_catalog(_catalog(), "Run pytest from the terminal.")
    ids = _ids(routed)

    assert {"computer.run_command", "computer.start_command", "computer.command_status"}.issubset(ids)
    assert "workspace.list_files" in ids
    assert "computer.cua_click" not in ids
    assert "application.blender.render_scene" not in ids


def test_desktop_action_includes_discovery_and_fresh_observation_tools():
    routed = route_tool_catalog(_catalog(), "Click a button in the Notepad window.")
    ids = _ids(routed)

    assert {"computer.launch", "computer.list_installed_applications",
            "computer.inspect_window", "computer.inspect_elements",
            "computer.cua_click"}.issubset(ids)
    assert "computer.run_command" not in ids


def test_explicit_application_intent_selects_only_matching_connector():
    routed = route_tool_catalog(_catalog(), "Use Blender to render a 3D scene.")
    ids = _ids(routed)

    assert "application.blender.render_scene" in ids
    assert "application.ghidra.extract_strings" not in ids
    assert "computer.run_command" not in ids


def test_application_domain_hints_can_select_a_relevant_connector():
    routed = route_tool_catalog(_catalog(), "Reverse engineer this firmware binary.")
    ids = _ids(routed)

    assert "application.ghidra.extract_strings" in ids
    assert "application.blender.render_scene" not in ids


def test_explicit_tool_name_is_preserved_even_without_an_intent_rule():
    routed = route_tool_catalog(_catalog(), "Please use computer.run_command for this.")
    assert "computer.run_command" in _ids(routed)


def test_capability_discovery_and_low_confidence_keep_full_catalog():
    original = _catalog()
    for objective in ("Show me all available tools and integrations.", "Help me"):
        routed = route_tool_catalog(original, objective)
        assert routed["routing"]["mode"] == "full"
        assert _ids(routed) == _ids(original)


def test_catalog_metadata_is_preserved_and_input_is_not_mutated():
    original = _catalog()
    original_ids = [item["id"] for item in original["tools"]]
    routed = route_tool_catalog(original, "Inspect the repository.")

    assert routed["authorized_applications"] == original["authorized_applications"]
    assert routed["interaction_inventory"] == original["interaction_inventory"]
    assert [item["id"] for item in original["tools"]] == original_ids
    assert routed is not original


def test_agent_runtime_records_an_explainable_route_before_provider_call(tmp_path):
    class CapturingProvider:
        def __init__(self):
            self.catalog = None

        def decide(self, messages, catalog, session=None, cancel_event=None):
            self.catalog = catalog
            return {"type": "message", "content": "Inspection route captured."}

    provider = CapturingProvider()
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(tmp_path)
    session = store.session(session_id)
    eligible = _catalog()
    runtime._protocol_catalog = lambda _session: eligible

    decision = runtime._decide(
        [AgentMessage("m1", session_id, "user", "Inspect this project.", "2026-12-01T00:00:00+00:00")],
        session,
        turn_id="test-turn",
    )

    assert decision["type"] == "message"
    assert provider.catalog["routing"]["mode"] == "focused"
    assert "workspace.list_files" in _ids(provider.catalog)
    route_events = [
        event for event in store.events(session_id)
        if event.event_type == "capability.route.selected"
    ]
    assert len(route_events) == 1
    payload = route_events[0].payload
    assert payload["turn_id"] == "test-turn"
    assert payload["candidate_count"] == len(eligible["tools"])
    assert payload["exposed_count"] == len(provider.catalog["tools"])
    assert payload["selected_tool_ids"]
