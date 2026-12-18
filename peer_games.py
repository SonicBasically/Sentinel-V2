"""Games on the other machine (MemEx), read live over the papa-s <-> MemEx link.

Nothing is cached here: the list comes from MemEx's own /games route each time, so a game
installed on MemEx shows up as soon as MemEx's scanner sees it. Ids for MemEx games carry a
"memex." prefix so the UI and the routes can tell them apart from this machine's games.
Launch, art and favourites are forwarded to MemEx's own game routes.
"""
import time
from urllib.parse import quote

import httpx
from fastapi import HTTPException

import link as link_lib

PREFIX = "memex."
RECENT_DAYS = 60
RECENT_LIMIT = 12


def is_remote(game_id):
    return str(game_id or "").startswith(PREFIX)


def _strip(game_id):
    return str(game_id)[len(PREFIX):]


def _tag(g):
    out = dict(g)
    out["id"] = PREFIX + str(g.get("id", ""))
    out["machine"] = "memex"
    return out


def _no_link_key():
    url, key = link_lib._peer()
    return not url or not key


HIDDEN_PREFIXES = ("custom:",)  # launchers (Minecraft Launcher, CurseForge) are not shown in the MemEx tab


def _shown(g):
    return not str(g.get("id", "")).startswith(HIDDEN_PREFIXES)


def games():
    data = link_lib._peer_call("GET", "/games", timeout=8)
    shown = [g for g in data.get("games", []) if _shown(g)]
    return {"ok": True, "games": [_tag(g) for g in shown], "updated": data.get("updated")}


def rescan():
    return link_lib._peer_call("POST", "/games/rescan", timeout=15)


def recent():
    """Same rule as this machine's recent list: played in the last 60 days, newest first, at most 12."""
    cutoff = time.time() - RECENT_DAYS * 86400
    items = [g for g in games()["games"] if int(g.get("last_played") or 0) >= cutoff]
    items.sort(key=lambda g: int(g.get("last_played") or 0), reverse=True)
    return {"games": items[:RECENT_LIMIT]}


def art(game_id):
    if _no_link_key():
        raise HTTPException(503, "The other machine isn't set up yet (SENTINEL_PEER_URL / SENTINEL_PEER_KEY missing).")
    url, key = link_lib._peer()
    try:
        with httpx.Client(timeout=10) as c:
            r = c.get(url + "/games/art/" + quote(_strip(game_id), safe=""), headers={"x-api-key": key})
    except httpx.HTTPError:
        raise HTTPException(502, "The other machine is unreachable.")
    if r.status_code != 200:
        raise HTTPException(404, "No art for this game")
    return r.content, r.headers.get("content-type", "image/png")


def launch(game_id):
    return link_lib._peer_call("POST", "/games/launch", timeout=45, json={"id": _strip(game_id)})


def favorite(game_id, on):
    data = link_lib._peer_call("POST", "/games/favorite", json={"id": _strip(game_id), "favorite": bool(on)})
    return {"ok": True, "id": game_id, "favorite": bool(data.get("favorite", on))}
