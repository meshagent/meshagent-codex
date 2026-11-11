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

Set `thread_isolation="participant"` to require a recorded owner for every
thread. Authenticated room participants use a stable owner derived only from the
verified account ID. The ID is hashed into a storage-safe key that cannot be
confused with a raw connection ID; project, room, and account type are not inputs.
Reconnecting with the same user or service account retains access to its threads,
including listings and
events, even when the connection ID or display name changes. Other accounts
remain isolated. Ownership does not grant room or project access: existing
authentication, room/project authorization, and repository boundaries still apply.
Anonymous participants and transports without verified account metadata continue
to use their connection ID.

Explicit creation (`StartThread` or trusted built-in
channel creation) assigns ownership. For existing legacy threads with no recorded
owner, the first explicit open or resume (`OpenThread` or `TurnStart`) persists
the requester's owner identity before allowing access. The thread must already
appear in the configured repository's catalog; an arbitrary unknown ID cannot
be claimed. Listings, event subscriptions, renaming, and deleting do not claim
threads, and ownerless threads remain hidden from listings until claimed.

This compatibility fallback deliberately trusts the first requester, who may
not be the original user. Anyone able to request an ownerless legacy thread by
ID can become its owner. Once claimed, the recorded identity governs all
later access, including after restart. The fallback never overwrites an existing
claim; failed writes and malformed or conflicting records deny access.
Display names and other mutable attributes never identify the owner. Previously
recorded connection-ID owners are preserved: they do not contain enough information
to infer an account, so a new connection cannot take them over. Such records need
an independently verified migration if access after reconnect is required.

Authenticated reconnect support requires the router, room server, Python API SDK,
and agent SDK changes together. The router derives identity from verified account
authentication, and the room server supplies it as protected messaging presence
metadata. Caller-supplied token claims and mutable attributes cannot establish
identity. Existing room messaging and stream clients need no new request fields.
Custom WebSocket authorization callbacks can provide `AuthenticatedIdentity` and
`authenticated_room_name` on their returned `Participant`; they must obtain these
from trusted authentication. The default participant headers alone do not provide
that guarantee. Trusted external channel processes preserve the same metadata.

For Codex-native persistence, MeshAgent keeps a separate write-once SQLite
registry at `~/.meshagent/codex-thread-owners.sqlite3`. It is independent of the
Codex binary and transcript home, including `CODEX_HOME` and
`MESHAGENT_CODEX_HOME`. Pass `thread_ownership_path=Path(...)` to the supervisor
to select another registry, and persist it alongside the Codex state in container
deployments. All instances serving the same threads must use the same registry.
Back up the registry together with the transcripts: losing it makes surviving
threads ownerless and eligible for first-requester claims again. Read errors and
failed claims deny access. To avoid first-requester claims, an administrator can
populate ownership records from independently verified identity data before
serving legacy histories; never infer ownership from names or previews.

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
