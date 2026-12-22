"""Q1's rating page: Josh rates photos on his phone, one at a time, as the e-paper shows them.

  GET  /rate?key=<rating_key>     sets a cookie (a year) and goes to /rate; after that the key isn't needed
  GET  /rate                      the page
  GET  /rate/next?exclude=a,b     the next photo to rate: {"id", "rated", "good", "bad", "goal"}
  GET  /rate/frame.png?id=        the photo as the frame renders it (panel 84, the bridge's style)
  GET  /rate/photo.jpg?id=        Immich's small thumbnail, to compare
  POST /rate/label?id=&label=good|bad|skip

The sample covers the whole e-paper score range: the scored photos are split into ten equal-sized bands by
score, and each photo comes from the band with the fewest ratings so far. Every photo is re-checked with Immich
first, like the frame's, so nothing is shown here that the frame wouldn't show.
"""
import hmac, random

from . import scoring

COOKIE = "badge_rate"
BANDS = 10
GOAL = 60
PANEL = "84"


def key_ok(cfg, got):
    want = cfg.get("rating_key") or ""
    return bool(want and got and hmac.compare_digest(got.encode(), want.encode()))


def cookie_key(header):
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return None


def set_cookie(key):
    return f"{COOKIE}={key}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"


def bands(epaper, n=BANDS):
    """{id: band 0..n-1}, equal-sized bands by e-paper score, lowest first."""
    order = sorted(epaper, key=lambda a: (epaper[a], a))
    return {aid: i * n // len(order) for i, aid in enumerate(order)} if order else {}


def sample(epaper, seen, exclude=(), rng=random, n=BANDS):
    """The next photo to rate: from the band with the fewest photos rated or skipped so far (ties at random),
    a random one not yet seen. None when every photo has been seen."""
    band = bands(epaper, n)
    exclude = set(exclude) | set(seen)
    free = {}
    for aid, b in band.items():
        if aid not in exclude:
            free.setdefault(b, []).append(aid)
    if not free:
        return None
    done = [0] * n
    for aid in seen:
        if aid in band:
            done[band[aid]] += 1
    least = min(done[b] for b in free)
    b = rng.choice(sorted(b for b in free if done[b] == least))
    return rng.choice(sorted(free[b]))


class Rater:
    def __init__(self, app):
        self.app = app

    @property
    def photos(self):
        return self.app.photos

    def counts(self):
        labels = self.photos.qs.labels()
        good = sum(labels.values())
        return {"rated": len(labels), "good": good, "bad": len(labels) - good, "goal": GOAL}

    def next(self, exclude=()):
        """The next photo to rate that may be shown now, or None."""
        epaper = {aid: s[0] for aid, s in self.photos.book().scores().items()}
        pool = {r[0] for r in self.photos.st.db.execute(
            "SELECT id FROM checked c WHERE ok=1 AND version=? AND NOT EXISTS "
            "(SELECT 1 FROM blocked b WHERE b.id=c.id)", (self.photos.version,))}
        epaper = {a: s for a, s in epaper.items() if a in pool}
        seen = set(self.photos.qs.labels(with_skips=True))
        exclude = set(exclude)
        for _ in range(8):
            aid = sample(epaper, seen, exclude)
            if aid is None:
                return None
            if self.photos.preview_photo(aid):
                return aid
            exclude.add(aid)                    # may not be shown now: try another
        return None

    def frame_png(self, aid):
        photo = self.photos.preview_photo(aid)
        return photo and self.photos.frame(photo, PANEL).png()

    def thumb(self, aid):
        if not self.photos.preview_photo(aid):
            return None
        return self.photos.immich().call("GET", f"/assets/{aid}/thumbnail?size=thumbnail", raw=True)

    def label(self, aid, label):
        if not self.photos.cleared_row(aid):
            raise ValueError("that photo isn't cleared")
        self.photos.qs.put_label(aid, label)
        return self.counts()


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<title>Rate photos</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body { margin: 0; background: #16171a; color: #e8e8e8; font: 16px/1.35 -apple-system, system-ui, sans-serif;
         min-height: 100dvh; display: flex; flex-direction: column; }
  header { padding: 10px 14px 6px; display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
  header b { font-size: 17px; }
  #count { color: #a8a8a8; font-variant-numeric: tabular-nums; white-space: nowrap; }
  #bar { height: 3px; background: #2a2b30; margin: 0 14px; border-radius: 2px; overflow: hidden; }
  #bar i { display: block; height: 100%; width: 0; background: #6fbf73; transition: width .2s; }
  main { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 10px; }
  #frame { width: 100%; max-width: 960px; aspect-ratio: 960 / 672; background: #fff; border-radius: 4px;
           position: relative; overflow: hidden; box-shadow: 0 2px 16px #0008; }
  #frame img { width: 100%; height: 100%; display: block; image-rendering: auto; }
  #frame #thumb { position: absolute; right: 8px; bottom: 8px; width: 40%; height: auto; border: 2px solid #fff; border-radius: 3px;
           display: none; box-shadow: 0 2px 10px #000a; }
  #msg { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; color: #555;
         text-align: center; padding: 20px; }
  .tools { display: flex; gap: 18px; margin-top: 10px; }
  .tools button { background: none; border: 0; color: #9aa; font: inherit; padding: 8px 4px; }
  nav { display: grid; grid-template-columns: 1fr 0.7fr 1fr; gap: 10px;
        padding: 10px 12px calc(12px + env(safe-area-inset-bottom)); }
  nav button { min-height: 92px; border: 0; border-radius: 16px; font-family: inherit; font-weight: 600;
               font-size: 20px; line-height: 1; color: #fff;
               display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px;
               touch-action: manipulation; }
  nav button span { font-size: 34px; }
  #bad { background: #8b2e2e; } #skip { background: #3a3b41; font-size: 17px; } #good { background: #2f6f3a; }
  nav button:active { filter: brightness(1.25); transform: scale(.98); }
  nav button:disabled { opacity: .4; }
</style></head>
<body>
<header><b>Good on the frame?</b><span id="count"></span></header>
<div id="bar"><i></i></div>
<main>
  <div id="frame"><div id="msg">Loading…</div><img id="img" alt=""><img id="thumb" alt=""></div>
  <div class="tools"><button id="undo">↶ Back</button><button id="orig">Show the photo</button></div>
</main>
<nav>
  <button id="bad"><span>👎</span>Bad</button>
  <button id="skip">Skip</button>
  <button id="good"><span>👍</span>Good</button>
</nav>
<script>
const $ = id => document.getElementById(id);
let queue = [], cur = null, back = [], filling = false, done = false;
function counts(c) {
  $("count").textContent = `${c.rated}/${c.goal} · ${c.good} 👍 ${c.bad} 👎`;
  $("bar").firstChild.style.width = Math.min(100, 100 * c.rated / c.goal) + "%";
}
async function fill() {
  if (filling || done) return;
  filling = true;
  try {
    while (queue.length < 3) {
      const ex = [cur && cur.id, ...queue.map(q => q.id), ...back.map(q => q.id)].filter(Boolean).join(",");
      const r = await fetch("/rate/next?exclude=" + encodeURIComponent(ex));
      if (!r.ok) throw new Error(await r.text());
      const j = await r.json();
      counts(j);
      if (!j.id) { done = true; break; }
      j.img = new Image(); j.img.src = "/rate/frame.png?id=" + j.id;
      queue.push(j);
      if (!cur) show();
    }
  } catch (e) { if (!cur) $("msg").textContent = "Couldn't load a photo: " + e.message; }
  filling = false;
  if (!cur) show();
}
function show() {
  cur = queue.shift() || null;
  $("thumb").style.display = "none"; $("thumb").removeAttribute("src");
  $("orig").textContent = "Show the photo";
  for (const b of ["bad", "skip", "good"]) $(b).disabled = !cur;
  $("undo").disabled = !back.length;
  if (!cur) { $("img").removeAttribute("src"); $("msg").textContent = done ? "That's every photo. Thank you!" : "Loading…"; return; }
  $("msg").textContent = "";
  $("img").src = cur.img.src;
  fill();
}
async function rate(label) {
  if (!cur) return;
  const it = cur;
  back.push(it); if (back.length > 20) back.shift();
  show();
  try {
    const r = await fetch(`/rate/label?id=${it.id}&label=${label}`, {method: "POST"});
    if (r.ok) counts(await r.json());
  } catch (e) {}
}
$("good").onclick = () => rate("good");
$("bad").onclick = () => rate("bad");
$("skip").onclick = () => rate("skip");
$("undo").onclick = () => { if (!back.length) return; if (cur) queue.unshift(cur); queue.unshift(back.pop()); show(); };
$("orig").onclick = () => {
  const t = $("thumb");
  if (t.style.display === "block") { t.style.display = "none"; $("orig").textContent = "Show the photo"; return; }
  if (!cur) return;
  t.src = "/rate/photo.jpg?id=" + cur.id; t.style.display = "block"; $("orig").textContent = "Hide the photo";
};
document.addEventListener("keydown", e => {
  if (e.key === "ArrowRight") rate("good"); else if (e.key === "ArrowLeft") rate("bad");
  else if (e.key === "ArrowDown" || e.key === " ") rate("skip"); else if (e.key === "Backspace") $("undo").click();
});
fill();
</script>
</body></html>
"""

LOCKED = """<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rate photos</title><body style="font:17px -apple-system,system-ui,sans-serif;padding:24px">
<p>Open the rating link with its key once (<code>/rate?key=…</code>); this phone remembers it after that.</p>"""
