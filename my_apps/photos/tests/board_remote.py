"""On the badge: what reading remote/badge.json costs (O1), outside a wake.

Joins Wi-Fi like Photos, asks NTP once, then reads the remote file N times over
verified TLS and prints each read's time, then the free flash, the heap and
whether this firmware has compile() (the update's syntax check).

    BADGE_WHO=me .venv/bin/python tools/badge.py run --timeout 120 my_apps/photos/tests/board_remote.py

BRANCH: the branch to read remote/badge.json from (None: main).
"""

import gc
import json
import os
import time

import network

from apps import _remote as R

BRANCH = None
N = 5

creds = json.load(open("/data/wlan_credentials.json"))
nic = network.WLAN(network.WLAN.IF_STA)
nic.active(True)
t0 = time.ticks_ms()
for c in creds:
    nic.connect(c["ssid"], c["key"])
    t = time.ticks_ms()
    while not nic.isconnected() and time.ticks_diff(time.ticks_ms(), t) < 15000:
        time.sleep_ms(50)
    if nic.isconnected():
        break
print("wifi ms", time.ticks_diff(time.ticks_ms(), t0), "connected", nic.isconnected())
t = time.ticks_ms()
try:
    print("ntp", R.utc_tuple(R.ntp_time()), "ms", time.ticks_diff(time.ticks_ms(), t))
except Exception as ex:
    print("ntp failed", repr(ex))
print("rtc", time.localtime())
for i in range(N):
    gc.collect()
    r = R.check({"remote_branch": BRANCH})
    print("read", i, r["did"], r["ms"], "ms", r["notes"])
s = os.statvfs("/")
print("flash free KB", s[0] * s[3] // 1024, "of", s[0] * s[2] // 1024)
gc.collect()
print("heap free", gc.mem_free())
try:
    compile("x = 1", "t", "exec")
    print("compile: yes")
except NameError:
    print("compile: no")
nic.active(False)
