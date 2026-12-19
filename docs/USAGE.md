# Usage

All commands are run on the host from the working folders. Every command that moves Mouse
or uses his camera/microphone affects a **real robot in a real room**.

## Safety

- Stay within sight of the robot (or watch the debug page) during movement tests.
- **Floor only.** Keep him away from stairs and drop-offs: `mouse-roam` is not edge-safe at
  continuous speed, even with `--table`. Clear away loose cords; he can get tangled in them.
- Drive commands are **leases** (`hold` ≈ 1.5 s): if a script dies, the bridge stops the robot
  on its own. If the host or network dies, the robot stops and goes to sleep.
- Don't have the Enabot phone app open while the bridge is connected; the two fight for control.
- Only run one bridge session and one movement script at a time.

## Waking and status

```bash
~/mouse-bridge/mouse-wake            # wake; exits 0 when video + mic are live
~/mouse-bridge/mouse-wake --force    # restart the bridge process even if it looks live
```
Exit codes: `0` live · `1` failed · `2` video live, mic not confirmed.
The bridge publishes robot state (battery, charging, docked, night vision) on the retained
MQTT topic `ebo/state`.

## Talking

```bash
~/mouse-voice/mouse-talk "What's your favorite book?"   # text reply + mouse_reply.wav (no robot)
~/mouse-voice/mouse-speak "Introduce yourself"          # same, then plays it on the robot
python3 ~/mouse-stt/mouse-wake-reply.py                 # one "Hey Mouse ..." listen-and-reply turn
python3 ~/mouse-stt/mouse-conversation.py               # press ENTER, speak 7 s, he replies
```

## Moving: `mouse-roam`

Continuous driving with a ~1 Hz vision loop (decisions on a 1280-px copy of the native frame).

| Option | Meaning |
|---|---|
| `--seconds N` | run time (default 60) |
| `--speed N` | forward stick 20–100 (default 80) |
| `--narrate N` | say what he sees every N seconds (default 25, `0` = off) |
| `--quiet` | print remarks instead of speaking |
| `--goal "text"` | drive toward a described object, e.g. `"large black cello case (not a guitar case)"` |
| `--find-open` | stop once he's clearly in open floor space |
| `--find-dock` | roam until the dock is seen, then send the built-in return-to-dock |
| `--dock-at-end` | when time is up, drive to open floor, then built-in return-to-dock |
| `--table` | add the tabletop surface/edge check (**not** edge-safe at continuous speed) |
| `--start forward\|back\|none` | goal mode: first move off the dock (forward) or away from what he faces (back) |
| `--full-res` / `--low-res` | decide on native / 640-px frames instead of 1280 |

Examples:
```bash
./mouse-roam --seconds 120 --narrate 20 --dock-at-end          # 2-minute tour, then home
./mouse-roam --seconds 90 --goal "wooden bookcase"             # go to the bookcase
./mouse-roam --seconds 60 --find-open --quiet                  # get out of a tight spot
```

Behavior: an obstacle seen 3 cycles in a row → turn; camera view not changing while driving
(edge-image difference < 1.5) → **STUCK** → back up and pivot; goal seen "close" twice in a
row → **ARRIVED**.

## Other tools

```bash
./mouse-look --directions 4            # turn in place, describe each direction
./mouse-find "red mug" "keys"          # search for named objects (--steps, --minutes)
./mouse-explore --steps 6              # older hop-look-decide explorer
./mouse-debug --port 8765              # read-only live page: frame, vision replies, commands
```

## MQTT command reference

Published to the broker **inside** the container (`127.0.0.1:1883`), e.g. through
`docker exec ebo-engine python -c ...` with `paho-mqtt`.

| Topic | Payload | Effect |
|---|---|---|
| `ebo/move/vector` | `{"lx":0,"ly":-80,"rx":0,"ry":0,"hold":1.5}` | drive; `ly` negative = forward, `lx` = pivot |
| `ebo/move/stop` | (any) | stop now |
| `ebo/talk` | `/data/mouse_live.wav` | play a WAV from the bridge's `/data` |
| `ebo/dock` | (any) | built-in return to charger |
| `ebo/night_vision/set` | `Auto` / `Day` / `Night` | camera night mode |
| `ebo/state` | (subscribe, retained JSON) | battery, charging, docked, night_vision |

On carpet, pivots shorter than ~1.5 s barely turn the robot; 1.5 s ≈ 90–120°.

## Shutting down

1. Stop any running scripts.
2. `docker stop ebo-engine`
3. Unload Ollama models (`keep_alive: 0`) if you want the GPU back.
4. Close Docker Desktop if desired. (On WSL, don't run `wsl --shutdown` from inside a session you need.)
