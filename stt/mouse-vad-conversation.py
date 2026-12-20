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


# 2026-12-19 review fix: FFmpeg runs INSIDE ebo-engine; killing the host `docker compose exec` client does not stop it.
# So the in-container reader gets a hard `timeout`, records its PID in a per-run file, and is
# TERMinated through that file on exit (timeout forwards TERM to ffmpeg).
REMOTE_PIDFILE = "/tmp/mouse-stt-%s.pid" % uuid.uuid4().hex
REMOTE_WRAP = ["sh", "-c", 'echo $$ > "$0"; exec timeout -s KILL 30 "$@"', REMOTE_PIDFILE]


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
    "-t", "30", "-f", "s16le", "pipe:1"
]

print("Starting Mouse's microphone...", flush=True)

process = subprocess.Popen(
    command, cwd=bridge,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL
)

pcm = bytearray()
deadline = time.monotonic() + 35
last_check = 0
detected = False

options = VadOptions(
    min_speech_duration_ms=200,
    min_silence_duration_ms=1500,
    speech_pad_ms=150
)

print("Listening! Say a sentence, then stop talking.", flush=True)

try:
    while time.monotonic() < deadline:
        ready, _, _ = select.select(
            [process.stdout], [], [], 0.25
        )

        if ready:
            chunk = os.read(process.stdout.fileno(), 32768)
            if not chunk:
                break
            pcm.extend(chunk)

        duration = len(pcm) / (rate * 2)

        if duration - last_check < 0.5:
            continue

        last_check = duration

        audio = np.frombuffer(
            bytes(pcm), dtype=np.int16
        ).astype(np.float32) / 32768.0

        segments = get_speech_timestamps(
            audio,
            vad_options=options,
            sampling_rate=rate
        )

        for segment in segments:
            if segment["end"] < len(audio) - int(rate * 0.4):
                start = segment["start"] / rate
                end = segment["end"] / rate

                print(f"Speech started: {start:.2f}s")
                print(f"Speech ended:   {end:.2f}s")
                print("Mouse detected that you finished speaking!")

                with wave.open(str(output), "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(rate)
                    start_sample = max(
                        0, segment["start"] - int(0.8 * rate)
                    )
                    end_sample = min(
                        len(pcm) // 2,
                        segment["end"] + int(0.4 * rate)
                    )
                    wav.writeframes(
                        bytes(pcm[start_sample * 2:end_sample * 2])
                    )

                print("Speech sample saved:", output)
                detected = True
                break

        if detected:
            break

finally:
    stop_remote_reader()
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

if not detected:
    print("No completed speech detected during this test.")
