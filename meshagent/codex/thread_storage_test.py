from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshagent.agents.messages import AGENT_MESSAGE_THREAD_START, StartThread

from .thread_storage import CodexThreadStorage, CodexThreadStorageRepository


class _FakeCodexThreadClient:
    def __init__(self) -> None:
        self.start_params: list[dict | None] = []
        self.archived_thread_ids: list[str] = []
        self.renamed_threads: list[tuple[str, str]] = []

    async def thread_start(self, params: dict | None = None):
        self.start_params.append(params)
        return SimpleNamespace(thread=SimpleNamespace(id="codex-thread-1"))

    async def thread_list(self, params: dict | None = None):
        return SimpleNamespace(
            next_cursor=None,
            data=[
                SimpleNamespace(
                    id="thread-1",
                    name="Named Thread",
                    preview="Preview",
                    created_at="2026-01-01T00:00:00Z",
                    updated_at="2026-01-02T00:00:00Z",
                ),
                SimpleNamespace(
                    id="thread-2",
                    name="",
                    preview="Preview Thread",
                    created_at="2026-01-03T00:00:00Z",
                    updated_at="2026-01-04T00:00:00Z",
                ),
            ],
        )

    async def thread_archive(self, thread_id: str):
        self.archived_thread_ids.append(thread_id)

    async def thread_set_name(self, thread_id: str, name: str):
        self.renamed_threads.append((thread_id, name))


@pytest.mark.asyncio
async def test_codex_thread_repository_creates_thread_with_model_and_metadata() -> None:
    client = _FakeCodexThreadClient()
    repository = CodexThreadStorageRepository(
        client=client,
        default_model=lambda: "gpt-default",
    )

    thread_id = await repository.create_thread_id(
        start_thread=StartThread(
            type=AGENT_MESSAGE_THREAD_START,
            name="Test Thread",
            instructions="Be concise.",
        )
    )

    assert thread_id == "codex-thread-1"
    assert client.start_params == [
        {
            "model": "gpt-default",
            "developerInstructions": "Be concise.",
            "config": {"name": "Test Thread"},
        }
    ]


@pytest.mark.asyncio
async def test_codex_thread_repository_lists_renames_and_deletes_threads() -> None:
    client = _FakeCodexThreadClient()
    repository = CodexThreadStorageRepository(
        client=client,
        default_model=lambda: "gpt-default",
    )

    page = await repository.list_threads(limit=20, offset=0)
    renamed = await repository.rename_thread(path="thread-1", name="Renamed")
    await repository.delete_thread(path="thread-2")

    assert [entry.name for entry in page.threads] == ["Named Thread", "Preview Thread"]
    assert renamed is not None
    assert renamed.path == "thread-1"
    assert renamed.name == "Renamed"
    assert client.renamed_threads == [("thread-1", "Renamed")]
    assert client.archived_thread_ids == ["thread-2"]


def test_codex_thread_storage_is_non_ephemeral_noop_storage() -> None:
    storage = CodexThreadStorage(path="thread-1")

    storage.push_message(message=object(), sender=None)

    assert storage.path == "thread-1"
    assert storage.is_ephemeral is False
    assert storage.agent_messages() == []
    assert storage.unflushed_agent_messages() == []


def test_codex_thread_repository_does_not_create_thread_storage() -> None:
    repository = CodexThreadStorageRepository(
        client=_FakeCodexThreadClient(),
        default_model=lambda: "gpt-default",
    )

    assert not hasattr(repository, "create_thread_storage")


@pytest.mark.asyncio
async def test_codex_pagination_and_persistent_owner_filtering(tmp_path):
    from meshagent.agents.messages import AGENT_MESSAGE_THREAD_LIST, ListThreads
    from meshagent.agents.process import AgentSupervisor
    from meshagent.api import Participant

    class Client(_FakeCodexThreadClient):
        def __init__(self):
            super().__init__()
            self.cursors = []

        async def thread_list(self, params=None):
            self.cursors.append(params["cursor"])
            index = int(params["cursor"] or "0")
            return SimpleNamespace(
                data=[
                    SimpleNamespace(
                        id=f"thread-{index}",
                        name=f"private-{index}",
                        preview="",
                        created_at=1,
                        updated_at=2,
                    )
                ],
                next_cursor=str(index + 1) if index < 3 else None,
            )

    client = Client()
    path = tmp_path / "owners.sqlite3"
    first = CodexThreadStorageRepository(
        client=client, default_model=lambda: "model", ownership_path=path
    )
    await first.claim_thread_owner(path="thread-1", owner_id="owner")
    await first.claim_thread_owner(path="thread-3", owner_id="owner")
    restarted = CodexThreadStorageRepository(
        client=client, default_model=lambda: "model", ownership_path=path
    )
    page = await restarted.list_threads(limit=1, offset=2)
    assert (page.total, page.offset) == (4, 2)
    assert [entry.path for entry in page.threads] == ["thread-2"]
    assert client.cursors == [None, "1", "2", "3"]
    supervisor = AgentSupervisor(
        thread_isolation="participant", thread_storage_repository=restarted
    )
    page = await supervisor.list_threads(
        list_threads=ListThreads(type=AGENT_MESSAGE_THREAD_LIST, limit=1, offset=1),
        sender=Participant(id="owner", attributes={}),
    )
    assert page.total == 2
    assert [entry.path for entry in page.threads] == ["thread-3"]
    page = await supervisor.list_threads(
        list_threads=ListThreads(type=AGENT_MESSAGE_THREAD_LIST),
        sender=Participant(id="attacker", attributes={"name": "owner"}),
    )
    assert not page.threads and page.total == 0
    with pytest.raises(Exception):
        await restarted.claim_thread_owner(path="thread-3", owner_id="attacker")
    await restarted.delete_thread(path="thread-1")
    assert await restarted.get_thread_owner(path="thread-1") == "owner"


@pytest.mark.asyncio
async def test_codex_legacy_open_requires_persistent_owner(tmp_path):
    from meshagent.agents.messages import AGENT_MESSAGE_THREAD_OPEN, OpenThread
    from meshagent.agents.process import Message
    from meshagent.agents.process_test import (
        _ThreadCreatingSupervisor,
        _ThreadParticipant,
    )

    path = tmp_path / "owners.sqlite3"
    for participant_id, allowed in [
        ("first", False),
        ("first", True),
        ("other", False),
        ("first", True),
    ]:
        repository = CodexThreadStorageRepository(
            client=_FakeCodexThreadClient(),
            default_model=lambda: "model",
            ownership_path=path,
        )
        if allowed and await repository.get_thread_owner(path="thread-1") is None:
            await repository.claim_thread_owner(path="thread-1", owner_id="first")
        owner = await repository.get_thread_owner(path="thread-1")
        supervisor = _ThreadCreatingSupervisor(thread_isolation="participant")
        supervisor._thread_storage_repository = repository
        await supervisor.start()
        try:
            await supervisor.route(
                Message(
                    sender=_ThreadParticipant(
                        name="Same name", participant_id=participant_id
                    ),
                    data=OpenThread(
                        type=AGENT_MESSAGE_THREAD_OPEN, thread_id="thread-1"
                    ),
                )
            )
            assert bool(supervisor.created_processes) == allowed
            assert await repository.get_thread_owner(path="thread-1") == owner
            assert await repository.get_thread_owner(path="thread-2") is None
        finally:
            await supervisor.stop()
