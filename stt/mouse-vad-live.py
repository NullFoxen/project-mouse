from faster_whisper.vad import get_speech_timestamps, VadOptions
from pathlib import Path
import subprocess
import numpy as np
import select
import os
import time
import wave
import uuid

home = Path.home()
bridge = home / "mouse-bridge"
output = home / "mouse-stt/mouse_vad_trial.wav"

rate = 16000
pcm = bytearray()
options = VadOptions(
    min_speech_duration_ms=200,
    min_silence_duration_ms=700,
    speech_pad_ms=150
)


# 2026-12-19 review fix: FFmpeg runs INSIDE ebo-engine; killing the host `docker compose exec` client does not stop it.
# So the in-container reader gets a hard `timeout`, records its PID in a per-run file, and is
# TERMinated through that file on exit (timeout forwards TERM to ffmpeg).
REMOTE_PIDFILE = "/tmp/mouse-stt-%s.pid" % uuid.uuid4().hex
REMOTE_WRAP = ["sh", "-c", 'echo $$ > "$0"; exec timeout -s KILL 28 "$@"', REMOTE_PIDFILE]


def stop_remote_reader():
    try:
        subprocess.run(["docker", "exec", "ebo-engine", "sh", "-c",
                        'p=$(cat "$0" 2>/dev/null) && grep -q timeout /proc/$p/cmdline 2>/dev/null '
                        '&& kill -TERM "$p"; rm -f "$0"', REMOTE_PIDFILE],
                       capture_output=True, timeout=10)
    except Exception:
        pass        # best effort: the in-container timeout ends it anyway

command = [
    "docker", "compose", "exec", "-T", "ebo-engine", *REMOTE_WRAP,
    "ffmpeg", "-hide_banner", "-loglevel", "error",
    "-rtsp_transport", "tcp",
    "-i", "rtsp://127.0.0.1:8554/ebo",
    "-map", "0:a:0", "-vn",
    "-ac", "1", "-ar", str(rate),
    "-t", "18", "-f", "s16le", "pipe:1"
]

print("Starting Mouse's live microphone...", flush=True)

process = subprocess.Popen(
    command, cwd=bridge,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL
)

print("Speak one sentence near Mouse, then be quiet.", flush=True)

deadline = time.monotonic() + 25
last_check = 0
detected = False

try:
    while time.monotonic() < deadline:
        ready, _, _ = select.select([process.stdout], [], [], 0.5)

        if ready:
            chunk = os.read(process.stdout.fileno(), 32768)
            if not chunk:
                break
            pcm.extend(chunk)

        duration = len(pcm) / (rate * 2)

        if duration - last_check >= 0.5:
            last_check = duration
            audio = np.frombuffer(
                bytes(pcm), dtype=np.int16
            ).astype(np.float32) / 32768.0

            segments = get_speech_timestamps(
                audio, vad_options=options,
                sampling_rate=rate
            )

            completed = [
                s for s in segments
                if s["end"] < len(audio) - int(0.3 * rate)
            ]

            if completed:
                s = completed[0]
                print(
                    f"Speech started at {s['start']/rate:.2f}s"
                )
                print(
                    f"Speech ended at {s['end']/rate:.2f}s"
                )
                print("Mouse detected the end of speech!")
                detected = True
                break

        if process.poll() is not None:
            break

except KeyboardInterrupt:
    print("\nListening cancelled.")

finally:
    stop_remote_reader()
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

if pcm:
    with wave.open(str(output), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(pcm))

    print("Recording saved:", output)

if not detected:
    print("No completed speech detected during this test.")
