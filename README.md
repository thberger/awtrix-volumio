# Volumio → AWTRIX now-playing bridge

Shows the track currently playing on **Volumio** (Raspberry Pi) on a
**Ulanzi TC001** running **AWTRIX 3** firmware. A tiny polling loop reads
Volumio's REST API and pushes the artist/title to an AWTRIX *custom app*.
When playback stops, the app is cleared and the clock returns to normal.

## How it works

```
Volumio  GET /api/v1/getState  ──>  this script  ──>  POST /api/custom?name=volumio  AWTRIX
        {status, artist, title}                       {"text": "Artist - Title"}
```

## Quick test (from any machine on the LAN)

```bash
pip3 install requests
AWTRIX_HOST=<clock-ip> VOLUMIO_HOST=<volumio-ip> python3 volumio_awtrix.py
```

Play something on Volumio and the clock should start scrolling it within a few
seconds. `Ctrl-C` to stop (it clears the app on exit).

Find your clock's IP in the AWTRIX web UI (or your router); `awtrix.local`
often works too. Volumio is usually reachable as `volumio.local`.

## Install on the Pi (runs forever)

SSH into the Pi (default user `volumio`), then:

```bash
sudo apt-get update && sudo apt-get install -y python3-requests   # or: pip3 install requests
mkdir -p ~/volumio-awtrix
# copy volumio_awtrix.py into ~/volumio-awtrix/

sudo cp volumio-awtrix.service /etc/systemd/system/
sudo nano /etc/systemd/system/volumio-awtrix.service   # set AWTRIX_HOST to your clock's IP
sudo systemctl daemon-reload
sudo systemctl enable --now volumio-awtrix
```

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
| `VOLUMIO_HOST`     | `volumio.local`| Volumio hostname/IP (`localhost` on the Pi) |
| `APP_NAME`         | `volumio`      | AWTRIX custom-app name |
| `POLL_SECONDS`     | `3`            | Poll interval |
| `SCROLL_SPEED`     | `70`           | AWTRIX scroll speed (lower = faster) |
| `ICON`             | (none)         | AWTRIX icon id to show beside the text |
| `SHOW_WHEN_PAUSED` | `0`            | `1` keeps the track on screen while paused |

### Adding an icon

AWTRIX icons are 8×8 images uploaded to the clock (or grabbed from the
LaMetric icon gallery via the AWTRIX UI). Once an icon has an id, set
`ICON=<id>` and it shows to the left of the scrolling text. A music note is a
nice touch.
