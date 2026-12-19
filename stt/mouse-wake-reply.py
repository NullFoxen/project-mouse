from faster_whisper import WhisperModel
from pathlib import Path
from urllib.request import Request, urlopen
import subprocess
import shutil
import json
import re

home = Path.home()
bridge = home / "mouse-bridge"
voice = home / "mouse-voice"
stt = home / "mouse-stt"

audio = stt / "mouse_vad_trial.wav"
recorder = stt / "mouse-vad-live-test.py"
output = voice / "mouse_reply.wav"

print("Loading Mouse's ears...", flush=True)
whisper = WhisperModel(
    "base.en", device="cpu", compute_type="int8"
)

print("\nMouse is listening for 'Hey Mouse'...", flush=True)

# Capture one automatically detected sentence.
before = audio.stat().st_mtime_ns if audio.exists() else 0

subprocess.run(
    [str(stt / ".venv/bin/python"), str(recorder)],
    check=True,
    timeout=45
)

after = audio.stat().st_mtime_ns if audio.exists() else 0

if after == before:
    raise SystemExit("No new speech captured. Mouse remains quiet.")

segments, _ = whisper.transcribe(
    str(audio), language="en", beam_size=5
)

heard = " ".join(
    s.text.strip() for s in segments
).strip()

print("\nMouse heard:", heard or "(nothing)", flush=True)

# Respond only when addressed at the beginning.
match = re.match(
    r"^\s*hey[\s,!?]+mouse\b[\s,!?]*",
    heard,
    re.IGNORECASE
)

if not match:
    raise SystemExit("No wake phrase. Mouse remains quiet.")

print("WAKE PHRASE DETECTED!", flush=True)

question = heard[match.end():].strip()

if not question:
    question = "I've just called your name. Acknowledge me briefly."

print("Question:", question, flush=True)
print("Mouse is thinking...", flush=True)

payload = json.dumps({
    "model": "mouse",
    "messages": [
        {"role": "user", "content": question}
    ],
    "stream": False,
    "think": False
}).encode()

request = Request(
    "http://127.0.0.1:11434/api/chat",
    data=payload,
    headers={"Content-Type": "application/json"}
)

with urlopen(request, timeout=120) as response:
    result = json.load(response)

reply = result["message"]["content"].strip()
reply = " ".join(reply.replace("*", "").split())

if not reply:
    raise SystemExit("Mouse generated no reply.")

print("\nMouse:", reply, flush=True)
print("Generating Mouse's voice...", flush=True)

subprocess.run([
    str(voice / ".venv/bin/python"), "-m", "piper",
    "--data-dir", str(voice / "models"),
    "-m", "en_GB-northern_english_male-medium",
    "-f", str(output),
    "--", reply
], check=True)

shutil.copyfile(output, bridge / "data/mouse_live.wav")

subprocess.run([
    "docker", "compose", "exec", "-T",
    "ebo-engine", "python", "-c",
    "import paho.mqtt.publish as mqtt; "
    "mqtt.single('ebo/talk', "
    "payload='/data/mouse_live.wav', "
    "hostname='127.0.0.1', port=1883, qos=1)"
], cwd=bridge, check=True)

print("\nSpeech sent to Mouse!", flush=True)
