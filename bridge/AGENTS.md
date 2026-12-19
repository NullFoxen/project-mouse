# Project Mouse

Mouse is a local AI companion built around an Enabot EBO Air 2 robot.
This file records development rules and architecture observed by read-only
inspection of `~/mouse-bridge`, `~/mouse-stt`, and `~/mouse-voice`.
All three directories were accessible. Runtime behavior was not tested.
Apply these rules to work on Mouse, including its related sibling directories.

## Development rules

1. Never overwrite, remove, or modify a known-working script without first
   making a timestamped backup, for example `script.py.bak.YYYYMMDD-HHMMSS`.
   Preserve existing `.WORKING.py` and `.before-*` backups as recovery references.
2. Prefer small, testable changes over wholesale rewrites.
3. Explain proposed changes before implementing them.
4. Do not restart Docker, control robot movement, activate cameras or
   microphones, or publish MQTT commands without explicit user approval.
   Starting services or running live robot tests also requires explicit approval.
5. Preserve the existing Ollama personality and custom model `mouse`, and the
   Piper voice `en_GB-northern_english_male-medium`. Do not replace or retune
   either without explicit approval.
6. A microphone OFF switch is NOT a project goal (owner's decision,
   2026-12-11); do not prioritize mic-OFF work. Scripts must still clean up
   their capture processes (including FFmpeg inside `ebo-engine`) when they
   exit, so stray readers don't waste resources or destabilize the stream.
7. Never commit or expose credentials, tokens, passwords, or private recordings.
   Treat `.secrets/`, runtime data, extracted keys, and audio files as sensitive;
   do not copy their contents into documentation, logs, or shared output.
8. Prioritize reliable operation and responsiveness over adding features.
9. Verify changes with appropriate tests and report results, including what was
   not tested. Prefer offline/static checks where suitable. Tests that activate
   hardware or publish commands require the approval described above.
10. Ask before making major architectural changes.

## Architecture and paths

Paths below are relative to the user's home directory (`/home/YOUR_USER`
in the inspected installation).

### Robot bridge: `~/mouse-bridge`

- `docker-compose.yml` defines service/container `ebo-engine`, using the base
  image `ghcr.io/playcolors-co/ebo-engine:latest` on `linux/amd64`.
  Host ports 8098 (data API), 8100 (MCP), and 8554 (RTSP) bind to loopback.
  The host `data/` directory is mounted as `/data` in the container.
- `docker-compose.override.yml` selects `ebo-engine:audio-fix-test` and sets
  restart policy to `no`, overriding the base file's `unless-stopped` policy.
  `docker-compose.rtc-test.yml` selects `ebo-engine:rtc-ready-test` when included.
  These are file configurations; the running container/image was not inspected.
- `ha-enabot-source/` contains bridge source and upstream documentation.
  Relevant files under `ha-enabot-source/ebo/` include `ebo_bridge.py`,
  `ebo_video.py`, `ebo_cloud.py`, `ebo_sign.py`, `ebo_mcp.py`, `panel.py`,
  `run.sh`, and `Dockerfile`.
- Bridge source uses Agora RTC, MQTT command handling, and an RTSP video/audio
  pipeline. Source includes audio and movement watchdog logic. Source presence
  does not establish which revisions are installed in a container image.
- Conversation scripts run FFmpeg inside `ebo-engine` to read audio over TCP
  from `rtsp://127.0.0.1:8554/ebo` (container loopback).
- Speech playback copies generated audio to host `data/mouse_live.wav`, then
  publishes `ebo/talk` with payload `/data/mouse_live.wav`, QoS 1, to MQTT
  at `127.0.0.1:1883` from inside the container. MQTT is not exposed by the
  inspected base Compose port list.
- Other directories include `.venv/`, `.venv-voice/`, `voice-models/`,
  `frida/` (probing/key-extraction tooling), `apks/`, `.secrets/`, and `data/`.
  Do not run probing/key-extraction tools as routine validation.

### Speech recognition and conversations: `~/mouse-stt`

- `.venv/` provides the interpreter explicitly used for the VAD recorder.
  Scripts use faster-whisper `base.en` on CPU with `int8` compute.
  Speech detection uses faster-whisper's Silero VAD helper
  `get_speech_timestamps` and `VadOptions`.
- `mouse-wake-reply.py` invokes `mouse-vad-live-test.py`, checks that
  `mouse_vad_trial.wav` is fresh, transcribes it, and responds only when the
  transcription begins with “Hey Mouse.” It performs one capture/reply cycle;
  it is not a continuously running wake-word service.
- `mouse-wake-reply.WORKING.py` is the user-designated known-working backup of
  the first successful voice-activated conversation. At inspection it was
  byte-for-byte identical to `mouse-wake-reply.py`. Protect both.
- `mouse-vad-live-test.py` captures mono 16 kHz PCM from RTSP, detects completed
  speech, and writes `mouse_vad_trial.wav`. It limits FFmpeg capture to 20 seconds,
  has a 25-second loop deadline, and terminates/kills its child in `finally`.
  The wake-reply caller also sets a 45-second recorder timeout. These bounds
  and cleanup are not proof of a verified end-to-end microphone OFF control.
- `mouse-conversation.py` records seven-second turns after ENTER, maintains
  up to six exchanges of chat history, and offers Q/quit between turns.
  `mouse-conversation.WORKING.py` is an existing recovery reference.
- `mouse-live.py` provides a single prompted turn; `mouse-session.py` provides
  repeated prompted turns through `~/mouse-voice/mouse-speak`.
  They use `~/mouse-bridge/data/mouse_live_input.wav` for captured audio.
- Additional experiments include `mouse-vad-live.py`, `mouse-wake-test.py`,
  and `mouse-vad-live-test.WORKING.py`. A script named “test” can still activate
  capture or send robot commands: inspect it before running it.

### Language model and speech synthesis: `~/mouse-voice`

- Scripts call local Ollama at `http://127.0.0.1:11434` with model `mouse`.
  Conversation/wake-reply scripts use `/api/chat`; `mouse-talk` uses
  `/api/generate`. Requests set `stream: false` and `think: false`.
  The model's personality definition was not found in the inspected scripts;
  preserve the existing Ollama model rather than inventing a replacement.
- `mouse-talk` generates a reply and synthesizes `mouse_reply.wav` using
  `.venv/bin/python -m piper`, with models under `models/`.
- `models/en_GB-northern_english_male-medium.onnx` and its `.onnx.json`
  configuration are present and are the voice selected by the scripts.
  Other voice models exist, but are not the selected Mouse voice.
- `mouse-speak` wraps `mouse-talk`, copies the WAV into the bridge, and publishes
  the MQTT playback command. Running it interacts with the physical robot.
- Existing `mouse-talk.before-*` files are recovery references. WAV files in
  this directory and `~/mouse-stt` may contain private speech.

## Reliability notes and validation boundaries

The user reports occasional RTSP 404 errors after the robot sleeps or disconnects.
Treat this as a known operational issue, not a verified diagnosis. Inspect capture
failure handling and stream readiness before proposing a fix; do not automatically
restart Docker, wake the robot, or activate streams to investigate it.

For documentation-only work, verify the document against inspected source and
configuration without executing application scripts. No services, microphone or
camera capture, MQTT publication, or live robot tests were run for this inspection.
