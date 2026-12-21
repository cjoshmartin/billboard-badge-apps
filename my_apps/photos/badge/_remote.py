"""Remote settings and updates through a file on GitHub (O1, D-22 to D-27).

Ported from the calendar badge's cal/remote.py (its phase C1). Josh edits
`remote/badge.json` on `main` from the GitHub app. The Photos app reads it
right after Wi-Fi and the clock (one small verified TLS GET), on every
`check_every`-th wake and on every button wake, so a change lands within a
few hours, or at once with a press of User B. Nothing here ever fails a wake.

    {"v": 1, "interval_s": 3600, "awake_s": 60, "led_brightness": 8,
     "low_battery": 10, "status_label": true, "check_every": 3,
     "refresh": 2, "firmware": "badge-2"}

Every key but "v" is optional. **A key that's there wins over the badge's own
setting (/data/photos.json); take it out and the badge's own setting is
back.** Unknown keys are ignored; a bad value is ignored (as if the key weren't
there) with a note in the log; a file that's missing, unreachable or not v1
changes nothing (the last good one stays in force). Secrets never go in it:
it's public, and the Wi-Fi, bridge URL and token are only read from the
badge's own files.

  interval_s      the timer wake, 300..86400 s
  awake_s         the awake window after a button wake, 10..600 s
  led_brightness  the LED bar's brightness, 0..64 (8 = as built; 0 = never lit)
  low_battery     the "Charge me" level, 5..50 %. Read before Wi-Fi, so it
                  takes effect from the wake after the one that fetched it
  status_label    true/false: the "87% · next 3:05 PM" label (S1)
  check_every     read this file on every Nth timer wake, 1..24 (button wakes
                  always read it)
  refresh         any number or short text; a new value forces one clean
                  redraw (the panel goes white, then the picture comes back)
  firmware        a tag or commit sha with a build on the badge-builds branch
                  (.github/workflows/badge-build.yml). Installed when it differs
                  from /version.json; see /fwguard.py for the swap and rollback

Files: /data/remote.json (the last good overrides), /data/remote_state.json
(the refresh value seen, the last firmware failure, the last result logged),
/version.json (what's installed), /upd/ (fwguard.py), /data/certs/ (the
pinned roots for raw.githubusercontent.com).
"""

import json
import os

import fwguard

REPO = "cjoshmartin/billboard-badge-apps"
HOST = "raw.githubusercontent.com"
BRANCH = "main"
FILE = "remote/badge.json"
BUILDS = "badge-builds"  # the branch the build workflow writes builds/<ref>/ to
CACHE_PATH = "/data/remote.json"
STATE_PATH = "/data/remote_state.json"
VERSION_PATH = "/version.json"
CERT_DIR = "/data/certs/"
CA_FILES = ("isrg_x1.der", "digicert_g2.der", "usertrust_rsa.der")
TIMEOUT_S = 15
MAX_FILE = 4096
MAX_MANIFEST = 32 * 1024
FILE_VERSION = 1
NONCE_MAX = 40
REF_MAX = 64
FW_RETRY_S = 24 * 3600  # a failed install is tried again after this (or on a button wake)
FW_MIN_PCT = 20  # on battery, don't start an install below this
FREE_MARGIN = 64 * 1024

# The settings the file may override: (key, low, high); status_label is a bool
INT_KEYS = (
    ("interval_s", 300, 86400),
    ("awake_s", 10, 600),
    ("led_brightness", 0, 64),
    ("low_battery", 5, 50),
    ("check_every", 1, 24),
)
BOOL_KEYS = ("status_label",)
SETTINGS = tuple(k for k, _, _ in INT_KEYS) + BOOL_KEYS
KEYS = ("v",) + SETTINGS + ("refresh", "firmware")
# The badge's own settings the file may never touch (also not under another name)
LOCAL_ONLY = ("url", "token", "badge", "gray", "stay_awake", "timeout_s", "remote_branch", "remote_off")

# Wakes that count towards check_every; every other wake (a person caused it)
# reads the file
COUNTED_WAKES = ("timer", "a")


class RemoteError(Exception):
    pass


class FwError(Exception):
    pass


# ---------------------------------------------------------------- validation (pure)


def valid_ref(v):
    """A tag or sha: letters, digits, . _ - /, no '..', <= 64 chars."""
    if not isinstance(v, str) or not 1 <= len(v) <= REF_MAX or ".." in v or v[0] in "/-":
        return False
    for ch in v:
        if not (ch.isalpha() or ch.isdigit() or ch in "._-/") or ord(ch) > 127:
            return False
    return True


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def parse_doc(doc):
    """The remote file's JSON -> (overrides, notes), or (None, notes) if the
    whole file is to be ignored. Overrides use /data/photos.json's names,
    plus refresh and firmware."""
    if not isinstance(doc, dict):
        return None, ["not a JSON object: ignored"]
    if not _is_int(doc.get("v")) or doc.get("v") != FILE_VERSION:
        return None, ["v is %r, not %d: ignored" % (doc.get("v"), FILE_VERSION)]
    ov, notes = {}, []
    for k in doc:
        if k not in KEYS:
            notes.append("unknown key %r ignored" % (k,))
    for k, lo, hi in INT_KEYS:
        if k in doc:
            x = doc[k]
            if _is_int(x) and lo <= x <= hi:
                ov[k] = x
            else:
                notes.append("%s %r ignored: a whole number %d..%d" % (k, x, lo, hi))
    for k in BOOL_KEYS:
        if k in doc:
            if isinstance(doc[k], bool):
                ov[k] = doc[k]
            else:
                notes.append("%s %r ignored: true or false" % (k, doc[k]))
    if "refresh" in doc:
        r = doc["refresh"]
        if (_is_int(r) or isinstance(r, str)) and 0 < len(str(r)) <= NONCE_MAX:
            ov["refresh"] = str(r)
        else:
            notes.append("refresh %r ignored: a number or short text" % (r,))
    if "firmware" in doc:
        f = doc["firmware"].strip() if isinstance(doc["firmware"], str) else None
        if f and valid_ref(f):
            ov["firmware"] = f
        else:
            notes.append("firmware %r ignored: a tag or commit sha" % (doc["firmware"],))
    return ov, notes


def effective(local, ov):
    """The settings this wake uses: the badge's own (`local`, from
    /data/photos.json and the app's defaults) with the remote overrides on
    top. A copy; `local` isn't changed and nothing is saved."""
    cfg = dict(local)
    for k in SETTINGS:
        if ov and k in ov:
            cfg[k] = ov[k]
    return cfg


def changes(old, new):
    """[(key, old value, new value)] between two override dicts."""
    old, new = old or {}, new or {}
    out = []
    for k in sorted(set(old) | set(new)):
        if old.get(k) != new.get(k):
            out.append((k, old.get(k), new.get(k)))
    return out


def check_due(wake, since, every):
    """Read the remote file on this wake? `since`: wakes since the last read.
    Button wakes, resets and launches always read it; timer wakes (and User A
    while awake) on every `every`-th."""
    if wake not in COUNTED_WAKES:
        return True
    try:
        every = max(1, int(every))
    except (TypeError, ValueError):
        every = 1
    return since + 1 >= every


def matches(ref, inst):
    """Does the firmware line name what's installed (/version.json)?"""
    if not ref or not isinstance(inst, dict):
        return False
    if ref == inst.get("ref"):
        return True
    commit = inst.get("commit") or ""
    r = ref.lower()
    return len(r) >= 7 and all(c in "0123456789abcdef" for c in r) and commit.startswith(r) \
        and not inst.get("dirty")


def update_wanted(ov, inst, last, st, now, button=False, bat=None, pending=None):
    """(ref or None, why): should this wake install a firmware build?"""
    ref = (ov or {}).get("firmware")
    if not ref:
        return None, "no firmware line"
    if matches(ref, inst):
        return None, "current"
    if pending:
        return None, "an update is still in its trial (%s)" % pending
    if isinstance(last, dict) and last.get("result") == "rolled_back" and last.get("ref") == ref:
        return None, "rolled back: change the firmware line to try again"
    f = (st or {}).get("fw_fail")
    if isinstance(f, dict) and f.get("ref") == ref and now - (f.get("at") or 0) < FW_RETRY_S and not button:
        return None, "failed %s ago, retry later" % _ago(now - (f.get("at") or 0))
    if bat and not bat.get("usb") and bat.get("pct") is not None and bat["pct"] < FW_MIN_PCT:
        return None, "battery under %d%%" % FW_MIN_PCT
    return ref, "update"


def _ago(s):
    return "%dh" % (s // 3600) if s >= 3600 else "%dm" % (s // 60)


def check_manifest(doc, ref):
    """A build's manifest.json -> (files, units, total bytes). Raises FwError.
    files: [(path, size, sha256 hex)] in bundle order."""
    if not isinstance(doc, dict) or doc.get("v") != 1:
        raise FwError("manifest: not v1")
    if doc.get("ref") != ref:
        raise FwError("manifest: for %r, not %r" % (doc.get("ref"), ref))
    files = doc.get("files")
    if not isinstance(files, list) or not files:
        raise FwError("manifest: no files")
    out, seen, units, total = [], set(), [], 0
    for f in files:
        if not isinstance(f, dict):
            raise FwError("manifest: bad entry")
        path, size, h = f.get("path"), f.get("size"), f.get("sha256")
        u = fwguard.unit_of(path)
        if u is None:
            raise FwError("manifest: %r isn't something an update may replace" % (path,))
        if path in seen:
            raise FwError("manifest: %r twice" % path)
        if not _is_int(size) or size < 0:
            raise FwError("manifest: bad size for %r" % path)
        if not isinstance(h, str) or len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
            raise FwError("manifest: bad sha256 for %r" % path)
        seen.add(path)
        if u not in units:
            units.append(u)
        total += size
        out.append((path, size, h))
    for need in ("/boot.py", "/main.py", VERSION_PATH, "/apps/photos.py", "/apps/_remote.py"):
        if need not in seen:
            raise FwError("manifest: %s missing" % need)
    b = doc.get("bundle")
    if not isinstance(b, dict) or b.get("size") != total:
        raise FwError("manifest: the bundle size doesn't match the files")
    return out, units, total


def check_boot(text):
    """A new boot.py must start with fwguard's block, or a broken one could
    leave the badge awake at the REPL with no rollback."""
    if not text.startswith(fwguard.GUARD_BLOCK):
        raise FwError("boot.py doesn't start with the update guard")


def check_compiles(name, text):
    try:
        compile(text, name, "exec")
    except SyntaxError as e:
        raise FwError("%s doesn't compile: %r" % (name, e))
    except NameError:  # a build without compile(): skip the check
        pass


# ---------------------------------------------------------------- files


def _read_json(path):
    return fwguard.read_json(path)


def _write_json(path, doc):
    fwguard.write_json(path, doc)


def load_cache():
    d = _read_json(CACHE_PATH)
    return d.get("ov") if isinstance(d, dict) and isinstance(d.get("ov"), dict) else {}


def load_state():
    d = _read_json(STATE_PATH)
    return d if isinstance(d, dict) else {"v": 1}


def save_state(st):
    st["v"] = 1
    _write_json(STATE_PATH, st)


def installed():
    d = _read_json(VERSION_PATH)
    return d if isinstance(d, dict) else None


def installed_ref():
    return (installed() or {}).get("ref")


# ---------------------------------------------------------------- the clock (TLS needs the date)

NTP_SERVERS = ("pool.ntp.org", "time.google.com", "time.cloudflare.com")
NTP_TIMEOUT_S = 2
_NTP_DELTA = 2208988800  # 1900-01-01 -> 1970-01-01
MIN_UNIX = 1767225600  # 2026-01-01: an NTP answer before this is wrong


def ntp_parse(data):
    """An SNTP reply -> Unix seconds (int), or raise OSError."""
    if len(data) < 48:
        raise OSError("short NTP reply")
    mode = data[0] & 7
    stratum = data[1]
    if mode != 4 or not 1 <= stratum <= 15:
        raise OSError("bad NTP reply (mode %d, stratum %d)" % (mode, stratum))
    secs = int.from_bytes(data[40:44], "big")
    if not secs:
        raise OSError("NTP reply without a time")
    t = secs - _NTP_DELTA
    if t < MIN_UNIX:
        raise OSError("NTP time before 2026")
    return t


def ntp_time(servers=NTP_SERVERS, timeout_s=NTP_TIMEOUT_S):
    """Unix seconds (UTC) from the first server that answers. Raises OSError."""
    import socket

    last = None
    for host in servers:
        try:
            addr = socket.getaddrinfo(host, 123)[0][-1]
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.settimeout(timeout_s)
                pkt = bytearray(48)
                pkt[0] = 0x23  # LI 0, version 4, mode 3 (client)
                s.sendto(pkt, addr)
                return ntp_parse(s.recv(48))
            finally:
                s.close()
        except Exception as e:
            last = e
    raise OSError("NTP: %r" % (last,))


def utc_tuple(unix):
    """Unix seconds -> (y, m, d, hh, mm, ss) in UTC (pure: no epoch assumptions)."""
    days, rem = divmod(int(unix), 86400)
    hh, rem = divmod(rem, 3600)
    mm, ss = divmod(rem, 60)
    # Howard Hinnant's civil_from_days
    z = days + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    return (y + (m <= 2), m, d, hh, mm, ss)


CLOCK_MAX_AGE_S = 6 * 3600  # without a bridge (away from home) the RTC drifts: NTP after this


def clock_needs_ntp(clock_ok, now, clock_at):
    """Before the TLS fetch: ask NTP when the RTC was never set (after a power
    loss or RESET) or nothing set it for CLOCK_MAX_AGE_S (the bridge sets it
    on every frame; away from home there's no bridge)."""
    if not clock_ok:
        return True
    return clock_at is None or not 0 <= now - clock_at <= CLOCK_MAX_AGE_S


# ---------------------------------------------------------------- HTTPS with pinned roots

_cas = None
_good = 0  # the root that worked last (try it first)


def _load_cas():
    global _cas
    if _cas is None:
        out = []
        for n in CA_FILES:
            try:
                with open(fwguard.p(CERT_DIR + n), "rb") as f:
                    out.append(f.read())
            except OSError:
                pass
        if not out:
            raise RemoteError("no root certificates in " + CERT_DIR)
        _cas = out
    return _cas


def _is_cert_error(e):
    s = repr(e).lower()
    return "certificate" in s or "verify" in s or "x509" in s


class Response:
    """An open HTTP/1.0 reply: status, headers, then read(n) from the body."""

    def __init__(self, sock, mp):
        self.sock = sock
        self._rd = sock.read if mp else sock.recv
        self.buf = b""
        self.status = 0
        self.headers = {}
        self.length = None
        self.left = None

    def _more(self, n=2048):
        return self._rd(n) or b""

    def head(self):
        while b"\r\n\r\n" not in self.buf:
            b = self._more(1024)
            if not b:
                raise RemoteError("no HTTP header")
            self.buf += b
            if len(self.buf) > 16384:
                raise RemoteError("HTTP header too big")
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        lines = head.split(b"\r\n")
        parts = lines[0].split(b" ")
        if len(parts) < 2 or not parts[0].startswith(b"HTTP/"):
            raise RemoteError("not an HTTP reply")
        self.status = int(parts[1])
        for ln in lines[1:]:
            k, _, v = ln.partition(b":")
            self.headers[k.strip().lower().decode()] = v.strip().decode()
        if self.headers.get("transfer-encoding", "").lower() == "chunked":
            raise RemoteError("chunked reply")
        if "content-length" in self.headers:
            self.length = int(self.headers["content-length"])
        self.left = self.length
        return self

    def read(self, n):
        """Up to n body bytes; b"" at the end."""
        if self.left is not None:
            n = min(n, self.left)
            if n <= 0:
                return b""
        if not self.buf:
            self.buf = self._more(max(n, 512))
        out, self.buf = self.buf[:n], self.buf[n:]
        if self.left is not None:
            self.left -= len(out)
        return out

    def read_all(self, cap):
        parts, size = [], 0
        while True:
            b = self.read(2048)
            if not b:
                break
            size += len(b)
            if size > cap:
                raise RemoteError("reply over %d bytes" % cap)
            parts.append(b)
        if self.length is not None and size < self.length:
            raise RemoteError("reply cut short")
        return b"".join(parts)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def _open(path, ca):
    import socket
    import ssl
    import sys

    mp = sys.implementation.name == "micropython"
    ai = socket.getaddrinfo(HOST, 443, 0, socket.SOCK_STREAM)[0]
    s = socket.socket(ai[0], ai[1], ai[2])
    try:
        s.settimeout(TIMEOUT_S)
        s.connect(ai[-1])
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if mp:
            ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=ca)  # the pinned root, nothing else trusted
        s = ctx.wrap_socket(s, server_hostname=HOST)
        req = ("GET %s HTTP/1.0\r\nHost: %s\r\nUser-Agent: billboard-badge/1.0\r\n"
               "Connection: close\r\n\r\n" % (path, HOST)).encode()
        if mp:
            s.write(req)
        else:
            s.sendall(req)
        return Response(s, mp).head()
    except BaseException:
        try:
            s.close()
        except Exception:
            pass
        raise


def get(path):
    """GET https://raw.githubusercontent.com<path> -> open Response (status
    read). Tries the pinned roots, the last good one first. Close it."""
    global _good
    cas = _load_cas()
    order = [_good] + [i for i in range(len(cas)) if i != _good]
    err = None
    for i in order:
        try:
            r = _open(path, cas[i])
            _good = i
            return r
        except Exception as e:
            if not _is_cert_error(e):
                raise RemoteError("%s: %r" % (HOST, e))
            err = e
    raise RemoteError("TLS: %s's certificate didn't verify with any pinned root (%r)" % (HOST, err))


def get_bytes(path, cap):
    r = get(path)
    try:
        return r.status, (r.read_all(cap) if r.status == 200 else b"")
    finally:
        r.close()


# ---------------------------------------------------------------- the wake


def file_path(branch=None):
    return "/%s/refs/heads/%s/%s" % (REPO, branch or BRANCH, FILE)


def build_path(ref, name):
    return "/%s/refs/heads/%s/builds/%s/%s" % (REPO, BUILDS, ref, name)


def _ticks():
    try:
        import time

        return time.ticks_ms()
    except AttributeError:
        import time

        return int(time.monotonic() * 1000)


def _ticks_diff(a, b):
    try:
        import time

        return time.ticks_diff(a, b)
    except AttributeError:
        return a - b


def check(settings=None, getter=None):
    """The wake's fetch of the remote file. Never raises.

    -> {"did": "same" | "changed" | "missing" | "http_N" | "bad_json" |
        "ignored" | "failed" | "off", "ms", "ov": the overrides in force,
        "notes": [what to log]}"""
    t0 = _ticks()
    settings = settings or {}
    res = {"did": "-", "ms": 0, "ov": None, "notes": []}
    notes = res["notes"]
    try:
        if settings.get("remote_off"):
            res["did"] = "off"
        else:
            status, body = (getter or get_bytes)(file_path(settings.get("remote_branch")), MAX_FILE)
            if status == 404:
                res["did"] = "missing"
            elif status != 200:
                res["did"] = "http_%d" % status
            else:
                try:
                    doc = json.loads(body)
                except ValueError:
                    doc = None
                    res["did"] = "bad_json"
                if res["did"] == "-":
                    ov, n = parse_doc(doc)
                    notes.extend(n)
                    if ov is None:
                        res["did"] = "ignored"
                    else:
                        old = load_cache()
                        ch = changes(old, ov)
                        for k, a, b in ch:
                            notes.append("%s %r->%r" % (k, a, b))
                        if ch or not _read_json(CACHE_PATH):
                            _write_json(CACHE_PATH, {"v": 1, "ov": ov})
                        res["did"] = "changed" if ch else "same"
    except Exception as e:  # network, TLS, memory: never the wake's problem
        res["did"] = "failed"
        notes.append("fetch: %r" % (e,))
    try:
        res["ov"] = load_cache()
    except Exception:
        res["ov"] = {}
    res["ms"] = _ticks_diff(_ticks(), t0)
    return res


def refresh_due(ov=None):
    """A refresh value the badge hasn't acted on yet: one clean redraw."""
    ov = load_cache() if ov is None else ov
    r = ov.get("refresh")
    return r is not None and r != load_state().get("refresh_seen")


def mark_refreshed(ov=None):
    ov = load_cache() if ov is None else ov
    st = load_state()
    if ov.get("refresh") is not None and st.get("refresh_seen") != ov["refresh"]:
        st["refresh_seen"] = ov["refresh"]
        save_state(st)
        return True
    return False


def report_last():
    """fwguard's last result (installed, ok, rolled back) as a note, once.
    -> (last doc or None, note or None)."""
    last = fwguard.read_json(fwguard.LAST)
    if not isinstance(last, dict):
        return None, None
    key = "%s:%s" % (last.get("result"), last.get("ref"))
    st = load_state()
    if st.get("reported") == key:
        return last, None
    st["reported"] = key
    save_state(st)
    note = "fw %s %s (was %s)" % (last.get("result") or "?", last.get("ref"),
                                  (last.get("from") or {}).get("ref"))
    return last, note


def firmware_step(ov, now, button=False, bat=None, feed=None, carry=None, getter=None, opener=None):
    """Decide, and stage a build if one is wanted.
    -> (staged ref or None, why, [notes]). Staged: the caller resets, and
    fwguard swaps it in on the way up."""
    notes = []
    last, note = report_last()
    if note:
        notes.append(note)
    inst = installed()
    st = load_state()
    ref, why = update_wanted(ov, inst, last, st, now, button, bat, fwguard.pending())
    if ref is None:
        if why not in ("no firmware line", "current"):
            notes.append("fw not installing %s: %s" % ((ov or {}).get("firmware"), why))
        return None, why, notes
    try:
        stage(ref, inst, feed=feed, carry=carry, getter=getter, opener=opener)
    except Exception as e:
        st = load_state()
        st["fw_fail"] = {"ref": ref, "at": now, "why": repr(e)[:120]}
        save_state(st)
        notes.append("fw %s not installed: %r" % (ref, e))
        try:
            fwguard.rmtree(fwguard.NEW)
        except Exception:
            pass
        return None, "failed", notes
    st = load_state()
    st.pop("fw_fail", None)
    save_state(st)
    notes.append("fw %s staged: restarting" % ref)
    return ref, "staged", notes


def _free_bytes():
    try:
        s = os.statvfs("/")
        return s[0] * s[4]
    except Exception:
        return None


def stage(ref, inst, feed=None, carry=None, getter=None, opener=None):
    """Download the build for `ref` into /upd/new/, check every file, then
    write fwguard's journal ("staged"). Raises FwError/RemoteError; on any
    failure nothing live has changed."""
    import binascii
    import hashlib

    feed = feed or (lambda: None)
    if fwguard.pending():
        raise FwError("an update is already pending")
    for d in (fwguard.NEW, fwguard.PREV, fwguard.BAD):  # PREV: the version before this one
        fwguard.rmtree(d)
    status, body = (getter or get_bytes)(build_path(ref, "manifest.json"), MAX_MANIFEST)
    if status == 404:
        raise FwError("no build for %r (did the badge-build workflow finish?)" % ref)
    if status != 200:
        raise FwError("manifest: HTTP %d" % status)
    try:
        man = json.loads(body)
    except ValueError:
        raise FwError("manifest: not JSON")
    body = None
    files, units, total = check_manifest(man, ref)
    free = _free_bytes()
    if free is not None and free < total + FREE_MARGIN:
        raise FwError("not enough flash: %d bytes free, the build needs %d" % (free, total + FREE_MARGIN))
    feed()
    r = (opener or get)(build_path(ref, "bundle.bin"))
    try:
        if r.status != 200:
            raise FwError("bundle: HTTP %d" % r.status)
        if r.length is not None and r.length != total:
            raise FwError("bundle: %d bytes, the manifest says %d" % (r.length, total))
        whole = hashlib.sha256()
        n = 0
        for path, size, want in files:
            dest = fwguard.NEW + path
            fwguard.makedirs(dest[:dest.rfind("/")])
            h = hashlib.sha256()
            left = size
            with open(fwguard.p(dest), "wb") as f:
                while left:
                    b = r.read(min(left, 2048))
                    if not b:
                        raise FwError("bundle cut short in %s" % path)
                    h.update(b)
                    whole.update(b)
                    f.write(b)
                    left -= len(b)
                    n += len(b)
                    if n & 0x7FFF < len(b):
                        feed()
            got = binascii.hexlify(h.digest()).decode()
            if got != want:
                raise FwError("sha256 of %s doesn't match the manifest" % path)
        if r.read(1):
            raise FwError("bundle longer than the manifest says")
        wb = (man.get("bundle") or {}).get("sha256")
        if wb and binascii.hexlify(whole.digest()).decode() != wb:
            raise FwError("the bundle's sha256 doesn't match")
    finally:
        r.close()
    feed()
    boot_src = _read_text(fwguard.NEW + "/boot.py")
    check_boot(boot_src)
    check_compiles("boot.py", boot_src)
    boot_src = None
    check_compiles("main.py", _read_text(fwguard.NEW + "/main.py"))
    ver = fwguard.read_json(fwguard.NEW + VERSION_PATH)
    if not isinstance(ver, dict) or ver.get("ref") != ref:
        raise FwError("the build's version.json isn't for %r" % ref)
    feed()
    fwguard.write_json(fwguard.STATE, {
        "v": 1, "phase": "staged", "ref": ref, "commit": man.get("commit"), "units": units,
        "from": {"ref": (inst or {}).get("ref"), "commit": (inst or {}).get("commit")},
        "carry": carry})
    print("remote: staged %s: %d files, %d bytes, units %s" % (ref, len(files), total, ",".join(units)))
    return units


def _read_text(path):
    with open(fwguard.p(path)) as f:
        return f.read()


def confirm():
    """The wake finished: keep a version in its trial. -> the ref, or None."""
    return fwguard.confirm()
