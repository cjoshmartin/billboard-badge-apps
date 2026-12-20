# Secrets (gitignored)

Files here are copied to the badge's `/data/` by `tools/install.py`, and never committed. Only this README and the `*.example.json` files are in git.

| File | What | Made from |
|---|---|---|
| `wlan_credentials.json` | Wi-Fi networks the badge joins | [`wlan_credentials.example.json`](wlan_credentials.example.json) |
| `photos.json` | Photos app: bridge address, token and timing (see [`my_apps/photos/`](../my_apps/photos/README.md)) | [`photos.example.json`](photos.example.json) |
