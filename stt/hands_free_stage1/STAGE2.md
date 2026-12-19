# Stage 2: supervised capture and VAD

Stage 2 adds capture_stage2.py and test_capture_stage2.py alongside the unchanged
Stage 1 files. No existing working Mouse scripts or Stage 1 source were edited.
Construction/import stays inert and the controller still starts OFF.

Run offline tests in this directory (no hardware or services required):

    python3 -B -m unittest discover -s . -p "test_*.py" -v

On Windows use python instead of python3. Tests inject all Docker/process calls,
use generated PCM and a deterministic speech oracle, and mock the Silero adapter.
They do not load the actual Silero model or verify acoustic detection quality.

CaptureSession integrates with Controller.enable/off/transition/register_worker.
There is deliberately no runnable live entry point or automatic startup.
A future software control/event loop must call tick() and poll_cleanup() regularly,
from separate execution contexts if capture/VAD blocks. off() sets cancellation
and nonblocking stop flags immediately; cleanup performs bounded Docker commands.
No physical OFF button is planned. No physical microphone mute is claimed.

The live adapter is implemented for Linux/WSL but NOT live-tested or invoked.
Explicit CaptureSession.start() with DockerStream opens RTSP and therefore
requires separate live-test approval under AGENTS.md. Do not run it as a smoke test.

Audio format: RTSP over TCP inside ebo-engine, audio stream 0, mono 16000 Hz,
little-endian signed 16-bit PCM. Settings reused from mouse-vad-live-test.py:
minimum speech 200 ms, minimum silence 700 ms, padding 150 ms. VAD evaluation is
batched every 0.5 audio seconds. Pre-roll adds 0.8s before the detected start;
output retains up to 0.4s after the detected end. A start event precedes the
completed utterance. Minimum trailing silence is checked before finalization.
No wake recognition, Whisper transcription, conversation memory, Ollama calls,
Piper, or playback are added in Stage 2.

Limits: 20s maximum utterance, approximately 22.8s maximum PCM window (729600
bytes), 2.8s idle retention, <=1s input chunks, and one odd-byte remainder.
Long speech is discarded instead of forwarding a truncated utterance. Capture
attempts have a 25s wall deadline, 20s silence deadline, and 3s no-data timeout.
Silence causes verified cleanup and immediate bounded capture rollover. EOF/errors cause supervised cleanup then capped 1,2,4,8,15s backoff.
An old endpoint must be verified stopped before retry; no overlapping attempts.
No raw audio or transcripts are written. Diagnostics record exception types only.
The per-session token directory contains stop/exit markers, not audio.

Ownership:
- A unique /tmp/mouse-capture-UUID directory is allocated by a bounded Docker
  control call before launch. Each container supervisor owns one FFmpeg child.
- request_stop only latches an Event; reap writes that token's stop marker.
- The supervisor checks stop every 50ms, uses an independent 30s lifetime and
  FFmpeg's 25s media limit, sends TERM then KILL to its child's exact process
  group, waits for exit, and only then writes the exit marker.
- Host launcher exit is checked independently. Host exit alone is never evidence
  of remote exit. No killall/pkill/name-based termination is used.
- Docker unavailability, supervisor death before exit confirmation, or ambiguous
  launch failures retain unresolved ownership. OFF remains disabled/STOPPING;
  retries and subsequent ON are blocked until verification succeeds.
- Software OFF cancels logical operations immediately; actual remote termination
  depends on regular cleanup polling and Docker connectivity. The remote lifetime
  is a fallback, not a verified physical microphone shutdown guarantee.
- Token directories are intentionally retained as termination evidence. A scoped
  retention/garbage-collection policy is deferred; never delete unresolved tokens.

Remaining decisions before live use:
1. Select the future software OFF UI/control transport and cleanup event-loop
   threading. Never put OFF processing behind VAD/model inference work.
2. Confirm the installed container supports Python, FFmpeg, /tmp writes and the
   exact supervisor behavior in an explicitly approved live validation session.
3. Decide manual recovery/status handling when a supervisor exits without proof;
   the implementation intentionally fails closed rather than guessing.

Stage 2 stops here. The original Stage 1 README describes its own historical
scope; this document describes the added Stage 2 functionality and limitations.
No services restarted, MQTT sent, live audio captured, or hardware controlled
while implementing or testing this stage.