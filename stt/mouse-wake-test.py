from pathlib import Path
from faster_whisper import WhisperModel
import subprocess
import re

home = Path.home()
audio = home / "mouse-stt/mouse_vad_trial.wav"
recorder = home / "mouse-stt/mouse-vad-live-test.py"

print("Mouse wake-word test", flush=True)
print("Say: Hey Mouse, can you hear me?", flush=True)

before = audio.stat().st_mtime_ns if audio.exists() else 0

subprocess.run(
    [str(home / "mouse-stt/.venv/bin/python"), str(recorder)],
    check=True
)

after = audio.stat().st_mtime_ns if audio.exists() else 0
if after == before:
    raise SystemExit("No new speech recording captured.")

model = WhisperModel(
    "base.en",
    device="cpu",
    compute_type="int8"
)

segments, _ = model.transcribe(str(audio))
heard = " ".join(s.text.strip() for s in segments).strip()

print(f"\nMouse heard: {heard}")

if re.match(r"^\s*hey[\s,!?]+mouse\b", heard, re.IGNORECASE):
    print("WAKE WORD DETECTED: Hey Mouse!")
else:
    print("No wake word. Mouse remains quiet.")
