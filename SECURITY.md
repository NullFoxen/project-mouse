# Security and privacy

Mouse has a camera and microphone and connects to a cloud account, so this repo is
deliberately limited.

## Never committed
- Enabot account credentials, `options.json`, API tokens, sign/payload keys, Agora tokens
- Robot or device IDs
- The `.secrets/` folder, the bridge `data/` folder, Docker environment values
- Audio recordings (`*.wav`), camera frames, logs and debug event files
- Model weights (`*.onnx`, Ollama models)
- Robot-probing / key-extraction tooling and APKs

`tools/sync.sh` uses an **allowlist** (only named files are copied) and refuses to finish if a
sensitive file type appears. `.gitignore` is a second line of defense.

## Network exposure
- All bridge ports bind to `127.0.0.1`. MQTT is not exposed outside the container.
- The debug page (live camera) may only be shared over a private Tailscale tailnet, never
  the public internet.

## Reporting a problem
If you find a secret or private data in this repository, please **don't open a public issue**.
Contact the maintainer privately through GitHub and the data will be removed and the
credential rotated.
