# Project Mouse 🐭

**Mouse** is a local-AI companion robot built on an **Enabot EBO Air 2**. He drives around a
room, describes what he sees, talks back in his own voice, finds objects, reads text, and
drives himself home to his charger.

The long-term goal is a **college flipped-classroom assistant**: a small robot that moves
around the room, talks with students, and reads pages held up to it and the whiteboard.

All of the intelligence (vision, language, speech recognition, speech synthesis) runs
**locally** on one PC. The robot itself is unmodified: no firmware changes.

---

## Features

| | Status |
|---|---|
| Wake the robot from the host and confirm video + microphone | ✅ working |
| Smooth roaming with obstacle and stuck detection (carpet and wood floors) | ✅ working |
| Spoken narration of what he sees ("A model ship is a splendid sight!") | ✅ working |
| Find a named object ("cello case", "bookcase") | ✅ working, sometimes confuses look-alikes |
| Find open floor space | ✅ working |
| Return to the charging dock | ✅ working (uses the robot's built-in docking) |
| Voice conversation ("Hey Mouse...") | ✅ working, one turn at a time |
| Read book spines / printed text at native 2304×1296 | 🧪 promising |
| Whiteboard reading | 🔜 next |
| Classroom mode (students, Q&A, flipped-classroom help) | 🔜 planned |

Works from any Wi-Fi network the robot can join: the link to the robot goes through the
manufacturer's cloud relay, so the robot and PC don't need to be on the same network.

## How it works

```
  EBO Air 2  ──Agora RTC (cloud)──▶  ebo-engine bridge (Docker)
                                       │  RTSP video+audio  rtsp://127.0.0.1:8554/ebo
                                       │  MQTT commands     127.0.0.1:1883 (inside container)
                                       ▼
        ┌──────────────┬───────────────┼────────────────┬───────────────┐
   mouse-roam/find  mouse-look     stt/ (whisper)    voice/ (LLM+TTS)  mouse-debug
   vision: Ollama   qwen3-vl:4b    "Hey Mouse"       Ollama "mouse"    live web page
                                                     + Piper voice
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for details.

## Repository layout

```
bridge/              host-side robot tools + bridge configuration
  mouse-wake         wake Mouse (fresh bridge process), wait for video + mic
  mouse-roam         continuous roaming, narration, goal seeking, find-open, dock-at-end
  mouse-look         turn in place, look in N directions, describe the room
  mouse-find         search for named objects
  mouse-explore      older step-by-step explorer
  mouse-debug        read-only live debug web page (what he sees / decides / sends)
  ebo-patched/       our patched files for the upstream ha-enabot bridge
  docker-compose*.yml
  AGENTS.md          development and safety rules (read this first)
stt/                 speech recognition and conversation loops (faster-whisper + Silero VAD)
  hands_free_stage1/ staged hands-free controller design, with offline tests
voice/               mouse-talk (Ollama LLM + Piper TTS), mouse-speak (play on robot)
docs/                setup, usage, architecture, roadmap
tools/sync.sh        copies the allow-listed files from the working folders into this repo
```

## Quick start

> Full instructions: [docs/SETUP.md](docs/SETUP.md). Command reference: [docs/USAGE.md](docs/USAGE.md).

```bash
docker start ebo-engine                     # bridge container (see SETUP for building it)
./bridge/mouse-wake                         # wait for video + mic
./voice/mouse-speak "Say hello to everyone" # Mouse answers out loud
./bridge/mouse-roam --seconds 120 --narrate 20 --dock-at-end
```

⚠️ These commands **move a real robot and use its camera and microphone.** Read the safety notes
in [docs/USAGE.md](docs/USAGE.md#safety) first.

## Requirements (summary)

- Enabot **EBO Air 2** with an Enabot account
- Windows 11 + **WSL2** Ubuntu 24.04 (or Linux x86-64), **Docker**
- **Ollama** with `qwen3-vl:4b-instruct` (vision) and `qwen3:8b` (base for the `mouse` personality)
- Python 3.12, `faster-whisper`, `piper-tts`, `ffmpeg`
- Optional: Tailscale for remote access to the debug page
- GPU recommended (a vision decision takes ~0.9 s on a 1280-px frame)

## Not in this repository

Credentials, tokens, device IDs, `options.json`, the `.secrets/` folder, audio recordings,
model weights, logs and robot-probing tools are **intentionally excluded**. Script paths use
`/home/YOUR_USER` as a placeholder. See [SECURITY.md](SECURITY.md).

## Credits

- Robot bridge based on **[Playcolors-co/ha-enabot](https://github.com/Playcolors-co/ha-enabot)**
  (MIT, see `bridge/ebo-patched/LICENSE.upstream-MIT`).
- Vision and language models via **[Ollama](https://ollama.com)** (Qwen3 / Qwen3-VL).
- Speech recognition by **[faster-whisper](https://github.com/SYSTRAN/faster-whisper)**;
  speech synthesis by **[Piper](https://github.com/rhasspy/piper)** (`en_GB-northern_english_male-medium`).
- Developed with help from Claude (Anthropic).

## License

[MIT](LICENSE). Files in `bridge/ebo-patched/` are modified from
[Playcolors-co/ha-enabot](https://github.com/Playcolors-co/ha-enabot), also MIT.

## Project docs

[Setup](docs/SETUP.md) · [Usage](docs/USAGE.md) · [Architecture](docs/ARCHITECTURE.md) ·
[Roadmap & known issues](docs/ROADMAP.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · [Changelog](CHANGELOG.md)
