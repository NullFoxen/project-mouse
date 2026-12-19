# Mouse hands-free controller: Stage 1 only

This isolated framework defaults to OFF. It imports no existing Mouse scripts
and launches no processes, services, audio, network requests, or MQTT commands.
All external interfaces have mock implementations only.

Run offline tests from this directory:

    python3 -B -m unittest discover -s . -p "test_*.py" -v

On Windows use python instead of python3. The -B option avoids bytecode writes.

Controller.enable() is the explicit local ON entry point. Controller.off() is
an in-process local OFF control: it latches disabled and cancels the operation
before requesting nonblocking worker stops. poll_cleanup() performs bounded
reaping; STOPPING remains visible until every owned endpoint verifies exit.
A GUI/button/socket control and executable event loop are not implemented.
Do not equate this API with a deployed user-facing microphone OFF button.

State transitions and every delayed result/retry carry an Operation identity.
Old callbacks are rejected even after a subsequent explicit ON. Adapters must
check cancellation before side effects. No timeout or acknowledgement enables
listening independently. The reconnect method computes capped backoff only;
it does not schedule timers, sleep, connect, or open a microphone.

Worker ownership contract:
- Register handles before launch. Launch and request_stop must synchronize so
  cancellation of an unstarted handle permanently prevents launch.
- Register the host launcher and container-side FFmpeg as separate endpoints.
- request_stop is idempotent/nonblocking; reap is bounded, escalates termination
  when needed, and reports success only with verified endpoint exit.
- Failures retain ownership and block re-enabling. Never use broad process kills.
- Future reconnect logic must reap the previous capture endpoints before launch.

These contracts are modeled with mocks, not implemented for OS/container
processes. Physical microphone closure is NOT verified. Local capture shutdown
and robot microphone closure will need separate status and approved live tests.

Not implemented: continuous PCM capture, Silero VAD, real Whisper/Ollama/Piper
adapters, robot playback, completion acknowledgements, conversation memory,
follow-up timers, real reconnect scheduling, external OFF UI, worker launch,
container cleanup transport, hardware microphone closure, or service packaging.
Existing Mouse personality, voice, configuration, scripts and backups are untouched.

Before Stage 2, decide the user-facing OFF control and container worker ownership
mechanism. Before playback integration, decide correlated completion/status
signaling. Real adapters must be reviewed for cancellation races before use.
Stage 2 requires separate approval.