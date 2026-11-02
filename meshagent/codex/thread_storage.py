from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from meshagent.agents.context import AgentSessionContext
from meshagent.agents.messages import StartThread
from meshagent.agents.thread_ownership import SqliteThreadOwnership
from meshagent.agents.thread_storage import (
    ThreadListEntry,
    ThreadListEvent,
    ThreadListPage,
)
from meshagent.api import Participant
from meshagent.tools import Toolkit

from .vendor.openai_codex.generated.v2_all import Thread, ThreadListResponse


class CodexThreadClient(Protocol):
    async def thread_start(self, params: dict | None = None) -> Any: ...

    async def thread_list(self, params: dict | None = None) -> ThreadListResponse: ...

    async def thread_archive(self, thread_id: str) -> Any: ...

    async def thread_set_name(self, thread_id: str, name: str) -> Any: ...


class CodexThreadStorage:
    """ThreadStorage facade for Codex-native thread persistence.

    Codex owns the durable transcript for this mode. The Meshagent storage
    facade exists so generic process code can attach thread tools and lifecycle
    hooks without mirroring messages into another store.
    """

    def __init__(self, *, path: str, is_ephemeral: bool = False) -> None:
        self._path = path
        self._is_ephemeral = is_ephemeral

    @property
    def scheme(self) -> str:
        return "codex"

    @property
    def path(self) -> str:
        return self._path

    @property
    def is_ephemeral(self) -> bool:
        return self._is_ephemeral

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def wait_until_ready(self) -> None:
        return None

    def unflushed_agent_messages(self) -> list[Any]:
        return []

    def agent_messages(self) -> list[Any]:
        return []

    def push_message(
        self,
        *,
        message: Any,
        sender: Participant | None = None,
    ) -> None:
        del message
        del sender

    async def restore_session_context(
        self,
        *,
        context: AgentSessionContext,
        llm_adapter: Any = None,
        file_reader: Any = None,
    ) -> None:
        del context
        del llm_adapter
        del file_reader

    def make_toolkit(self) -> Toolkit:
        return Toolkit(name="codex_thread_storage", tools=[])


class CodexThreadStorageRepository:
    def __init__(
        self,
        *,
        client: CodexThreadClient | None = None,
        client_provider: Callable[[], CodexThreadClient] | None = None,
        default_model: Callable[[], str],
        ownership_path: Path | None = None,
    ) -> None:
        self._client = client
        self._client_provider = client_provider
        self._default_model = default_model
        # MeshAgent owns this registry, independently of Codex's transcript home.
        self._ownership = SqliteThreadOwnership(
            ownership_path
            if ownership_path is not None
            else Path.home() / ".meshagent" / "codex-thread-owners.sqlite3"
        )

    async def get_thread_owner(self, *, path: str) -> str | None:
        return await self._ownership.get_thread_owner(path=path)

    async def claim_thread_owner(self, *, path: str, owner_id: str) -> None:
        await self._ownership.claim_thread_owner(path=path, owner_id=owner_id)

    @property
    def scheme(self) -> str:
        return "codex"

    @property
    def client(self) -> CodexThreadClient:
        if self._client is not None:
            return self._client
        if self._client_provider is not None:
            return self._client_provider()
        raise RuntimeError("Codex thread storage repository has no client")

    @property
    def is_ephemeral(self) -> bool:
        return False

    def thread_list_path(self) -> str:
        return ""

    async def create_thread_id(self, *, start_thread: StartThread) -> str:
        params: dict[str, object] = {
            "model": start_thread.model or self._default_model(),
        }
        if start_thread.instructions is not None:
            params["developerInstructions"] = start_thread.instructions
        if start_thread.name is not None:
            params["config"] = {"name": start_thread.name}
        response = await self.client.thread_start(params)
        return response.thread.id

    async def rename_thread(
        self,
        *,
        path: str,
        name: str,
    ) -> ThreadListEntry | None:
        await self.client.thread_set_name(path, name)
        now = datetime.now(timezone.utc).isoformat()
        return ThreadListEntry(
            path=path,
            name=name,
            created_at=now,
            modified_at=now,
        )

    async def delete_thread(
        self,
        *,
        path: str,
        delete_storage: bool = True,
    ) -> None:
        del delete_storage
        await self.client.thread_archive(path)

    async def upsert_thread(
        self,
        *,
        path: str,
        name: str | None = None,
        created_at: str | None = None,
        modified_at: str | None = None,
    ) -> ThreadListEntry | None:
        del path
        del name
        del created_at
        del modified_at
        return None

    async def list_threads(self, *, limit: int, offset: int) -> ThreadListPage:
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        threads: list[Thread] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            response = await self.client.thread_list(
                {
                    "limit": 200,
                    "cursor": cursor,
                    "archived": False,
                }
            )
            threads.extend(response.data)
            cursor = response.next_cursor
            if cursor is None:
                break
            if cursor in seen_cursors:
                raise RuntimeError("Codex thread listing repeated a cursor")
            seen_cursors.add(cursor)
        entries: list[ThreadListEntry] = []
        for thread in threads:
            name = thread.name.strip() if isinstance(thread.name, str) else ""
            if name == "":
                name = thread.preview.strip()
            if name == "":
                name = thread.id
            entries.append(
                ThreadListEntry(
                    name=name,
                    path=thread.id,
                    created_at=str(thread.created_at),
                    modified_at=str(thread.updated_at),
                )
            )
        return ThreadListPage(
            threads=entries[offset : offset + limit],
            total=len(entries),
            offset=offset,
            limit=limit,
        )

    async def watch_threads(
        self,
        *,
        poll_interval: float = 1.0,
    ) -> AsyncIterator[ThreadListEvent]:
        del poll_interval
        await asyncio.Event().wait()
        if False:
            yield
