# Setup

This describes the setup Project Mouse runs on today. It is a hobby/research build, not a
packaged product. Expect to adapt paths and versions.

## 1. Hardware and host

| Item | Used here |
|---|---|
| Robot | Enabot EBO Air 2 (stock firmware, set up in the Enabot phone app first) |
| Host | Windows 11 desktop with WSL2 Ubuntu 24.04 and Docker Desktop |
| GPU | Recommended for Ollama (vision ≈ 0.9 s per decision on 1280-px frames) |
| Network | Robot and host both need internet; they do **not** need to share a network |

## 2. Folder layout

The scripts expect three working folders in your home directory. This repo mirrors them:

| Repo folder | Working folder |
|---|---|
| `bridge/` | `~/mouse-bridge/` |
| `stt/` | `~/mouse-stt/` |
| `voice/` | `~/mouse-voice/` |

Some scripts contain absolute paths shown here as `/home/YOUR_USER/...`. Replace
`YOUR_USER` with your Linux user name (or `sed -i "s#/home/YOUR_USER#$HOME#g"` on a copy).

## 3. Bridge container (`ebo-engine`)

The bridge comes from [Playcolors-co/ha-enabot](https://github.com/Playcolors-co/ha-enabot)
(tested against commit `9310d50`, release 0.26.107).

1. Clone upstream into `~/mouse-bridge/ha-enabot-source` and build its `ebo/` image.
2. Copy our patched files from `bridge/ebo-patched/` over the upstream ones
   (`ebo_bridge.py`, `ebo_video.py`, `ebo_playback.py`, `run.sh`) and rebuild.
   `bridge/ebo-patched/Dockerfile` shows how we layer the patches onto a tested base image.
3. Create the container named **`ebo-engine`** with `~/mouse-bridge/data` mounted at `/data`.
   Ports bind to **127.0.0.1 only** (see `bridge/docker-compose.yml`).
4. Configure your Enabot login in `/data/options.json` (keys such as `email`, `password`,
   `region`, `robot_id`, `standby_after_minutes`, `video_max_height`, `video_bitrate`).
   **Never commit this file.**

Our patches change:
- **Wake / off-dock behavior:** a fresh bridge process reliably brings back video and mic.
- **Login retry:** the cloud often returns HTTP 429 on the first login; the bridge retries.
- **Video:** forces native **2304×1296 at 6 Mbps** (`EBO_VIDEO_MAX_HEIGHT=0`,
  `EBO_VIDEO_BITRATE=6000`) so text is readable. Costs about 1.1 CPU cores.

Check it's working:
```bash
docker logs --tail 50 ebo-engine      # look for "[video] source" lines
ffprobe rtsp://127.0.0.1:8554/ebo     # from inside the container
```

## 4. Ollama models

```bash
ollama pull qwen3-vl:4b-instruct      # vision: steering, obstacles, narration, reading
ollama pull qwen3:8b                  # base for the personality model
ollama create mouse -f Modelfile      # your own personality prompt (not included in this repo)
```

The `mouse` model is a `qwen3:8b` with a system prompt (~4k characters) describing Mouse's
personality. Write your own; keep replies short and speakable.

## 5. Speech

```bash
# speech out (voice/)
python3 -m venv ~/mouse-voice/.venv && ~/mouse-voice/.venv/bin/pip install piper-tts
# download en_GB-northern_english_male-medium.onnx (+ .onnx.json) into ~/mouse-voice/models/

# speech in (stt/)
python3 -m venv ~/mouse-stt/.venv && ~/mouse-stt/.venv/bin/pip install faster-whisper numpy
```
Speech recognition uses faster-whisper `base.en` on CPU (`int8`) with Silero VAD.

## 6. Host Python for the bridge tools

`bridge/mouse-*` use the system `python3` plus `ffmpeg` (frames are read from RTSP; MQTT
commands are sent through a `docker exec` into the container, which has `paho-mqtt`).

## 7. Optional: remote debug page

`bridge/mouse-debug` serves on `127.0.0.1:8765`. To view it from another device, expose it
over **Tailscale only** (`tailscale serve --bg 8765`). Never expose it to the public internet:
it shows the robot's live camera.
