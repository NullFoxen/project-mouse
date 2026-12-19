# Stage 4A: responsive software ON/OFF and verified cleanup

Scope: controller cleanup refactor and local software control only. The bridge,
original working scripts, Stage 2 capture and Stage 3 conversation source remain
unchanged. No real capture, model transport, Piper or playback is wired into the
standalone control server. Stage 4B and subsequent work remain unimplemented.

## Exact interface (Linux/WSL)

Default socket: /tmp/mouse-control-<numeric UID>/control.sock
Parent: current-user-owned real directory, permission 0700.
Socket: permission 0600. Linux SO_PEERCRED rejects different-UID peers.
No TCP or network listener is created. Existing socket/file paths are never
replaced automatically. An insecure or symlink parent is refused.

Commands are exactly uppercase ON, OFF, STATUS, ASCII, newline-terminated.
One command per Unix stream connection; response is one newline-terminated JSON
object. Commands exceeding 128 bytes, invalid encodings and multiple commands in
one received request are rejected. Idle peers expire after one second. The socket
loop multiplexes clients so a partial/idle request cannot block other clients.

Examples from this directory, for future explicit manual use:

    python3 -B control_stage4a.py serve
    python3 -B control_stage4a.py ON
    python3 -B control_stage4a.py OFF
    python3 -B control_stage4a.py STATUS

Use --socket /absolute/private-directory/control.sock on both server and client
to choose another local path. serve is foreground, starts OFF, and is NOT installed
or started as a service. Its ON changes the state-only controller; it does not
activate any microphone or model. No server was left running after validation.
Ctrl-C closes the foreground endpoint and requests OFF. Abrupt process termination
cannot establish shutdown verification; never infer it from socket disappearance.

Python integration:

    server = ControlServer(existing_conversation_controller, socket_path)
    server.start()                  # requests OFF; never enables automatically
    request('ON', socket_path)      # succeeds only after prior cleanup is verified
    request('OFF', socket_path)     # returns cancellation/status without reaping
    request('STATUS', socket_path)
    server.close()                  # OFF and endpoint closure; not a cleanup proof

ControlServer does not pump capture or conversation ticks. A later application
must dispatch those separately. The listener and cleanup worker use separate
threads. Listener exit requests OFF. Constructing/importing the module starts
nothing. Starting the server on an active controller requests OFF and may leave
STOPPING until existing worker ownership is resolved.

## Response/status semantics

Every valid command returns an atomic snapshot with:
- ok: command accepted; ON rejection returns error=ON_REJECTED.
- state and enabled: Stage 1 state and authoritative software listening permission.
- off_requested: cancellation has been latched; reset only by a successful ON.
- shutdown: ACTIVE, OFF_REQUESTED, SHUTDOWN_UNCERTAIN, or SHUTDOWN_VERIFIED.
- shutdown_verified: true only when disabled, no owned workers remain, and no
  cleanup pass is in flight.
- workers_pending, cleanup_in_progress, generation, cleanup_errors.

OFF_REQUESTED means disabled and cancelled, with verification pending. A completed
cleanup attempt that cannot verify every worker reports SHUTDOWN_UNCERTAIN, with
ownership retained. Subsequent successful verification reports SHUTDOWN_VERIFIED;
it never enables listening. An in-flight first cleanup can remain OFF_REQUESTED
while its worker is blocked; cleanup_in_progress exposes that fact.

No-argument STATUS has no side effects. Repeated OFF is safe. Concurrent commands
linearize in main-lock acquisition order. Concurrent ON requests do not create
multiple sessions. A later explicit ON may succeed after verified shutdown;
queued callbacks, retries and cleanup completions cannot substitute for ON.
Historical error types (last 20 cleanup errors) may remain after successful cleanup;
shutdown_verified is determined by current ownership, not historical diagnostics.
No transcripts, recordings, tokens or detailed exception messages are returned.

## Cleanup and cancellation

poll_cleanup serializes passes with a separate nonblocking gate. It snapshots
worker identities and session generation under the main lock, performs request_stop
and reap outside that lock, then removes only verified identities from the same
session. ON is forbidden while workers or an in-flight cleanup pass remain.
Repeated OFF during reaping cannot cause an old completion to overwrite a new ON.
Unknown/failed workers stay owned and block activation. Cleanup never broad-kills
processes or guesses that host exit proves container exit.

OFF still calls worker request_stop under the main lock. That method's existing
contract is strictly nonblocking: set cancellation flags and return. Docker calls,
process waits, model calls and remote verification belong in reap, not request_stop.
All current adapters follow this design; future adapters must preserve it.

Stage 3 OFF clears history/jobs/tickets and cancels queued futures. Running native
Whisper or an uncooperative injected model request may continue until it returns;
results are rejected immediately. STOPPING persists and another ON is refused
until ownership is actually reaped. No attempt is made to kill a Python thread.
The same ownership/status rules are tested with mock Piper and playback workers.
Actual Piper/playback adapters are deferred to Stage 4B.

ControlServer.close has bounded joins and removes only its own socket inode. If a
cleanup adapter is still blocked, its daemon cleanup thread may finish later;
endpoint closure is not verified worker shutdown. Keep the owning application
alive for cleanup/status when real adapters are eventually connected. A hard
cleanup/inference deadline requires a supervised process design, not thread kills.
There is no automatic stale-socket recovery or persistent shutdown journal.
No claim is made that the robot's physical microphone or speaker is muted.

## Offline verification

From this directory in WSL:

    python3 -B -m unittest discover -s . -p 'test_*.py' -v

Linux is required to exercise real Unix permissions and SO_PEERCRED. Those tests
are explicitly skipped on Windows; core/controller tests still run there.
Tests use synthetic PCM, mocked inference/transports/Piper/playback, event/barrier
synchronization, and temporary Unix sockets. Temporary sockets and test directories
are cleaned up. No Docker, MQTT, live model calls, real microphone, speaker, camera,
robot movement, or persistent services are used.

Coverage includes OFF in every operating state, native inference still running,
cleanup blocking/failure/partial verification, concurrent cleanup passes and ON/OFF,
ON racing cleanup completion, late AI/playback callbacks and stale retries,
lock contention, user/socket permissions, invalid/slow clients, socket ownership,
endpoint closure, and the entire existing Stage 1-3 regression suite.

## Files and backups

Modified: controller.py (timestamped backup made before editing).
New: control_stage4a.py, test_control_stage4a.py, STAGE4A.md.
New module/test refinements also receive timestamped .bak.YYYYMMDD-HHMMSS copies.
All existing recovery references and original Mouse scripts are preserved.