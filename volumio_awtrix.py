#!/usr/bin/env python3
"""Bridge Volumio's now-playing state onto an AWTRIX 3 clock (Ulanzi TC001).

Polls Volumio's REST API and pushes the current track to an AWTRIX custom app.
When playback stops or pauses, the app is cleared so the clock returns to its
normal rotation.

Config via environment variables (all optional, defaults shown):

    VOLUMIO_HOST   volumio.local      Volumio hostname or IP
    AWTRIX_HOST    awtrix.local       AWTRIX clock hostname or IP  <-- set this
    APP_NAME       volumio            name of the AWTRIX custom app
    POLL_SECONDS   3                  how often to poll Volumio
    SCROLL_SPEED   70                 AWTRIX text scroll speed (lower = faster)
    ICON           (none)             AWTRIX icon id to show, e.g. a music note
    SHOW_WHEN_PAUSED  0               1 = keep showing the track while paused

Run it directly to test, or install the systemd unit (see README.md).
"""

import os
import sys
import time

import requests

VOLUMIO_HOST = os.environ.get("VOLUMIO_HOST", "volumio.local")
AWTRIX_HOST = os.environ.get("AWTRIX_HOST", "awtrix.local")
APP_NAME = os.environ.get("APP_NAME", "volumio")
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "3"))
SCROLL_SPEED = int(os.environ.get("SCROLL_SPEED", "70"))
ICON = os.environ.get("ICON", "").strip()
SHOW_WHEN_PAUSED = os.environ.get("SHOW_WHEN_PAUSED", "0") == "1"

VOLUMIO_STATE_URL = f"http://{VOLUMIO_HOST}/api/v1/getState"
AWTRIX_CUSTOM_URL = f"http://{AWTRIX_HOST}/api/custom?name={APP_NAME}"

# Statuses Volumio reports; we treat anything other than these as "show it".
PLAYING_STATES = {"play"}
SHOWABLE_STATES = PLAYING_STATES | ({"pause"} if SHOW_WHEN_PAUSED else set())


def get_volumio_state():
    """Return Volumio's state dict, or None if unreachable/garbage."""
    try:
        # Volumio's getState can be slow to answer (several seconds), so be
        # generous with the timeout.
        r = requests.get(VOLUMIO_STATE_URL, timeout=12)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"[warn] cannot read Volumio: {exc}", file=sys.stderr)
        return None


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


def main():
    print(
        f"Volumio->AWTRIX bridge: {VOLUMIO_HOST} -> {AWTRIX_HOST} "
        f"(app '{APP_NAME}', every {POLL_SECONDS}s)"
    )
    last_text = None      # text currently shown on the clock (None = cleared)
    while True:
        state = get_volumio_state()
        if state is not None:
            status = state.get("status", "")
            if status in SHOWABLE_STATES:
                text = format_track(state)
                # Only re-POST when the line changed, so AWTRIX doesn't restart
                # the scroll animation on every poll.
                if text != last_text:
                    push_app(text)
                    last_text = text
                    print(f"[now playing] {text}")
            else:
                if last_text is not None:
                    clear_app()
                    last_text = None
                    print(f"[stopped] status={status!r}, cleared")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        clear_app()
        print("\nbye")
