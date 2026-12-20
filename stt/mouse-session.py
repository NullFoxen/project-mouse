from faster_whisper import WhisperModel
from pathlib import Path
import subprocess

home = Path.home()
root = home / "mouse-bridge"
recording = root / "data/mouse_live_input.wav"

print("Loading Mouse's ears...", flush=True)
model = WhisperModel("base.en", device="cpu", compute_type="int8")

while True:
    try:
        command = input("\nENTER to speak, Q to quit: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\nSession ended.")
        break

    if command in ("q", "quit"):
        print("Session ended.")
        break

    print("Recording for 7 seconds. Speak now!", flush=True)

    try:
        subprocess.run([
            "docker", "compose", "exec", "-T", "ebo-engine",
            # # 2026-12-19 review fix: in-container hard limit so the reader never outlives the host timeout (20 s)
            "timeout", "-s", "KILL", "15",
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-rtsp_transport", "tcp",
            "-i", "rtsp://127.0.0.1:8554/ebo",
            "-map", "0:a:0", "-t", "7", "-vn",
            "-ac", "1", "-ar", "16000",
            "-c:a", "pcm_s16le",
            "/data/mouse_live_input.wav"
        ], cwd=root, check=True, timeout=20)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"Recording failed: {error}")
        continue

    print("Mouse is understanding...", flush=True)

    segments, _ = model.transcribe(
        str(recording),
        language="en",
        beam_size=5
    )

    heard = " ".join(s.text.strip() for s in segments).strip()
    print(f"Mouse heard: {heard or '(nothing)'}", flush=True)

    if heard:
        # 2026-12-19 review fix: a failed reply (Ollama/Piper/MQTT) no longer ends the session
        try:
            subprocess.run(
                [str(home / "mouse-voice/mouse-speak"), heard],
                check=True
            )
        except (subprocess.SubprocessError, OSError) as error:
            print(f"Mouse couldn't answer that one ({error}). Try again.")
    else:
        print("No speech detected. Mouse will remain quiet.")
