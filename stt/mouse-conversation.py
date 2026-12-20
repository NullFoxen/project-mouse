from faster_whisper import WhisperModel
from pathlib import Path
from urllib.request import Request, urlopen
import subprocess
import shutil
import json

home = Path.home()
bridge = home / "mouse-bridge"
voice = home / "mouse-voice"

recording = bridge / "data/mouse_live_input.wav"
output = voice / "mouse_reply.wav"

print("Loading Mouse's ears...", flush=True)
whisper = WhisperModel("base.en", device="cpu", compute_type="int8")

history = []

print("\nMouse is ready for conversation!")

while True:
    try:
        command = input("\nENTER to speak, Q to quit: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        break

    if command in ("q", "quit"):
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
        ], cwd=bridge, check=True, timeout=20)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        print("Recording failed:", e)
        continue

    print("Mouse is understanding...", flush=True)

    segments, _ = whisper.transcribe(
        str(recording), language="en", beam_size=5
    )

    heard = " ".join(s.text.strip() for s in segments).strip()
    print("Mouse heard:", heard or "(nothing)")

    if not heard:
        continue

    print("Mouse is thinking...", flush=True)

    messages = history + [{"role": "user", "content": heard}]

    payload = json.dumps({
        "model": "mouse",
        "messages": messages,
        "stream": False,
        "think": False
    }).encode()

    request = Request(
        "http://127.0.0.1:11434/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"}
    )

    try:
        with urlopen(request, timeout=120) as response:
            result = json.load(response)

        reply = result["message"]["content"].strip()
        reply = " ".join(reply.replace("*", "").split())

        if not reply:
            print("Mouse generated no reply.")
            continue

        print("\nMouse:", reply, "\n", flush=True)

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

        print("Speech sent to Mouse!", flush=True)

        history.extend([
            {"role": "user", "content": heard},
            {"role": "assistant", "content": reply}
        ])

        # Keep the most recent six exchanges.
        history = history[-12:]

    except Exception as e:
        print("Conversation error:", e)
        print("Ready to try again.")

print("\nMouse's conversation session ended.")
