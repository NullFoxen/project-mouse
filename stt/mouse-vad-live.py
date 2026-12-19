from faster_whisper.vad import get_speech_timestamps, VadOptions
from pathlib import Path
import subprocess
import numpy as np
import select
import os
import time
import wave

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

command = [
    "docker", "compose", "exec", "-T", "ebo-engine",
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
