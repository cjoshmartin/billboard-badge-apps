"""badge-photo-bridge

  python -m badge_bridge [serve]         run the HTTP API and the background check (what launchd runs)
  python -m badge_bridge check [N]       check up to N more photos now (screen.run), then stop
  python -m badge_bridge status          what /health would say
  python -m badge_bridge token           print the token the badge needs
  python -m badge_bridge render IMAGE OUT.png [--panel b1|84] [--red 0.5] [--label TEXT]
                                         dither a local image, to tune settings (no Immich needed)
"""
import argparse, json, signal, sys

from . import env


def main(argv=None):
    p = argparse.ArgumentParser(prog="badge_bridge", description="Photo frame bridge for the Billboard Badge")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve")
    c = sub.add_parser("check")
    c.add_argument("limit", nargs="?", type=int)
    sub.add_parser("status")
    sub.add_parser("token")
    r = sub.add_parser("render")
    r.add_argument("image")
    r.add_argument("out")
    r.add_argument("--panel", default="b1", choices=("b1", "84"))
    r.add_argument("--red", type=float, default=None)
    r.add_argument("--label", default="")
    r.add_argument("--style", default=None, choices=("guide", "bridge"))
    a = p.parse_args(argv)
    cmd = a.cmd or "serve"

    if cmd == "render":
        from . import frame
        cfg = env.config()
        red = cfg["red"] if a.red is None else a.red
        with open(a.image, "rb") as f:
            fr = frame.render(f.read(), [], a.panel, red, cfg["gray_level"], a.label, a.style or cfg.get("style", "guide"))
        with open(a.out, "wb") as f:
            f.write(fr.png())
        print(f"{a.out}: panel {a.panel}, red {red}, mixed {fr.mixed}")
        return 0

    cfg = env.ensure_config()
    if cmd == "token":
        print(cfg["token"])
        return 0
    if cmd == "check":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            return env.screen.run(limit=a.limit, log=lambda m: print(m, flush=True))
        except (env.core.ImmichError, OSError) as e:
            print(f"Stopped: {e}", flush=True)
            return 1
    from .server import App, log, serve
    if cmd == "status":
        print(json.dumps(App().health(), indent=1))
        return 0
    app, httpd = serve()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log(f"badge-photo-bridge listening on {httpd.server_address[0]}:{httpd.server_address[1]}; "
        f"config {env.core.CONFIG}, state {env.core.STATE}; {app.problem() or 'ready'}")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
