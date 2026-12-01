from __future__ import annotations

from types import SimpleNamespace

import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.goals import GoalStore


def _system_context(messages: list) -> str:
    return "\n\n".join(item.content for item in messages if item.role == "system")


def test_goal_retrieval_is_project_scoped_and_ranks_relevant_fields(tmp_path):
    goals = GoalStore(tmp_path / "chimera.db")
    strong = goals.create(
        "Governed sub-agent delegation",
        "Harden isolated investigation and policy enforcement.",
        priority="high",
        project="Chimera",
        success_criteria=["Blocked write attempts stay visible to parent agents."],
        tags=["runtime", "delegation", "safety"],
    )
    goals.create(
        "Refresh desktop visual theme",
        "Improve contrast and page spacing.",
        priority="critical",
        project="Chimera",
        tags=["ui", "design"],
    )
    goals.create(
        "Governed sub-agent delegation",
        "Similar words, but belongs to another project.",
        priority="critical",
        project="Orario",
        tags=["runtime", "delegation"],
    )

    paused = goals.create(
        "Review delegated agent test coverage",
        "Add tests for blocked child actions.",
        project="Chimera",
        tags=["delegation", "tests"],
    )
    goals.transition(paused.goal_id, "paused")

    completed = goals.create(
        "Old delegated agent experiment",
        "Historical work should not be retrieved as active context.",
        project="Chimera",
        tags=["delegation"],
    )
    goals.transition(completed.goal_id, "completed", evidence=["release report"])

    results = goals.search_relevant(
        "sub-agent delegation policy and tests",
        project="cHiMeRa",
        limit=3,
    )

    assert results[0].goal_id == strong.goal_id
    assert paused.goal_id in {item.goal_id for item in results}
    assert all(item.project == "Chimera" for item in results)
    assert completed.goal_id not in {item.goal_id for item in results}
    assert goals.search_relevant("sub-agent delegation", project="Orario")[0].project == "Orario"
    assert goals.search_relevant("sub-agent delegation", project="unrelated") == []
    assert goals.search_relevant("the and with", project="Chimera") == []


def test_goal_retrieval_validates_limit_and_project(tmp_path):
    goals = GoalStore(tmp_path / "chimera.db")
    with pytest.raises(ValueError):
        goals.search_relevant("build a thing", project="Chimera", limit=0)
    with pytest.raises(ValueError):
        goals.search_relevant("build a thing", project="Chimera", limit=True)
    with pytest.raises(ValueError):
        goals.search_relevant("build a thing", project=42)


def test_hosted_goal_sharing_is_opt_in_and_per_conversation(tmp_path):
    goals = GoalStore(tmp_path / "chimera.db")
    assert goals.hosted_context_sharing_enabled("conversation-one") is False
    assert goals.hosted_context_sharing_enabled("conversation-two") is False

    goals.set_hosted_context_sharing("conversation-one", True)
    assert goals.hosted_context_sharing_enabled("conversation-one") is True
    assert goals.hosted_context_sharing_enabled("conversation-two") is False

    reopened = GoalStore(tmp_path / "chimera.db")
    assert reopened.hosted_context_sharing_enabled("conversation-one") is True
    assert reopened.hosted_context_sharing_enabled("conversation-two") is False
    with pytest.raises(ValueError):
        reopened.set_hosted_context_sharing("conversation-two", 1)


def test_local_model_gets_only_relevant_goals_from_its_workspace(tmp_path):
    workspace = tmp_path / "Chimera"
    workspace.mkdir()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), object())
    session_id = runtime.create_session(workspace, mode="plan")

    relevant = runtime.goal_store.create(
        "Governed sub-agent delegation",
        "Improve delegated investigation and policy controls.",
        project="Chimera",
        tags=["delegation", "runtime"],
    )
    runtime.goal_store.create(
        "Prepare a different project",
        "Work on unrelated application tasks.",
        project="Orario",
        tags=["delegation", "runtime"],
    )
    runtime.goal_store.create(
        "Redesign the Chimera icon",
        "Adjust its shape and visual balance.",
        project="Chimera",
        tags=["design"],
    )
    runtime.store.add_message(
        session_id,
        "user",
        "Help improve sub-agent delegation tests and policy handling.",
    )

    context = _system_context(runtime._messages_with_goal_context(session_id))
    assert "Relevant private local read-only context" in context
    assert relevant.title in context
    assert "Prepare a different project" not in context
    assert "Redesign the Chimera icon" not in context


def test_hosted_model_receives_no_goal_context_until_conversation_opt_in(tmp_path):
    workspace = tmp_path / "Chimera"
    workspace.mkdir()
    provider = SimpleNamespace(profile=SimpleNamespace(hosted=True))
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(workspace, mode="build")
    goal = runtime.goal_store.create(
        "Governed sub-agent delegation",
        "Keep delegated investigations scoped and auditable.",
        project="Chimera",
        tags=["delegation", "governance"],
    )
    runtime.store.add_message(
        session_id,
        "user",
        "Review the delegated-agent governance tests.",
    )

    private_messages = runtime._messages_with_goal_context(session_id)
    assert goal.title not in _system_context(private_messages)
    assert all(item.role != "system" for item in private_messages)

    runtime.set_goal_context_sharing(session_id, True)
    shared_messages = runtime._messages_with_goal_context(session_id)
    shared_context = _system_context(shared_messages)

    assert "Operator-approved goal context shared with the selected hosted model" in shared_context
    assert goal.title in shared_context
    assert str(workspace) not in shared_context
    assert "Active durable task state" not in shared_context
    assert "workspace path" not in shared_context.casefold()

    events = runtime.store.events(session_id)
    sharing_events = [event for event in events if event.event_type == "goal.context.sharing.changed"]
    assert sharing_events
    assert sharing_events[-1].payload == {"enabled": True}


def test_disabling_hosted_sharing_removes_goal_summaries_immediately(tmp_path):
    workspace = tmp_path / "Chimera"
    workspace.mkdir()
    provider = SimpleNamespace(profile=SimpleNamespace(hosted=True))
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(workspace, mode="plan")
    goal = runtime.goal_store.create(
        "Improve local model routing",
        "Keep the model selection explicit.",
        project="Chimera",
        tags=["model", "routing"],
    )
    runtime.store.add_message(session_id, "user", "Improve model routing.")
    runtime.set_goal_context_sharing(session_id, True)
    assert goal.title in _system_context(runtime._messages_with_goal_context(session_id))

    runtime.set_goal_context_sharing(session_id, False)
    assert goal.title not in _system_context(runtime._messages_with_goal_context(session_id))


def test_subagents_never_receive_parent_goal_context_even_when_parent_opted_in(tmp_path):
    workspace = tmp_path / "Chimera"
    workspace.mkdir()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), object())
    parent_id = runtime.create_session(workspace, mode="build")
    runtime.goal_store.create(
        "Governed sub-agent delegation",
        "Keep child work bounded.",
        project="Chimera",
        tags=["delegation"],
    )
    runtime.set_goal_context_sharing(parent_id, True)

    # A registered sub-agent remains isolated before any delegated work runs.
    child_id = runtime.store.create_session(workspace, None, mode="plan", title="Sub-agent")
    parent_task_id = runtime.task_store.create(parent_id, "Inspect local code", mode="build")
    runtime.task_store.transition(parent_task_id, "running")
    runtime.store.register_subagent(parent_id, child_id, parent_task_id, "delegation-test", 1)

    messages = runtime._messages_with_goal_context(child_id)
    assert _system_context(messages) == ""
