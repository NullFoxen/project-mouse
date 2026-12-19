# Stage 4B Part 1: correlated playback tracking (offline only)

Files added: playback_protocol4b.py, test_playback_protocol4b.py, this document.
No Stage 1-4A source, original Mouse conversation/voice scripts, configuration,
or ebo_bridge.py is modified. New files are backed up before refinements.
No real MQTT transport, bridge integration, synthesis, audio file access, services,
model requests, or hardware actions are implemented by this module.

## Existing bridge findings and protocol boundary

The inspected bridge still accepts plain paths on ebo/talk, queues strings,
transmits decoded frames and logs '[talk] done'. This is not correlated status;
the log can occur after cancellation/send errors. Its generic disconnected-command
handler calls _ensure_connecting and defers non-movement commands. Consequently,
legacy talk/stop is NOT a safe disconnected cancellation endpoint for this design.

The following topics are NEW proposed endpoints, not supported by the existing
bridge. MockTransport never connects to a broker and rejects real transport
objects. QoS=1, retain=false are metadata on an in-memory outbox only.

    ebo/talk/request    request admission (not automatic wake/reconnect)
    ebo/talk/query      local status-cache lookup, including while disconnected
    ebo/talk/cancel     scoped cancellation/tombstone, including while disconnected
    ebo/talk/status     correlated status events and query/cancel replies

Before actual bridge integration these handlers MUST run before the generic
cold-wake/deferred-command block. Query/cancel must never call _ensure_connecting,
send a robot command to establish a connection, or enter the deferred queue.
A request while disconnected is rejected as failed without waking/defer. Cancel
must remove an existing matching deferred intent as well as queued/active work.
No cancellation may globally stop unrelated playback or reset a global stop flag.
Legacy plain-path behavior can remain on ebo/talk; do not publish these structured
requests to an unmodified bridge's plain-path handler.

## Wire contract version 1

Request example (IDs are illustrative; expiry must be a current Unix timestamp):

    {"version":1,"request_id":"request-uuid","session_id":"session-uuid",
     "bridge_id":"bridge-boot-uuid","expires_unix_ms":1900000000000,
     "source":"/data/request-uuid.wav"}

Controller session IDs change on every successful explicit ON. Request IDs are
unique per reply (the controller job's UUID); the complete identity includes the
expected bridge boot ID. A future bridge generates a fresh boot ID on each start.
This part injects the ID; capability/identity discovery is not implemented yet.

Query and cancel carry the same identity and expiry plus command_id. Query IDs
and cancel IDs are distinct, stable across retries and not reused between clients.
Replies echo command_id as reply_to. No response to an unrelated query can alter
state. Cancellation is honored even after the request deadline: it is cleanup,
not permission to start work. A tombstone must be created even if the play request
has not arrived, so cancel-before-play and delayed QoS duplicates cannot start it.

Status example:

    {"version":1,"request_id":"request-uuid","session_id":"session-uuid",
     "bridge_id":"bridge-boot-uuid","sequence":3,"state":"source_drained",
     "execution_verified":true,"decoder_reaped":true,"transmission_verified":true}

States: accepted, started, source_drained, failed, cancelled, unknown/unverified.
Sequence is monotonically increasing per request within a bridge instance.
Duplicate events and older sequences are ignored. Conflicting same-sequence or
terminal status fails closed. Intermediate events may be lost: a matched query
can recover cached terminal status without replaying the request.

source_drained means the bridge finished submitting the entire decoded source
through its RTC audio sender without detected failure, successfully decoded EOF,
and verified the owned decoder exited. A real implementation must inspect decoder
exit and sender error/return status; the current bridge log is insufficient.
It is NOT proof of physical speaker completion, audibility, or per-packet delivery.
The mock bridge only simulates this evidence; no real transmission was verified.
Failed/cancelled termination is verified only when the matching queued work cannot
start and owned execution has stopped. Unknown status never proves termination.

## Resume and OFF semantics

PlaybackClient keeps execution verification separate from listening permission.
source_drained starts a monotonic settling timer on first valid receipt. Duplicate
or repeated terminal events do not extend it. The placeholder interval is 1s,
but settling_validated defaults to false: successful draining alone cannot resume
listening. Tests explicitly set true to simulate a future approved/calibrated
policy. No acoustic interval has been live-validated.

TrackedConversationController is an opt-in Stage 3 subclass. It is OFF initially,
with no capture factory or live model transport by default. A current mock reply
must explicitly be associated with a fake source via track_playback('/data/x.wav').
No such file is read, copied, or generated. The source is only protocol metadata.
The original Stage 3 mock_playback_completed shortcut is disabled in this subclass.
Only verified source draining plus approved elapsed settling commits history and
starts the 20-second follow-up window. Status processing and the resume decision
are serialized; software OFF remains the authoritative session cancellation.

Failed, cancelled, unknown, timeout or changed bridge identity requests software
OFF on the next controller tick; capture remains paused beforehand in PLAYBACK.
The subclass prevents the original Stage 3 playback-timeout recovery from falling
through to wake capture. Missing protocol association times out to OFF as well.

OFF sets a nonblocking stop Event immediately. Cleanup poll/reap enqueues scoped
cancel/query messages in the mock outbox. Late acknowledgements may prove remote
execution has stopped and permit shutdown verification, but cannot restore resume
permission or enable a controller. ON stays rejected while protocol ownership is
unverified. Even a confirmed drain does not establish physical speaker mute.
A restart alone is not old-worker termination evidence; unresolved ownership may
require explicit manual diagnosis in later live integration, never forced ON.

## Offline reference bridge and bounded state

MockPlaybackBridge is a contract simulator, not a replacement physical bridge.
It implements admission, deduplication, immutable terminal status, query cache,
cancellation tombstones, request expiry and bridge-ID rejection. It never opens
a stream, reconnects, wakes, sends audio, or controls a robot. starts counts mock
state transitions only. Records are bounded (default 256), never evicted in this
part; exhaustion returns unknown rather than forgetting a tombstone. The outbox
is also bounded (256). Overflow fails closed. No transcript/audio is stored.

Future cache retention/garbage collection must not forget cancellation while an
old request could still arrive. Unix request expiry depends on a shared clock;
local supervision uses monotonic time. Clock skew/rollback and safe persistent
or per-boot cache recovery need decisions before real deployment. Queued messages
must not be automatically retargeted to a new bridge instance. There is no automatic
play resubmission: query first; any new attempt needs a fresh request decision.
Future source validation must also reject symlinks/unsafe resolved paths when real
WAV files are introduced; this part only validates scoped path syntax.

## Tests

Run from this directory in WSL for the complete regression/socket suite:

    python3 -B -m unittest discover -s . -p 'test_*.py' -v

The Part 1 tests alone can run on Windows or Linux:

    python3 -B -m unittest discover -s . -p 'test_playback_protocol4b.py' -v

Only mock transports, bridge simulation, fake clocks and model jobs are used.
Prior Stage 4A regression tests use temporary local Unix sockets on Linux and
remove them. No actual MQTT or Ollama requests, audio capture/playback, Docker
restart/rebuild, persistent services, microphones, cameras or movement occur.

Coverage: IDs, boot/session isolation, all states, transmission/termination proof,
settling defaults and boundaries, duplicates/reordering/conflicts, lost events and
query recovery, cancellation before request, lost cancellation acknowledgements,
expiry/timeouts, bridge restart, disconnected cancel/query, bounded caches/outbox,
OFF, uncertain shutdown and ON rejection, stale callbacks after re-enable, and
preventing Stage 3 shortcuts/timeouts from restarting listening.

## Outstanding risks and next approval boundary

- Actual bridge admission/cancel/query handlers, SDK send verification, decoder
  supervision and scoped deferred-queue removal are not implemented or deployed.
- Real MQTT status loss/disconnect behavior and bridge boot identity discovery are
  untested; only the reference contract is simulated.
- Acoustic settling is unvalidated and disabled by default. No physical speaker
  completion or microphone shutdown is claimed.
- Safe cache retention, clock assumptions and unresolved-old-worker recovery need
  agreement before live integration.
- The existing Stage 4A standalone CLI still uses its state-only Controller. This
  subclass is not wired into a live application, service, Piper or robot playback.

Stop after Part 1. Any real bridge modification, MQTT adapter, synthesis integration,
deployment or live validation requires separate approval.