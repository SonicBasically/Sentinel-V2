"""Emergency alarm state, shared between papa-s and MemEx.

A trigger from any device (the phone button) is stored here and relayed to the
other machine over the existing link, so both screens and the phone agree.
Stop on any device clears it everywhere.

State lives in ~/.config/sentinel/emergency.json so a backend restart does not
lose an active alarm.
"""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel

import link as link_lib

STATE_FILE = Path.home() / ".config" / "sentinel" / "emergency.json"
_lock = threading.Lock()
_IDLE = {"active": False, "since_ms": 0, "by": ""}


class ActionReq(BaseModel):
    by: str = "unknown"
    relay: bool = True


class SetReq(BaseModel):
    active: bool
    by: str = "unknown"


def _clean_by(by):
    return (by or "unknown").strip()[:40] or "unknown"


def _load():
    try:
        data = json.loads(STATE_FILE.read_text())
        if isinstance(data, dict):
            return {"active": bool(data.get("active")),
                    "since_ms": int(data.get("since_ms") or 0),
                    "by": str(data.get("by") or "")}
    except Exception:
        pass
    return dict(_IDLE)


def _save(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_FILE)


def _max_volume():
    """Unmute and set the default output to 100% on this machine. Best effort."""
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    for cmd in (["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
                ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"]):
        try:
            subprocess.run(cmd, env=env, timeout=5, capture_output=True)
        except Exception:
            pass


def _relay(active, by):
    """Tell the other machine. Best effort: a failure never blocks the local alarm."""
    url, key = link_lib._peer()
    if not url or not key:
        return False
    try:
        with httpx.Client(timeout=4) as c:
            r = c.post(url + "/emergency/set", headers={"x-api-key": key},
                       json={"active": active, "by": by})
        return r.status_code < 400
    except httpx.HTTPError:
        return False


def _set(active, by, relay):
    by = _clean_by(by)
    with _lock:
        current = _load()
        if active:
            if current["active"]:
                state = current  # already sounding: keep the original start time
            else:
                state = {"active": True, "since_ms": int(time.time() * 1000), "by": by}
                _max_volume()
        else:
            state = dict(_IDLE)
        _save(state)
    relayed = _relay(active, by) if relay else None
    return {**state, "relayed": relayed}


def make_router(verify_key) -> APIRouter:
    r = APIRouter(dependencies=[Depends(verify_key)])

    @r.get("/emergency/status")
    def emergency_status():
        return _load()

    @r.post("/emergency/trigger")
    def emergency_trigger(req: ActionReq):
        return _set(True, req.by, relay=req.relay)

    @r.post("/emergency/clear")
    def emergency_clear(req: ActionReq):
        return _set(False, req.by, relay=req.relay)

    # Called by the other machine when it relays a trigger or clear. Never relays again.
    @r.post("/emergency/set")
    def emergency_set(req: SetReq):
        return _set(req.active, req.by, relay=False)

    return r
