# Contributing

Thanks for helping with Mouse! This project controls a physical robot in a room with people
(and sometimes dogs), so the rules lean toward caution.

## Ground rules
1. **Read [`bridge/AGENTS.md`](bridge/AGENTS.md)** — it applies to humans and AI assistants alike.
2. **Back up before you edit** a working script: `cp script script.bak.$(date +%Y%m%d-%H%M%S)`.
   Never delete `.WORKING` or `.before-*` recovery copies.
3. **Small, testable changes.** Explain the change before making it; ask before big
   architectural changes.
4. **Live tests need the owner's OK:** moving the robot, publishing MQTT, starting the camera or
   microphone, or restarting Docker.
5. **Don't change** the `mouse` Ollama personality or the Piper voice without approval.
6. **No firmware changes**, and don't run the probing/key-extraction tools as routine checks.
7. **Never commit secrets or recordings.** See [SECURITY.md](SECURITY.md).

## Workflow
1. Edit in the working folders (`~/mouse-bridge`, `~/mouse-stt`, `~/mouse-voice`).
2. Test offline first where possible (`python3 -m py_compile`, `bash -n`, the
   `hands_free_stage1/test_*.py` suite). Then do a supervised live test.
3. If you add a new file, add it to the allowlist in `tools/sync.sh`.
4. Run `tools/sync.sh`, review `git diff`, check for secrets, then commit.

## Reporting results
Include what you tested, what you didn't, and the robot's surface (carpet/wood), lighting,
and network. Robot behavior varies a lot between rooms.
