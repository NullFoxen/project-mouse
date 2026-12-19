# Project Mouse

Mouse is a local-AI companion robot built on an **Enabot EBO Air 2**. The long-term goal is a
college flipped-classroom helper that moves around the room, talks with students, and reads
pages and the whiteboard.

Everything "smart" runs locally on a Windows 11 + WSL2 (Ubuntu 24.04) host:

| Piece | What it does |
|---|---|
| **Bridge** (`bridge/ebo-patched/`) | Docker container `ebo-engine` based on [Playcolors-co/ha-enabot](https://github.com/Playcolors-co/ha-enabot) (MIT). Connects to the robot over Agora RTC, exposes video/audio as RTSP (`rtsp://127.0.0.1:8554/ebo`) and takes commands over MQTT (`ebo/move/vector`, `ebo/talk`, `ebo/dock`, ...). Our patches: wake/off-dock fixes, login retry, native 2304x1296 video at 6 Mbps. |
| **Vision + movement** (`bridge/mouse-*`) | `mouse-roam` (explore, narrate, find a goal, find open space, return to dock), `mouse-look`, `mouse-find`, `mouse-explore`, `mouse-wake`, and `mouse-debug` (live debug web page). Vision runs on Ollama `qwen3-vl:4b-instruct`. |
| **Speech in** (`stt/`) | faster-whisper `base.en` (CPU, int8) + Silero VAD, "Hey Mouse" wake reply, conversation loops. |
| **Speech out** (`voice/`) | Ollama custom model `mouse` (on `qwen3:8b`) for personality, Piper voice `en_GB-northern_english_male-medium` for TTS. |

## Status (Dec 2026)
- Roams rooms on carpet with edge-based stuck detection, obstacle streaks and narration.
- Finds named objects and returns to the dock on command (built-in `ebo/dock`).
- Reads book spines at native resolution; whiteboard reading is next.
- Works from any Wi-Fi (cloud relay), tested at home and on public Wi-Fi.

## What is NOT in this repo
Credentials, `.secrets/`, `options.json`, tokens, device IDs, audio recordings, voice/vision
models, logs, and the robot-probing tools. Paths in scripts use `/home/YOUR_USER` as a placeholder.

## Layout
This repo is a mirror. The working copies live in `~/mouse-bridge`, `~/mouse-stt` and
`~/mouse-voice`; `tools/sync.sh` copies an explicit allowlist of files in before each commit.

## Safety rules for contributors
See `bridge/AGENTS.md`: back up before editing working scripts, and never move the robot,
publish MQTT or restart Docker without the owner's OK.
