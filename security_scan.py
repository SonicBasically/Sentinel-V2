"""Virus scanner for Sentinel V2.

Scans files with ClamAV (clamscan), moves flagged files into a quarantine folder,
and keeps a history of results. Mounted from server.py via make_router(verify_key).

Routes (all need the API key):
  GET  /security/status            scanner and virus-database status
  POST /security/scan              scan an uploaded file (chat attachments)
  POST /security/scan_path         scan a file already on this computer
  POST /security/quarantine        move a file on this computer into quarantine
  GET  /security/quarantine        list quarantined files
  POST /security/open_quarantine   open the quarantine folder on the desktop
  GET  /security/history           recent scan results

Routes take machine="peer" (query or body) to run on the linked MemEx through link.py.
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel



def _desktop_env(env):
    """Copy the desktop session's display settings so xdg-open can open a window."""
    keys = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            k, _, v = line.partition("=")
            if k in keys and v:
                env[k] = v
    except Exception:
        pass
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    if "DISPLAY" not in env:
        env["DISPLAY"] = ":0"
    if "XAUTHORITY" not in env and os.path.exists(os.path.expanduser("~/.Xauthority")):
        env["XAUTHORITY"] = os.path.expanduser("~/.Xauthority")
    return env

CLAMSCAN = shutil.which("clamscan") or "/usr/bin/clamscan"
CLAMDB_DIR = Path("/var/lib/clamav")
DATA_DIR = Path.home() / ".local/share/sentinel/security"
QUARANTINE_DIR = DATA_DIR / "quarantine"
HISTORY_FILE = DATA_DIR / "scan_history.json"
TEMP_DIR = Path.home() / ".cache/sentinel-scan"

# clamscan skips any file over --max-filesize and reports it as clean, so the limits are
# set as high as this ClamAV accepts. Anything larger is reported as "not fully scanned".
MAX_BYTES = 4000 * 1024 * 1024
MAX_SIZE_ARG = "4000M"
SCAN_TIMEOUT = 1800
HISTORY_KEEP = 200
_history_lock = threading.Lock()


def _machine_name():
    return os.environ.get("SENTINEL_MACHINE_NAME") or socket.gethostname()


def _peer():
    import link as link_lib  # imported late so this module loads without the MemEx link
    return link_lib


def _safe_name(name):
    base = os.path.basename((name or "").replace("\\", "/"))
    if base.strip(". ") == "":
        base = "upload.bin"
    base = "".join(c if (c.isalnum() or c in "._- ()") else "_" for c in base)
    return base[:120]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_file(raw):
    text = (raw or "").strip()
    if not text:
        raise HTTPException(400, "No path given.")
    p = Path(os.path.expanduser(text)).resolve()
    if not p.exists():
        raise HTTPException(404, "No file exists at that path.")
    if not p.is_file():
        raise HTTPException(400, "That path is a folder. Pick a file to scan.")
    return p


def _db_info():
    files = [p for p in CLAMDB_DIR.glob("*") if p.suffix in (".cvd", ".cld")] if CLAMDB_DIR.is_dir() else []
    newest = max((p.stat().st_mtime for p in files), default=0)
    version = ""
    try:
        version = subprocess.run([CLAMSCAN, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    age = round((time.time() - newest) / 86400, 1) if newest else None
    return {
        "version": version,
        "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(newest)) if newest else None,
        "age_days": age,
    }


def _scan_file(path):
    """Run ClamAV on one file. Only an explicit OK counts as clean."""
    if os.path.getsize(path) > MAX_BYTES:
        return {"verdict": "incomplete", "signature": "",
                "message": "This file is bigger than ClamAV can check (over 4 GB), so it was NOT fully scanned."}
    try:
        proc = subprocess.run(
            [CLAMSCAN, "--no-summary", f"--max-filesize={MAX_SIZE_ARG}", f"--max-scansize={MAX_SIZE_ARG}", "--", str(path)],
            capture_output=True, text=True, timeout=SCAN_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return {"verdict": "error", "signature": "",
                "message": "The scan ran too long and was stopped. Nothing was confirmed clean."}
    except OSError as e:
        return {"verdict": "error", "signature": "", "message": f"Could not start the scanner: {e}"}
    prefix = str(path) + ": "
    result_line = ""
    for line in proc.stdout.splitlines():
        if line.startswith(prefix):
            result_line = line[len(prefix):].strip()
    if proc.returncode == 0 and result_line == "OK":
        return {"verdict": "clean", "signature": "", "message": "No threats found."}
    if proc.returncode == 1 and result_line.endswith(" FOUND"):
        sig = result_line[: -len(" FOUND")].strip()
        if "Limits" in sig:
            return {"verdict": "incomplete", "signature": sig,
                    "message": "ClamAV hit a size or depth limit before it could finish, so this is NOT confirmed clean."}
        return {"verdict": "flagged", "signature": sig, "message": f"Threat found: {sig}"}
    detail = result_line or ((proc.stderr.strip().splitlines() or ["no output"])[-1])
    return {"verdict": "error", "signature": "",
            "message": f"The scan did not finish ({detail}). Nothing was confirmed clean."}


def _load_history():
    try:
        return json.loads(HISTORY_FILE.read_text())
    except (OSError, ValueError):
        return []


def _record(entry):
    item = {"id": uuid.uuid4().hex[:10], "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "machine": _machine_name(), **entry}
    with _history_lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        items = [item] + _load_history()
        tmp = HISTORY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[:HISTORY_KEEP], indent=1))
        os.replace(tmp, HISTORY_FILE)
    return item


def _quarantine(src, sha, signature, original):
    QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(QUARANTINE_DIR, 0o700)
    dest = QUARANTINE_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{sha[:12]}_{_safe_name(src.name)}.quarantined"
    shutil.move(str(src), str(dest))
    os.chmod(dest, 0o400)
    meta = {"name": src.name, "original_path": original, "sha256": sha, "signature": signature,
            "quarantined_at": time.strftime("%Y-%m-%d %H:%M:%S"), "machine": _machine_name()}
    Path(str(dest) + ".json").write_text(json.dumps(meta, indent=1))
    return dest


def _quarantine_items():
    if not QUARANTINE_DIR.is_dir():
        return []
    items = []
    for p in sorted(QUARANTINE_DIR.glob("*.quarantined"), reverse=True):
        meta = {}
        try:
            meta = json.loads(Path(str(p) + ".json").read_text())
        except (OSError, ValueError):
            pass
        items.append({"file": p.name, "size": p.stat().st_size, **meta})
    return items


class PathReq(BaseModel):
    path: str = ""
    machine: str = "local"


class QuarantineReq(BaseModel):
    path: str = ""
    signature: str = ""
    machine: str = "local"


class MachineReq(BaseModel):
    machine: str = "local"


def make_router(verify_key):
    r = APIRouter(prefix="/security", tags=["security"], dependencies=[Depends(verify_key)])

    @r.get("/status")
    def status(machine: str = "local"):
        if machine == "peer":
            return _peer()._peer_call("GET", "/security/status", timeout=10)
        return {
            "ok": True,
            "machine": _machine_name(),
            "scanner_ready": os.path.exists(CLAMSCAN),
            "database": _db_info(),
            "quarantine_folder": str(QUARANTINE_DIR),
            "quarantine_count": len(_quarantine_items()),
        }

    @r.post("/scan")
    def scan_upload(file: UploadFile = File(...), machine: str = "local"):
        if machine == "peer":
            data = file.file.read()
            return _peer()._peer_call("POST", "/security/scan", files={"file": (file.filename or "upload.bin", data)}, timeout=SCAN_TIMEOUT + 60)
        if not os.path.exists(CLAMSCAN):
            raise HTTPException(503, "ClamAV is not installed on this computer.")
        name = _safe_name(file.filename)
        work = TEMP_DIR / uuid.uuid4().hex
        work.mkdir(parents=True, exist_ok=True)
        os.chmod(work, 0o700)
        dest = work / name
        digest = hashlib.sha256()
        size = 0
        try:
            with open(dest, "wb") as out:
                while True:
                    chunk = file.file.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            sha = digest.hexdigest()
            res = _scan_file(dest)
            quarantined = None
            if res["verdict"] == "flagged":
                quarantined = str(_quarantine(dest, sha, res["signature"], "chat attachment"))
            item = _record({"name": name, "path": "chat attachment", "size": size, "sha256": sha,
                            "verdict": res["verdict"], "signature": res["signature"],
                            "message": res["message"], "quarantined_to": quarantined})
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return {"ok": True, **item}

    @r.post("/scan_path")
    def scan_path(req: PathReq):
        if req.machine == "peer":
            return _peer()._peer_call("POST", "/security/scan_path", json={"path": req.path},
                                      timeout=SCAN_TIMEOUT + 60)
        if not os.path.exists(CLAMSCAN):
            raise HTTPException(503, "ClamAV is not installed on this computer.")
        p = _resolve_file(req.path)
        size = p.stat().st_size
        sha = _sha256(p)
        res = _scan_file(p)
        item = _record({"name": p.name, "path": str(p), "size": size, "sha256": sha,
                        "verdict": res["verdict"], "signature": res["signature"],
                        "message": res["message"], "quarantined_to": None})
        return {"ok": True, **item}

    @r.post("/quarantine")
    def quarantine(req: QuarantineReq):
        if req.machine == "peer":
            return _peer()._peer_call("POST", "/security/quarantine",
                                      json={"path": req.path, "signature": req.signature}, timeout=600)
        p = _resolve_file(req.path)
        if QUARANTINE_DIR in p.parents:
            raise HTTPException(400, "That file is already in quarantine.")
        sha = _sha256(p)
        size = p.stat().st_size
        dest = _quarantine(p, sha, req.signature, str(p))
        item = _record({"name": p.name, "path": str(p), "size": size, "sha256": sha,
                        "verdict": "quarantined", "signature": req.signature,
                        "message": "Moved to quarantine.", "quarantined_to": str(dest)})
        return {"ok": True, **item, "folder": str(QUARANTINE_DIR)}

    @r.get("/quarantine")
    def list_quarantine(machine: str = "local"):
        if machine == "peer":
            return _peer()._peer_call("GET", "/security/quarantine", timeout=10)
        return {"ok": True, "machine": _machine_name(), "folder": str(QUARANTINE_DIR),
                "items": _quarantine_items()}

    @r.post("/open_quarantine")
    def open_quarantine(req: MachineReq):
        if req.machine == "peer":
            return _peer()._peer_call("POST", "/security/open_quarantine", json={}, timeout=10)
        QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(QUARANTINE_DIR, 0o700)
        if not shutil.which("xdg-open"):
            raise HTTPException(501, "xdg-open is not available, so the folder can't be opened here.")
        env = _desktop_env(dict(os.environ))
        subprocess.Popen(["xdg-open", str(QUARANTINE_DIR)], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "folder": str(QUARANTINE_DIR)}

    @r.get("/history")
    def history(machine: str = "local"):
        if machine == "peer":
            return _peer()._peer_call("GET", "/security/history", timeout=10)
        return {"ok": True, "machine": _machine_name(), "items": _load_history()[:HISTORY_KEEP]}

    return r
