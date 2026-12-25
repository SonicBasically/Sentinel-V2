"""Downloads watcher for Sentinel.

Every new file that lands in ~/Downloads is scanned with the virus scanner
(security_scan.py). A flagged file is moved to quarantine and a desktop
notification pops up. Errors and incomplete scans also pop up, because they
mean nothing was confirmed clean.

- Runs as one background thread inside the backend (started from server.py).
- Files already in Downloads when the backend starts are ignored, so a
  restart never rescans old downloads.
- A file is only scanned once its size has stopped changing for a few
  seconds, so half-finished downloads are not checked.
- Turn it off with the environment variable SENTINEL_DOWNLOAD_WATCH=0.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import security_scan as scan_lib

DOWNLOADS = Path.home() / "Downloads"
POLL_SECONDS = 3
STABLE_SECONDS = 6     # size must stay the same this long before a file is scanned
PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".tmp", ".download")
ENABLED = os.environ.get("SENTINEL_DOWNLOAD_WATCH", "1") != "0"

_start_lock = threading.Lock()
_started = False


def _log(msg):
    print(f"[download-watch] {msg}", file=sys.stderr, flush=True)


def _notify(title, body, urgency="critical"):
    """Pop up a desktop notification on this computer's screen."""
    try:
        env = scan_lib._desktop_env(dict(os.environ))
        subprocess.run(["notify-send", "-u", urgency, "-a", "Sentinel Scanner", title, body],
                       env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
    except Exception as e:
        _log(f"could not show notification: {e}")


def _is_candidate(p):
    return (not p.name.startswith(".")
            and not p.name.lower().endswith(PARTIAL_SUFFIXES)
            and p.is_file())


def _scan_one(path):
    """Scan one finished download, quarantine it if flagged, and tell the user if needed."""
    size = path.stat().st_size
    sha = scan_lib._sha256(path)
    res = scan_lib._scan_file(path)
    quarantined = None
    if res["verdict"] == "flagged":
        try:
            quarantined = str(scan_lib._quarantine(path, sha, res["signature"], str(path)))
        except OSError as e:
            res["message"] = f"Threat found: {res['signature']}. It could NOT be moved to quarantine ({e})."
            _log(f"quarantine failed for {path.name}: {e}")
    scan_lib._record({"name": path.name, "path": str(path), "size": size, "sha256": sha,
                      "verdict": res["verdict"], "signature": res["signature"],
                      "message": res["message"], "quarantined_to": quarantined})
    _log(f"{path.name}: {res['verdict']} {res['signature']}".rstrip())

    if res["verdict"] == "flagged":
        if quarantined:
            _notify("Virus found in a download",
                    f"{path.name} was flagged as {res['signature']} and moved to quarantine. "
                    "Open the quarantine folder from the scanner to review it.")
        else:
            _notify("Virus found in a download",
                    f"{path.name} was flagged as {res['signature']} but could NOT be moved. "
                    "Delete it yourself.")
    elif res["verdict"] in ("incomplete", "error"):
        _notify("Download not fully scanned",
                f"{path.name}: {res['message']}", urgency="normal")


def _loop():
    # Identify each file by name and inode. Anything already here at start is ignored.
    baseline = set()
    try:
        for p in DOWNLOADS.iterdir():
            try:
                baseline.add((p.name, p.stat().st_ino))
            except OSError:
                pass
    except OSError as e:
        _log(f"cannot read {DOWNLOADS}: {e}")
    done = set(baseline)
    tracking = {}   # (name, inode) -> [last_size, time_size_last_changed]
    _log(f"watching {DOWNLOADS} ({len(baseline)} existing files ignored)")

    while True:
        time.sleep(POLL_SECONDS)
        try:
            now = time.time()
            present = set()
            try:
                entries = list(DOWNLOADS.iterdir())
            except OSError:
                continue
            for p in entries:
                try:
                    if not _is_candidate(p):
                        continue
                    st = p.stat()
                except OSError:
                    continue
                ident = (p.name, st.st_ino)
                present.add(ident)
                if ident in done:
                    continue
                if ident not in tracking or tracking[ident][0] != st.st_size:
                    tracking[ident] = [st.st_size, now]
                    continue
                if now - tracking[ident][1] >= STABLE_SECONDS:
                    done.add(ident)
                    tracking.pop(ident, None)
                    try:
                        _scan_one(p)
                    except Exception as e:
                        _log(f"scan of {p.name} failed: {e}")
                        _notify("Download not scanned",
                                f"{p.name} could not be checked ({e}). It was not confirmed clean.",
                                urgency="normal")
            for ident in list(tracking):
                if ident not in present:
                    tracking.pop(ident, None)   # removed before it was scanned
        except Exception as e:
            _log(f"watch loop error: {e}")


def start():
    """Start the watcher thread once. Returns False if it is turned off."""
    global _started
    if not ENABLED:
        _log("off (SENTINEL_DOWNLOAD_WATCH=0)")
        return False
    with _start_lock:
        if _started:
            return True
        _started = True
    threading.Thread(target=_loop, name="download-watch", daemon=True).start()
    return True
