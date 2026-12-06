#!/usr/bin/env python3
"""Bridge Volumio's now-playing state onto an AWTRIX 3 clock (Ulanzi TC001).

Subscribes to Volumio's socket.io push API and pushes the current track to an
AWTRIX custom app the instant it changes. When playback stops or pauses, the
app is cleared so the clock returns to its normal rotation.

Volumio speaks socket.io 2.x (Engine.IO v3), so this needs the matching client
stack: python-socketio 4.6.x + python-engineio 3.x (the current 5.x line will
not connect to a v2 server). See README.md for the install line.

Config via environment variables (all optional, defaults shown):

    VOLUMIO_HOST   volumio.local      Volumio host (use localhost:3000 on the Pi)
    AWTRIX_HOST    awtrix.local       AWTRIX clock hostname or IP  <-- set this
    APP_NAME       volumio            name of the AWTRIX custom app
    SCROLL_SPEED   70                 AWTRIX text scroll speed (lower = faster)
    ICON           (none)             AWTRIX icon id to show, e.g. a music note
    SHOW_WHEN_PAUSED  0               1 = keep showing the track while paused
    CLEAR_GRACE    5                  seconds of stop/pause before clearing
    RESYNC_INTERVAL 30                seconds between clock checks (0 = off)

Run it directly to test, or install the systemd unit (see README.md).
"""

import os
import sys
import threading

import requests
import socketio

VOLUMIO_HOST = os.environ.get("VOLUMIO_HOST", "volumio.local")
AWTRIX_HOST = os.environ.get("AWTRIX_HOST", "awtrix.local")
APP_NAME = os.environ.get("APP_NAME", "volumio")
SCROLL_SPEED = int(os.environ.get("SCROLL_SPEED", "70"))
ICON = os.environ.get("ICON", "").strip()
SHOW_WHEN_PAUSED = os.environ.get("SHOW_WHEN_PAUSED", "0") == "1"
# Skipping a track makes Volumio briefly report stop/pause before the next song
# plays. Wait this many seconds of continuous non-playing before clearing the
# app, so a track change doesn't drop it from the clock's rotation and flash
# back to the time screen.
CLEAR_GRACE = float(os.environ.get("CLEAR_GRACE", "5"))
# AWTRIX keeps custom apps in RAM only, so a clock reboot (or a POST that failed
# while the clock was offline) silently loses the app. Every RESYNC_INTERVAL
# seconds, compare the clock's app loop with what we want shown and repair it.
# 0 disables the check.
RESYNC_INTERVAL = float(os.environ.get("RESYNC_INTERVAL", "30"))

VOLUMIO_URL = f"http://{VOLUMIO_HOST}"
AWTRIX_CUSTOM_URL = f"http://{AWTRIX_HOST}/api/custom?name={APP_NAME}"
AWTRIX_LOOP_URL = f"http://{AWTRIX_HOST}/api/loop"

# Statuses Volumio reports; we treat anything other than these as "clear it".
PLAYING_STATES = {"play"}
SHOWABLE_STATES = PLAYING_STATES | ({"pause"} if SHOW_WHEN_PAUSED else set())


def format_track(state):
    """Build the scrolling line, e.g. 'Miles Davis - So What'."""
    artist = (state.get("artist") or "").strip()
    title = (state.get("title") or "").strip()
    if artist and title:
        return f"{artist} - {title}"
    return title or artist or "Now playing"


def push_app(text):
    """Create/update the AWTRIX custom app with the given text."""
    payload = {"text": text, "scrollSpeed": SCROLL_SPEED}
    if ICON:
        payload["icon"] = ICON
    _post_awtrix(payload)


def clear_app():
    """Empty body removes the custom app from the clock's rotation."""
    _post_awtrix({})


def _post_awtrix(payload):
    try:
        r = requests.post(AWTRIX_CUSTOM_URL, json=payload, timeout=4)
        r.raise_for_status()
    except requests.RequestException as exc:
        print(f"[warn] cannot reach AWTRIX: {exc}", file=sys.stderr)


def _app_on_clock():
    """True/False if our app is in the clock's loop; None if the clock is unreachable."""
    try:
        r = requests.get(AWTRIX_LOOP_URL, timeout=4)
        r.raise_for_status()
        return APP_NAME in r.json()
    except (requests.RequestException, ValueError):
        return None


sio = socketio.Client(reconnection=True, reconnection_delay=2)

# What we believe is on the clock. _synced is False until we've reconciled the
# clock once (after start and after each reconnect), so a stale app left by a
# crash gets cleared on the first event. Events arrive on the socket.io thread,
# but the deferred clear fires on a Timer thread, so guard the state with a lock.
_state_lock = threading.Lock()
_last_text = None
_synced = False
_clear_timer = None
_clear_token = 0   # bumped whenever playback resumes, to void an in-flight clear


def _do_clear(status, token):
    """Run by the grace Timer: clear the app unless playback resumed meanwhile."""
    global _last_text, _synced, _clear_timer
    with _state_lock:
        _clear_timer = None
        if token != _clear_token:
            return  # a play event arrived during the grace window; keep showing
        if _last_text is not None or not _synced:
            clear_app()
            _last_text = None
            print(f"[stopped] status={status!r}, cleared")
        _synced = True


def _apply_state(state):
    """Reflect a Volumio state dict onto the clock (idempotent per-text)."""
    global _last_text, _synced, _clear_timer, _clear_token
    status = state.get("status", "")
    with _state_lock:
        if status in SHOWABLE_STATES:
            # Cancel/void any pending clear from a momentary stop between tracks.
            _clear_token += 1
            if _clear_timer is not None:
                _clear_timer.cancel()
                _clear_timer = None
            text = format_track(state)
            # Volumio pushes frequently (e.g. seek ticks); only re-POST when the
            # line changed so AWTRIX doesn't restart the scroll animation.
            if text != _last_text or not _synced:
                push_app(text)
                _last_text = text
                print(f"[now playing] {text}")
            _synced = True
        elif _clear_timer is None and (_last_text is not None or not _synced):
            # Defer the clear; if playback resumes within CLEAR_GRACE the timer
            # is cancelled and the app stays put.
            _clear_timer = threading.Timer(
                CLEAR_GRACE, _do_clear, args=(status, _clear_token)
            )
            _clear_timer.daemon = True
            _clear_timer.start()


def _resync_loop():
    """Periodically repair drift between what we want shown and the clock.

    Covers a clock reboot (custom apps are not persisted) and POSTs that failed
    while the clock was offline: either way the bridge would otherwise wait for
    the next track change, which on webradio may be hours away.
    """
    while True:
        threading.Event().wait(RESYNC_INTERVAL)
        on_clock = _app_on_clock()
        if on_clock is None:
            continue  # clock offline; try again next round
        with _state_lock:
            if _clear_timer is not None:
                continue  # a clear is pending; let it decide
            if _last_text is not None and not on_clock:
                push_app(_last_text)
                print(f"[resync] app missing on clock, re-pushed: {_last_text}")
            elif _last_text is None and on_clock:
                clear_app()
                print("[resync] stale app on clock, cleared")


@sio.event
def connect():
    print(f"connected to Volumio ({VOLUMIO_URL}); requesting state")
    sio.emit("getState")


@sio.event
def disconnect():
    # Leave the last track on the clock; force a re-sync once reconnected.
    global _synced
    with _state_lock:
        _synced = False
    print("[warn] disconnected from Volumio; will retry", file=sys.stderr)


@sio.on("pushState")
def on_push_state(state):
    if isinstance(state, dict):
        _apply_state(state)


def main():
    print(
        f"Volumio->AWTRIX bridge (socket.io): {VOLUMIO_HOST} -> {AWTRIX_HOST} "
        f"(app '{APP_NAME}')"
    )
    if RESYNC_INTERVAL > 0:
        threading.Thread(target=_resync_loop, daemon=True).start()
    # connect() blocks until the first connection succeeds; retry until Volumio
    # is up (e.g. when both start at boot).
    while True:
        try:
            sio.connect(VOLUMIO_URL, transports=["websocket", "polling"])
            break
        except socketio.exceptions.ConnectionError as exc:
            print(f"[warn] cannot connect to Volumio yet: {exc}", file=sys.stderr)
            threading.Event().wait(3)
    sio.wait()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        if sio.connected:
            sio.disconnect()
        clear_app()
        print("\nbye")
