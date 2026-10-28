# meshagent-codex

`meshagent-codex` provides a Meshagent `AgentSupervisor` implementation backed
by the vendored Codex Python app-server SDK.

## Included

- `CodexAgentSupervisor`: creates one `CodexAgentProcess` per Meshagent thread.
- `CodexAgentProcess`: sends `TurnStart`, `TurnSteer`, and `TurnInterrupt`
  messages to Codex and emits standard Meshagent `AgentMessage` events.
- Vendored `openai_codex`: the upstream Codex Python SDK package, including
  generated app-server models and the async client.

## Example

```python
from meshagent.codex import AppServerConfig, CodexAgentSupervisor

supervisor = CodexAgentSupervisor(
    participant=room.local_participant,
    config=AppServerConfig(cwd="/workspace"),
    default_model="gpt-5.5",
)
```

By default, `AppServerConfig` uses `codex` on `PATH`. Set
`AppServerConfig.codex_bin` to launch a specific Codex binary. If you install
`openai-codex-cli-bin` separately on a supported platform, it can still be used
as a fallback runtime.

## MeshAgent Codex distribution

The independently buildable Rust distribution lives in [`distribution/`](distribution/README.md).
It pins an OpenAI Codex release and maintains an ordered patch series without
checking the upstream Rust source into this repository. The Python integration
in this package remains separate from that source overlay.

## Participant-isolated threads

Set `thread_isolation="participant"` to require an immutable `Participant.id`
owner for every thread. Only explicit creation (`StartThread` or trusted built-in
channel creation) assigns ownership. Opening,
resuming, listing, renaming, or deleting a legacy thread does not claim it.
Display names and other mutable attributes never identify the owner. A transport
that assigns a fresh participant ID on reconnect creates a different principal;
sharing a display name does not restore access. Use a trusted transport identity
contract when durable access across connections is required.

For Codex-native persistence, MeshAgent keeps a separate write-once SQLite
registry at `~/.meshagent/codex-thread-owners.sqlite3`. It is independent of the
Codex binary and transcript home, including `CODEX_HOME` and
`MESHAGENT_CODEX_HOME`. Pass `thread_ownership_path=Path(...)` to the supervisor
to select another registry, and persist it alongside the Codex state in container
deployments. All instances serving the same threads must use the same registry.
Missing ownership records fail closed. Only a trusted administrative migration
may assign owners to preexisting threads; never infer them from names or previews.

Dataset persistence stores ownership claims alongside the thread index. Keep
these tables and transcripts under agent-only write grants; direct dataset access
is outside supervisor isolation. Concurrent conflicting claims are retained and
make the thread inaccessible. Normal rename/delete operations do not remove
ownership tombstones. Custom thread repositories used with participant isolation
must implement `get_thread_owner` and `claim_thread_owner` with the same contract.
Global isolation retains shared thread behavior.

Ownership uses the principal supplied by each trusted channel. Mail currently
assigns IDs per message, and queue principals come from the configured queue
bridge. A matching display name, email header, or queue field is not an additional
authentication guarantee. Keep those inputs trusted; cross-message mail access
requires an explicit stable authenticated identity contract or global isolation.
