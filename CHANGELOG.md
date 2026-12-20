# Changelog

Dates are when changes were verified on the real robot.

## 2026-12-19
- Code review fixes (offline-tested, not yet live-tested):
  - Ctrl-C during return-to-dock no longer cancels docking; Ctrl-C no longer crashes on exit.
  - `--find-open` stops in place instead of docking after 90 s.
  - No false STUCK reversals after camera stalls or slow vision.
  - Vision answers of `"false"`/`"true"` as text are read correctly (`mouse-explore` could
    previously drive forward toward an obstacle).
  - `tools/sync.sh` always scrubs home paths and runs its privacy check, even if a file is missing.
- Speech-side review fixes (offline-tested, not yet live-tested):
  - In-container FFmpeg readers now have a hard time limit and are stopped when the STT scripts
    finish, so listeners no longer pile up inside `ebo-engine`.
  - `mouse-conversation-live.py` survives a failed turn (stops after 3 failures in a row);
    `mouse-session.py` survives a failed reply.
- Public GitHub repository and documentation.

## 2026-12-15
- Remote wake and 2-minute narrated roam with dock return over public Wi-Fi.

## 2026-12-14
- Native 2304×1296 video at 6 Mbps; book spines readable.
- Vision decisions on a 1280-px copy (~0.9 s) to keep driving smooth.
- Edge-based stuck detection; 3-in-a-row obstacle streak; 2-in-a-row goal arrival.
- `--find-open` requires real movement before declaring success.
- Live debug web page (`mouse-debug`).
- Built-in dock rescued the robot from a wedged spot.

## 2026-12-11
- Login retry for HTTP 429 and `run.sh` fallback fix.
- Cruise mode: longer straight runs on open floor; escape fix; `--dock-at-end`.
- Return-to-dock via the robot's built-in routine.

## 2026-11 (mid/late)
- `mouse-wake` (fresh bridge process), docked standby and sleep verified.
- `mouse-look`, `mouse-find`, `mouse-explore`, first `mouse-roam`.
- Robot confirmed to stop and sleep when the host dies mid-drive.

## 2026-10
- Bridge running in Docker with audio fixes; first live speech through the robot.
- "Hey Mouse" voice reply; hands-free controller design stages 1–4.
