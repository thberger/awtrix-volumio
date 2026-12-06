# Volumio → AWTRIX now-playing bridge

Shows the track currently playing on **Volumio** (Raspberry Pi) on a
**Ulanzi TC001** running **AWTRIX 3** firmware. It subscribes to Volumio's
socket.io push API and updates an AWTRIX *custom app* the instant the track
changes. When playback stops, the app is cleared and the clock returns to
normal.

## Architecture

Three pieces on one LAN: Volumio (the music player), this bridge (a small Python
service that usually runs on the Pi alongside Volumio), and the AWTRIX clock.
The bridge **listens** to Volumio over a socket.io connection and **writes** to
the clock over plain HTTP.

```mermaid
flowchart LR
    subgraph Pi["Raspberry Pi"]
        V["Volumio backend<br/>Node + socket.io 2.x<br/>:3000"]
        B["volumio_awtrix.py<br/>(this bridge)"]
    end
    C["Ulanzi TC001<br/>AWTRIX 3 firmware<br/>:80"]

    B -- "emit getState (on connect)" --> V
    V -- "pushState event<br/>{status, artist, title, …}" --> B
    B -- "HTTP POST /api/custom?name=volumio<br/>{text, icon, scrollSpeed}" --> C
```

### Reading from Volumio — socket.io push

Volumio's backend is a Node app that exposes a **socket.io** API on port 3000
(on the Pi itself; from the LAN it's proxied on `:80`). Instead of polling the
REST `getState` endpoint on a timer, the bridge opens **one persistent socket.io
connection** and reacts to events:

- on connect it emits **`getState`** once to fetch the current track, and
- thereafter Volumio **pushes a `pushState` event** whenever anything changes —
  track, play/pause, seek, volume. Each event carries a state dict with
  `status`, `artist`, `title`, … (same shape as REST `getState`).

Push means updates are near-instant and there's no polling overhead or latency
from Volumio's sometimes-slow `getState`.

### Why the socket.io version matters

socket.io rides on top of **Engine.IO**, which negotiates the transport
(WebSocket, falling back to HTTP long-polling) and frames the packets. The two
must be version-matched on both ends. Volumio runs **socket.io 2.x**, i.e.
**Engine.IO protocol v3** — recognisable from the length-prefixed handshake
(`96:0{"sid":…,"pingInterval":25000}` rather than JSON). So the Python client
must be the matching generation:

> `python-socketio` **4.6.x** + `python-engineio` **3.x**.
> The current 5.x line speaks Engine.IO v4 and will **silently fail** to connect.

The client auto-reconnects; on every (re)connect the bridge re-emits `getState`
and reconciles the clock, so a dropped Wi-Fi link or a Volumio restart self-heals.

### Writing to AWTRIX 3 — the custom-app HTTP API

AWTRIX 3 exposes an HTTP API on port 80. A **custom app** is a named slot in the
clock's app rotation (alongside the built-in Time/Temp/Battery screens). The
bridge talks to one slot, `volumio`, with a single endpoint:

- `POST /api/custom?name=volumio` with `{"text": "Artist - Title", "icon": "57230",
  "scrollSpeed": 70}` — **creates or updates** the app; the text scrolls beside
  the music-note icon.
- `POST /api/custom?name=volumio` with `{}` (empty body) — **removes** the app
  from the rotation, so the clock returns to its normal screens.

AWTRIX keeps custom apps **in RAM only**: a clock reboot drops the app, and a
POST sent while the clock was offline is simply lost. Because the bridge only
POSTs when the displayed line changes, it would not notice until the next track
(hours, on webradio). So every `RESYNC_INTERVAL` seconds it also reads
`GET /api/loop` and re-pushes the app if it's missing (or clears a stale one).

Two refinements keep it smooth: the bridge only re-POSTs when the *displayed
line changes* (so AWTRIX doesn't restart the scroll animation on every seek
tick), and the clear is **debounced** by `CLEAR_GRACE` seconds so the brief
stop/pause Volumio reports *between tracks* doesn't drop the app and flash the
clock back to the time screen.

```mermaid
sequenceDiagram
    participant V as Volumio :3000
    participant B as Bridge
    participant A as AWTRIX :80

    Note over B,V: startup / reconnect
    B->>V: socket.io connect (Engine.IO v3)
    B->>V: emit "getState"
    V-->>B: pushState {status:"play", artist, title}
    B->>A: POST /api/custom {text, icon}

    Note over V: user skips to next track
    V-->>B: pushState {status:"stop"}
    B->>B: arm CLEAR_GRACE timer (don't clear yet)
    V-->>B: pushState {status:"play", new track}
    B->>B: cancel timer
    B->>A: POST /api/custom {new text}

    Note over V: playback actually stops
    V-->>B: pushState {status:"stop"}
    B->>B: grace window elapses
    B->>A: POST /api/custom {}
    Note over A: app removed, clock resumes its rotation
```

## Quick test (from any machine on the LAN)

```bash
pip3 install "python-socketio==4.6.1" "python-engineio==3.14.2" websocket-client requests
AWTRIX_HOST=<clock-ip> VOLUMIO_HOST=<volumio-ip> python3 volumio_awtrix.py
```

Play something on Volumio and the clock should start scrolling it within a few
seconds. `Ctrl-C` to stop (it clears the app on exit).

Find your clock's IP in the AWTRIX web UI (or your router); `awtrix.local`
often works too. Volumio is usually reachable as `volumio.local`.

## Install on the Pi (runs forever)

SSH into the Pi (default user `volumio`), then:

```bash
# Volumio's Python has no pip; bootstrap it once (no sudo needed, lands in
# ~/.local), then install the socket.io 2.x client stack.
curl -fsSL https://bootstrap.pypa.io/pip/3.7/get-pip.py | python3 - --user
python3 -m pip install --user "python-socketio==4.6.1" "python-engineio==3.14.2" websocket-client requests

mkdir -p ~/volumio-awtrix
# copy volumio_awtrix.py into ~/volumio-awtrix/

sudo cp volumio-awtrix.service /etc/systemd/system/
sudo nano /etc/systemd/system/volumio-awtrix.service   # set AWTRIX_HOST to your clock's IP
sudo systemctl daemon-reload
sudo systemctl enable --now volumio-awtrix
```

The service runs as `User=volumio`, so it picks up the `--user` packages in
`~/.local` automatically.

Check it:

```bash
systemctl status volumio-awtrix
journalctl -u volumio-awtrix -f
```

On the Pi, Volumio's REST API is **not** on `localhost:80` — nginx (:80) isn't
bound to localhost. Talk to the Node backend directly at **`localhost:3000`**
(that's what the service file uses). From other machines on the LAN,
`volumio.local` (:80) works fine.

Volumio has no `cron`, and user-level systemd needs `sudo loginctl enable-linger`,
so the system-wide systemd unit (needs `sudo` once) is the way to make it
survive reboots. For a quick start without sudo, `~/volumio-awtrix/start.sh`
launches it detached (does not persist across reboots).

## Configuration (environment variables)

| Variable           | Default        | Meaning |
|--------------------|----------------|---------|
| `AWTRIX_HOST`      | `awtrix.local` | Clock hostname/IP — **set this** |
| `VOLUMIO_HOST`     | `volumio.local`| Volumio host (`localhost:3000` on the Pi) |
| `APP_NAME`         | `volumio`      | AWTRIX custom-app name |
| `SCROLL_SPEED`     | `70`           | AWTRIX scroll speed (lower = faster) |
| `ICON`             | (none)         | AWTRIX icon id to show beside the text |
| `SHOW_WHEN_PAUSED` | `0`            | `1` keeps the track on screen while paused |
| `CLEAR_GRACE`      | `5`            | Seconds of continuous stop/pause before the app is cleared (rides out track-change gaps) |
| `RESYNC_INTERVAL`  | `30`           | Seconds between checks of the clock's app loop; re-pushes the app if the clock lost it (reboot, missed POST). `0` disables |

### Adding an icon

The clock shows a music note (`ICON=57230`) left of the text. The icon is an
8×8 GIF stored on the clock at `/ICONS/57230.gif`; the id in `ICON` is just the
filename (no extension). To change it, pick any id from the
[LaMetric icon gallery](https://developer.lametric.com/icons) and install it
with the clock's web UI (*Icons* tab → enter id → *Download*), then set `ICON`.

To install one over HTTP without the UI (what we did for 57230), replicate the
firmware's own flow: AWTRIX supports **8×8 JPG** and **GIF** only (not PNG), so
fetch the icon, flatten transparency onto black, encode an 8×8 GIF, and upload
it to `/ICONS` via the file endpoint:

```bash
# fetch + convert (needs Pillow): LaMetric serves an 8x8 RGBA PNG
python3 - <<'PY'
from PIL import Image; import urllib.request, io
ID="57230"
png=Image.open(io.BytesIO(urllib.request.urlopen(
    f"https://developer.lametric.com/content/apps/icon_thumbs/{ID}").read())).convert("RGBA")
bg=Image.new("RGB", png.size, (0,0,0)); bg.paste(png, mask=png.split()[3])
bg.convert("P", palette=Image.ADAPTIVE, colors=256).save(f"/tmp/{ID}.gif")
PY
# upload (field name 'image', filename carries the target path)
curl -F 'image=@/tmp/57230.gif;filename=ICONS/57230.gif' http://<clock-ip>/edit
curl "http://<clock-ip>/list?dir=/ICONS"     # confirm it's there
```
