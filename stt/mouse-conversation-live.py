from faster_whisper import WhisperModel
from pathlib import Path
from urllib.request import Request, urlopen
import subprocess
import shutil
import json
import re
import time
import wave

home = Path.home()
bridge = home / "mouse-bridge"
voice = home / "mouse-voice"
stt = home / "mouse-stt"

audio = stt / "mouse_vad_trial.wav"
recorder = stt / "mouse-vad-conversation.py"
output = voice / "mouse_reply.wav"

wake = re.compile(
    r"^\s*hey[\s,!?]+mouse\b[\s,!?]*",
    re.IGNORECASE
)

print("Loading Mouse's ears...")
whisper = WhisperModel(
    "base.en", device="cpu", compute_type="int8"
)

history = []
conversing = False

print("\nMouse is ready. Say 'Hey Mouse'.")

try:
    failures = 0      # 2026-12-19 review fix: one bad turn (Ollama/Piper/MQTT/recorder) no longer ends the session
    while True:
        try:
            print("\nListening...", flush=True)

            before = audio.stat().st_mtime_ns if audio.exists() else 0
            started = time.monotonic()

            subprocess.run(
                [str(stt / ".venv/bin/python"), str(recorder)],
                check=True,
                timeout=60   # recorder needs ~25 s + model load + cleanup
            )
            failures = 0      # recorder worked: the stream is fine

            after = audio.stat().st_mtime_ns if audio.exists() else 0

            if after == before:
                if time.monotonic() - started < 5:
                    print("Audio stream unavailable. Ending test.")
                    break

                if conversing:
                    print("Conversation timed out. Back to wake mode.")
                    conversing = False
                    history = []
                else:
                    print("Waiting for 'Hey Mouse'...")
                continue

            segments, _ = whisper.transcribe(
                str(audio), language="en", beam_size=5
            )

            heard = " ".join(
                s.text.strip() for s in segments
            ).strip()

            print("\nMouse heard:", heard or "(nothing)")

            if not heard:
                continue

            match = wake.match(heard)

            if not conversing:
                if not match:
                    print("Waiting for wake phrase.")
                    continue

                conversing = True
                print("WAKE PHRASE DETECTED!")

            question = heard[match.end():].strip() if match else heard

            if not question:
                question = "I just called your name. Say hello briefly."

            print("Question:", question)
            print("Mouse is thinking...")

            messages = history + [
                {"role": "user", "content": question}
            ]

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

            with urlopen(request, timeout=120) as response:
                result = json.load(response)

            reply = result["message"]["content"].strip()
            reply = " ".join(reply.replace("*", "").split())

            if not reply:
                print("No reply generated.")
                continue

            history = messages + [
                {"role": "assistant", "content": reply}
            ]
            history = history[-12:]

            print("\nMouse:", reply)
            print("Generating Mouse's voice...")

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

            print("Speech sent to Mouse!")

            # Allow playback to finish before opening the microphone.
            with wave.open(str(output), "rb") as wav:
                duration = wav.getnframes() / wav.getframerate()

            time.sleep(duration + 2.0)

            print("Ready for your follow-up question!")

        except (subprocess.SubprocessError, OSError, ValueError, KeyError, wave.Error) as error:
            failures += 1
            print(f"That turn failed ({type(error).__name__}: {error}). "
                  f"{'Stopping after 3 failures in a row.' if failures >= 3 else 'Trying again...'}", flush=True)
            if failures >= 3:
                break
            time.sleep(2)

except KeyboardInterrupt:
    print("\nMouse conversation stopped.")
