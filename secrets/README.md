# Secrets (gitignored)

Files here are copied to the badge's `/data/` by `tools/install.py`, and never committed. Only this README and the `*.example.json` files are in git.

| File | What | Made from |
|---|---|---|
| `wlan_credentials.json` | Wi-Fi networks the badge joins | [`wlan_credentials.example.json`](wlan_credentials.example.json) |
| `photos.json` | Photos app: bridge address and token (phase A1) | `photos.example.json` (added in A1) |
