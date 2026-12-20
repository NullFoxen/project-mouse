# Architecture

## Overview

```
 ┌───────────────┐   Agora RTC + RTM    ┌──────────────────────────────────────────────┐
 │  EBO Air 2    │◀────(cloud relay)───▶│  ebo-engine container (Docker, amd64)        │
 │  camera, mic, │                      │   ebo_bridge.py   Agora session, commands,   │
 │  speaker,     │                      │                   watchdogs, standby         │
 │  wheels       │                      │   ebo_video.py    FFmpeg encoder → mediamtx  │
 └───────────────┘                      │   mosquitto       MQTT 127.0.0.1:1883        │
                                        │   mediamtx        RTSP :8554/ebo             │
                                        └───────────────┬──────────────────────────────┘
                                                        │ RTSP (video+audio), MQTT via docker exec
             ┌──────────────────────┬───────────────────┼─────────────────────┬──────────────────┐
             ▼                      ▼                   ▼                     ▼                  ▼
     bridge/mouse-roam      bridge/mouse-look    stt/ (listen)          voice/ (speak)    bridge/mouse-debug
     frames → Ollama        mouse-find           ffmpeg → Silero VAD    Ollama "mouse"    read-only web page
     qwen3-vl:4b-instruct   mouse-explore        → faster-whisper       → Piper TTS       (tailnet only)
     → MQTT drive leases                         base.en               → ebo/talk
```

## Components

### Bridge (`ebo-engine`)
Based on the unofficial [ha-enabot](https://github.com/Playcolors-co/ha-enabot) add-on. It logs
in to the Enabot cloud, joins the robot's Agora channel, and:
- re-encodes the robot's video to RTSP (`rtsp://127.0.0.1:8554/ebo`), native 2304×1296 at
  ~25 fps and 6 Mbps in our build;
- exposes the robot's microphone on the same RTSP stream;
- accepts commands on MQTT (`ebo/move/vector`, `ebo/talk`, `ebo/dock`, ...) and publishes
  `ebo/state`;
- enforces a **movement dead-man**: every drive command carries a short `hold`; if no new
  command arrives, the robot stops;
- goes to standby/sleep after a period on the dock.

Waking is done by restarting the bridge **process** inside the running container (`mouse-wake`);
in-process rejoins proved unreliable.

### Vision and movement (`bridge/mouse-roam` and friends)
- A persistent FFmpeg reader keeps only the latest frame in memory (`fps=4`, scaled to 1280 px).
- A persistent MQTT publisher (one long-lived `docker exec`) sends commands without setup cost.
- Each ~1 s cycle asks `qwen3-vl:4b-instruct` about the frame (steering, obstacles, the goal,
  something interesting to say), in parallel where possible.
- **Stuck detection** compares tiny edge-detected thumbnails (32×18) of consecutive frames: if
  the robot is "driving" but the edges barely change, it's stuck. Edge images ignore lighting
  changes such as RGB-lit PCs, which fooled a plain brightness comparison.
- **Obstacle streak:** 3 "blocked" readings in a row → turn; a single reading is ignored.
- **Goal arrival:** 2 "close" readings in a row → arrived.
- Docking uses the robot's built-in `ebo/dock` routine, which finds the charger on its own.

### Speech in (`stt/`)
FFmpeg reads 16 kHz mono audio from RTSP inside the container; Silero VAD finds completed
speech; faster-whisper `base.en` (CPU, int8) transcribes it. `mouse-wake-reply.py` replies only
if the text starts with "Hey Mouse". Capture is time-bounded and child processes are always
cleaned up. `hands_free_stage1/` holds a staged design (with offline tests) for a continuously
listening controller.

### Speech out (`voice/`)
`mouse-talk` sends the text to Ollama model `mouse` (`/api/generate`, `think: false`) and
synthesizes the reply with Piper (`en_GB-northern_english_male-medium`). `mouse-speak` copies the
WAV into the bridge's `/data` and publishes `ebo/talk`.

## Design principles
- **Local first:** no cloud AI; the only cloud dependency is the robot's own relay.
- **Fail safe:** short movement leases; robot stops on script, host or network failure.
- **No firmware changes** and no modification of the robot.
- **Small, reversible changes:** timestamped backups before editing any working script.
- **Privacy:** recordings and credentials never leave the host. Frames are read into memory;
  during `mouse-roam`, the latest decision frame (`debug-live/latest.jpg`) and the vision model's
  text replies (`debug-live/events.jsonl`) are written to disk for the debug page, which is
  served only on localhost / the private tailnet.

## Performance notes (Dec 2026)
| Measure | Value |
|---|---|
| Vision decision, 1280-px frame | ~0.9 s median |
| Vision decision, native frame | ~2.2 s |
| Bridge CPU at native resolution | ~115 % of one core |
| Encoder | 22.5–25 fps at 2304×1296 |
| Built-in dock return | 1–4 minutes depending on room |
