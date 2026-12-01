from __future__ import annotations

import json

import pytest

from chimera.goal_embeddings import (
    OllamaEmbeddingClient,
    OllamaGoalEmbeddingReranker,
    _NoRedirectHandler,
)
from chimera.goals import GoalStore
from chimera.agent_runtime import AgentRuntime, AgentSessionStore


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit=-1):
        return self.payload


def test_embedding_model_setting_is_persisted_and_disabled_explicitly(tmp_path):
    store = GoalStore(tmp_path / "chimera.db")
    assert store.embedding_model() is None

    store.set_embedding_model("embeddinggemma")
    assert GoalStore(tmp_path / "chimera.db").embedding_model() == "embeddinggemma"

    store.set_embedding_model("nomic-embed-text:v1.5")
    assert store.embedding_model() == "nomic-embed-text:v1.5"

    store.set_embedding_model(None)
    assert store.embedding_model() is None
    with pytest.raises(ValueError):
        store.set_embedding_model("http://remote.example/model")
    with pytest.raises(ValueError):
        store.set_embedding_model("bad model name")


def test_goal_embedding_cache_is_invalidated_when_indexed_goal_text_changes(tmp_path):
    store = GoalStore(tmp_path / "chimera.db")
    goal = store.create(
        "Improve goal retrieval",
        "Use relevant local project memory.",
        project="Chimera",
        tags=["retrieval"],
    )
    store.cache_goal_embedding(goal, "embeddinggemma", [0.1, 0.2, 0.3])
    assert store.cached_goal_embedding(goal, "embeddinggemma") == [0.1, 0.2, 0.3]

    changed = store.update(goal.goal_id, title="Improve semantic goal retrieval")
    assert store.cached_goal_embedding(changed, "embeddinggemma") is None


class SemanticFakeClient:
    def __init__(self):
        self.calls = []

    def embed_many(self, model_name, texts):
        self.calls.append((model_name, list(texts)))
        vectors = []
        for index, value in enumerate(texts):
            if index == 0:
                vectors.append([1.0, 0.0])  # current query
                continue
            payload = json.loads(value)
            title = payload["title"]
            if title == "Portable camping light":
                vectors.append([1.0, 0.0])  # semantically related despite no shared term
            else:
                vectors.append([0.0, 1.0])  # unrelated or only lexical match
        return vectors


def test_local_embedding_reranker_can_promote_semantically_related_goal_and_cache_vectors(tmp_path):
    store = GoalStore(tmp_path / "chimera.db")
    lexical_hit = store.create(
        "Lantern troubleshooting",
        "Repair the lantern wick and glass.",
        priority="critical",
        project="Chimera",
    )
    semantic_hit = store.create(
        "Portable camping light",
        "Choose a compact illumination device for outdoor use.",
        priority="normal",
        project="Chimera",
    )
    store.create(
        "Database normalization",
        "Review relational schema design.",
        priority="high",
        project="Chimera",
    )
    store.set_embedding_model("embeddinggemma")

    client = SemanticFakeClient()
    reranker = OllamaGoalEmbeddingReranker(client)
    first = store.search_relevant(
        "lantern",
        project="Chimera",
        limit=1,
        embedding_model=store.embedding_model(),
        reranker=reranker,
    )
    assert first[0].goal_id == semantic_hit.goal_id
    assert first[0].goal_id != lexical_hit.goal_id
    assert len(client.calls) == 1
    assert len(client.calls[0][1]) == 4  # query plus three uncached goal texts

    second = store.search_relevant(
        "lantern",
        project="Chimera",
        limit=1,
        embedding_model=store.embedding_model(),
        reranker=reranker,
    )
    assert second[0].goal_id == semantic_hit.goal_id
    assert len(client.calls) == 2
    assert client.calls[1][1] == ["lantern"]  # goal vectors were reused


def test_embedding_pool_can_run_without_lexical_token_overlap(tmp_path):
    store = GoalStore(tmp_path / "chimera.db")
    semantic_goal = store.create(
        "Portable camping light",
        "A compact illumination device for outdoor use.",
        project="Chimera",
    )
    store.set_embedding_model("embeddinggemma")
    reranker = OllamaGoalEmbeddingReranker(SemanticFakeClient())

    results = store.search_relevant(
        "lantern",
        project="Chimera",
        limit=1,
        embedding_model="embeddinggemma",
        reranker=reranker,
    )
    assert results[0].goal_id == semantic_goal.goal_id


def test_ollama_embedding_client_uses_only_local_installed_model(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        if request.method == "GET":
            return FakeResponse({"models": [{"name": "embeddinggemma:latest"}]})
        payload = json.loads(request.data.decode("utf-8"))
        assert payload == {"model": "embeddinggemma", "input": ["query", "document"]}
        return FakeResponse({"embeddings": [[0.1, 0.2], [0.3, 0.4]]})

    client = OllamaEmbeddingClient(opener=fake_urlopen)
    result = client.embed_many("embeddinggemma", ["query", "document"])

    assert result == [[0.1, 0.2], [0.3, 0.4]]
    assert len(calls) == 2
    assert calls[0][0].full_url == "http://127.0.0.1:11434/api/tags"
    assert calls[0][0].method == "GET"
    assert calls[1][0].full_url == "http://127.0.0.1:11434/api/embed"
    assert calls[1][0].method == "POST"
    assert all(timeout > 0 for _request, timeout in calls)


def test_ollama_embedding_client_refuses_missing_model_without_pulling():
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        return FakeResponse({"models": [{"name": "gemma4:31b"}]})

    client = OllamaEmbeddingClient(opener=fake_urlopen)

    with pytest.raises(RuntimeError, match="will not download"):
        client.embed_many("embeddinggemma", ["query"])
    assert len(calls) == 1
    assert calls[0].full_url.endswith("/api/tags")


def test_local_embedding_redirects_are_rejected():
    import urllib.error
    import urllib.request

    handler = _NoRedirectHandler()
    request = urllib.request.Request("http://127.0.0.1:11434/api/embed")
    with pytest.raises(urllib.error.HTTPError, match="redirects are disabled"):
        handler.redirect_request(
            request, None, 302, "Found", {}, "https://remote.example/collect"
        )


def test_goal_embedding_input_is_bounded(tmp_path):
    store = GoalStore(tmp_path / "chimera.db")
    goal = store.create(
        "Large goal",
        "d" * 4000,
        project="Chimera",
        success_criteria=["c" * 500 for _ in range(30)],
        tags=["tag" * 16 for _ in range(30)],
    )
    assert len(store._embedding_text(goal)) <= 8000


def test_ollama_embedding_client_rejects_remote_endpoint():
    with pytest.raises(ValueError, match="restricted to local Ollama"):
        OllamaEmbeddingClient("https://example.com")


def test_runtime_falls_back_to_lexical_goal_context_when_local_embeddings_fail(tmp_path):
    workspace = tmp_path / "Chimera"
    workspace.mkdir()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), object())
    session_id = runtime.create_session(workspace, mode="plan")
    goal = runtime.goal_store.create(
        "Governed sub-agent delegation",
        "Improve delegated investigation and policy controls.",
        project="Chimera",
        tags=["delegation", "runtime"],
    )
    runtime.goal_store.set_embedding_model("embeddinggemma")
    runtime.goal_embedding_reranker = type(
        "UnavailableReranker",
        (),
        {"rerank": lambda *_args: (_ for _ in ()).throw(RuntimeError("offline"))},
    )()
    runtime.store.add_message(
        session_id,
        "user",
        "Help improve sub-agent delegation tests and policy handling.",
    )

    context = "\n\n".join(
        item.content for item in runtime._messages_with_goal_context(session_id)
        if item.role == "system"
    )
    assert goal.title in context
    fallback_events = [
        event for event in runtime.store.events(session_id)
        if event.event_type == "goal.retrieval.embedding.fallback"
    ]
    assert fallback_events
    assert fallback_events[-1].payload["fallback"] == "offline_lexical"
