#!/usr/bin/env bash
# Copy the allow-listed Project Mouse files from the working folders into this repo.
# ALLOWLIST ONLY: anything not named here (secrets, data/, recordings, models,
# frida/, apks/, logs, .bak files) never enters the repo.
set -euo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
B=~/mouse-bridge; S=~/mouse-stt; V=~/mouse-voice
# 2026-12-19 review fix: a missing file used to abort the script (set -e) BEFORE the privacy
# scrub below ran. Now it is reported and skipped, and the scrub/check always run (trap).
cp_to() { local dst="$R/$1"; shift; mkdir -p "$dst"
          for f in "$@"; do if [ -e "$f" ]; then cp -p "$f" "$dst/"; else echo "  (missing, skipped: ${f#"$HOME"/})"; fi; done; }

scrub_and_check() {
    # Public-repo hygiene: replace this machine's home path with a placeholder.
    grep -rlIF "$HOME" "$R"/bridge "$R"/stt "$R"/voice 2>/dev/null | xargs -r sed -i "s#$HOME#/home/YOUR_USER#g"
    # Refuse if anything sensitive-looking slipped in, or the home path survived.
    if find "$R" -path "$R/.git" -prune -o -type f \( -name '*.wav' -o -name '*.onnx' -o -name '*.bak*' \
         -o -name 'options.json' -o -name 'api_token' -o -name '*.apk' -o -name '*.jsonl' \) -print | grep -q .; then
        echo "REFUSING: sensitive file type found in repo"; return 1; fi
    if grep -rqIF "$HOME" "$R" --exclude-dir=.git; then echo "REFUSING: this machine's home path is still present"; return 1; fi
    if grep -rnIoE '/home/[a-z_][a-z0-9_-]*' "$R"/bridge "$R"/stt "$R"/voice | grep -v '/home/YOUR_USER' | grep -q .; then
        echo "REFUSING: a real home path is still present:"
        grep -rnIoE '/home/[a-z_][a-z0-9_-]*' "$R"/bridge "$R"/stt "$R"/voice | grep -v '/home/YOUR_USER' | head -3; return 1; fi
}
trap 'if scrub_and_check; then echo "synced into $R (scrubbed + checked)"; else exit 1; fi' EXIT

# Bridge-side tools (run on the host)
cp_to bridge "$B"/mouse-roam "$B"/mouse-find "$B"/mouse-look "$B"/mouse-explore \
             "$B"/mouse-wake "$B"/mouse-debug "$B"/AGENTS.md \
             "$B"/docker-compose.yml "$B"/docker-compose.override.yml "$B"/docker-compose.rtc-test.yml
# Patched upstream bridge files (Playcolors-co/ha-enabot @ 9310d50, MIT)
cp_to bridge/ebo-patched "$B"/awake-offdock-build/Dockerfile "$B"/awake-offdock-build/ebo_bridge.py \
             "$B"/awake-offdock-build/run.sh "$B"/ha-enabot-source/ebo/ebo_video.py \
             "$B"/ha-enabot-source/ebo/ebo_playback.py "$B"/ha-enabot-source/LICENSE
mv "$R/bridge/ebo-patched/LICENSE" "$R/bridge/ebo-patched/LICENSE.upstream-MIT"

# Speech recognition / conversation
cp_to stt "$S"/mouse-conversation.py "$S"/mouse-conversation-live.py "$S"/mouse-live.py \
          "$S"/mouse-session.py "$S"/mouse-vad-conversation.py "$S"/mouse-vad-live.py \
          "$S"/mouse-vad-live-test.py "$S"/mouse-wake-reply.py "$S"/mouse-wake-test.py
cp_to stt/hands_free_stage1 $(ls "$S"/hands_free_stage1/*.py "$S"/hands_free_stage1/*.md)

# Voice (LLM + Piper TTS)
cp_to voice "$V"/mouse-talk "$V"/mouse-speak


