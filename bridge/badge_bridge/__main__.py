"""badge-photo-bridge

  python -m badge_bridge [serve]         run the HTTP API and the background check (what launchd runs)
  python -m badge_bridge check [N]       check up to N more photos now (screen.run), then stop
  python -m badge_bridge status          what /health would say
  python -m badge_bridge token           print the token the badge needs
  python -m badge_bridge rating-key      print the rating page's key (open /rate?key=<it> once on the phone)
  python -m badge_bridge score [N]       measure up to N cleared photos for the quality score now (Q1)
  python -m badge_bridge content [N] [--minutes M]
                                         ask the vision model what is in up to N cleared photos (Q2)
  python -m badge_bridge calibrate [--no-save]
                                         how the scores agree with the ratings, cut-offs, and (with enough
                                         ratings) fit the weights to them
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
    sub.add_parser("rating-key")
    sc = sub.add_parser("score")
    sc.add_argument("limit", nargs="?", type=int)
    co = sub.add_parser("content")
    co.add_argument("limit", nargs="?", type=int)
    co.add_argument("--minutes", type=float, default=60, help="stop after this long (default 60)")
    cal = sub.add_parser("calibrate")
    cal.add_argument("--no-save", action="store_true", help="report only; don't write a fitted model")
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
    if cmd == "rating-key":
        print(cfg["rating_key"])
        return 0
    if cmd == "score":
        from . import scorer
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            return scorer.run(cfg, a.limit, log=lambda m: print(m, flush=True))
        except (env.core.ImmichError, OSError) as e:
            print(f"Stopped: {e}", flush=True)
            return 1
    if cmd == "content":
        from . import content
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            return content.run(cfg, a.limit, a.minutes, log=lambda m: print(m, flush=True))
        except (env.core.ImmichError, OSError) as e:
            print(f"Stopped: {e}", flush=True)
            return 1
    if cmd == "calibrate":
        from . import scoring
        from .photos import Photos
        p = Photos(cfg)
        model, lines = scoring.calibrate(p.book().table(), p.qs.labels(), scoring.load_model(), fit=not a.no_save)
        print("\n".join(lines))
        if not a.no_save and model["kind"] == "fitted":
            scoring.save_model(model)
            print(f"\nSaved the fitted weights to {scoring.model_path()}; scores use them from now on.")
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
