# Stage 3: wake recognition and conversational memory

New files: conversation_stage3.py, test_conversation_stage3.py, STAGE3.md.
Original Mouse scripts and Stage 1/2 files are unchanged. New Stage 3 files were
backed up before refinement. There are no transcript or recording writes.

Run the combined offline suite from this directory:

    python3 -B -m unittest discover -s . -p "test_*.py" -v

On Windows use python instead of python3. Tests use generated PCM, fake Whisper,
manual futures, fake clocks, injected Ollama responses, and mock completion events.
No actual models, HTTP requests, Docker, audio, MQTT, or hardware are used.

## Components

ConversationController subclasses Stage 1 Controller, uses its OFF latch,
operation identity, worker ownership and cleanup, and accepts a factory producing
Stage 2 CaptureSession instances. No capture factory is supplied by default.
Import, construction and explicit enable do not themselves open a microphone.
There is no executable live entry point, service, or software-control UI yet.

WhisperCPU constructs base.en with device=cpu and compute_type=int8. It consumes
Stage 2 mono 16kHz int16 PCM as an in-memory float32 array; language=en, beam_size=5.
One lazily loaded model is reused until OFF and verified inference cleanup.
The first utterance incurs model loading. Nothing loads once per sentence.

Wake matching reuses ^\s*hey[\s,!?]+mouse\b[\s,!?]*, case-insensitively.
Speech not beginning with the prefix is ignored in wake-only mode. The remaining
text becomes the question; name-only wake uses the existing short acknowledgement
fallback. No replacement personality or system prompt is supplied.

OllamaChat only constructs payloads for an injected transport: model mouse,
think=false, stream=false, keep_alive=30m, num_ctx=4096, num_predict=512. No live
HTTP adapter is implemented or called. Transport contract: honor timeout=120 and
operation.check(), bound response size, avoid transcript logging, and stop/close
its request on cancellation when possible. Ollama server-side inference stopping
is not established by cancellation of the local job.

## Turn and memory semantics

Only Stage 2's current capture object's verified-complete utterance is consumed.
Each turn has a unique identity and cancellation token. Completed capture workers
are released only after Stage 2 reports verified process exit. Duplicated events,
AI completions, stale sources, old sessions, and late playback tickets are rejected.
No new capture runs during recognition, generation, or mock playback waiting.

A reply moves to PLAYBACK without synthesizing or publishing audio. Its unique
playback_ticket can be passed to mock_playback_completed(ticket). Only a matching,
unexpired completion commits the exchange and starts a 20-second FOLLOW_UP window.
MQTT publication is never treated as completion. Stage 4 playback remains absent.

Follow-up eligibility is fixed at speech-start time. An utterance starting just
before expiry can finish/transcribe afterward. Duplicate starts cannot extend or
change eligibility. Silence automatically expires the window to wake-only and
clears memory. Empty speech is ignored without extending the existing window.
Connection failure clears follow-up and memory; successful reconnection starts
in wake-only mode. OFF clears memory and invalidates every outstanding ticket.

Memory holds at most six complete exchanges. Before each request, whole oldest
exchanges are removed to fit the request budget. Oversized questions are rejected,
not silently truncated. Memory remains in RAM only.

## Context budget assumption

The current inspected model context is 4096. Default reservations are 1536 tokens
for the unchanged model's system/template and 512 for output. Input is conservatively
charged one token per UTF-8 byte plus 64 tokens per message. This is intentionally
stricter than typical tokenization and can evict history before six exchanges.
The prior short benchmark processed 842 prompt tokens, consistent with this reserve,
but this is NOT an exact audit of the current template/tokenizer. The reservation
must cover the real template for the bound to hold. ContextBudget supports an
injected audited counter and reserve. No online tokenizer or metadata calls occur.
The 512 output-token ceiling may truncate long replies; revisit before live use.

## Cancellation and deadlines

Default deadlines: transcription/model load 30s, generation 120s, mock playback 60s.
Timers are driven by tick(); software OFF must be dispatched independently of a
blocked capture/VAD pump. Overlapping pumps are rejected. Inference uses a single
worker executor, so the control lock is never held for model/transport calls.

OFF immediately cancels logical work, clears history and rejects results. Queued
futures are cancelled. Running native Whisper inference cannot be forcibly stopped
in a Python thread; STOPPING remains until futures finish. A new ON is denied until
cleanup is verified. Timeouts similarly reject late results and wait for old work
before accepting new capture. No claim of physical microphone shutdown is made.

Software integration must keep calling tick() and OFF cleanup polling without
serializing the OFF control behind capture/VAD/inference. Any future transport
must support cancellation and bounded reads. A hard limit on native inference
would require a supervised inference process, a later design decision.

## Remaining decisions and stage boundary

- Audit actual system/template token overhead or inject an exact tokenizer before
  live deployment; confirm the 512-token output ceiling is suitable for Mouse.
- Decide software OFF/control dispatch and event-loop threading. No physical button.
- Decide whether cooperative Whisper cancellation is sufficient or a separately
  supervised inference worker is required for hard shutdown deadlines.
- Live Ollama transport and actual Piper/robot playback completion are not built.
  Stages 4/5 and live tests still require separate approval.