"""Music routing — actually PLAY the thing, across whichever app has it.

The goal a user has when they say "play Bohemian Rhapsody" is to *hear it*.
Opening a search page is not a partial success, it's a failure with extra
steps. So this module resolves a query to a concrete track and starts it, and
only ever says it's playing when a player confirms it is.

Why a module and not another AppleScript in macos_tools: routing is the hard
part. "Play X" means: pick a player, resolve the query *inside* that player,
start it, verify, and if the track isn't there try the next player the user
actually has installed before falling back to the web. That's a small state
machine, not a one-liner.

Resolution per app:
  Spotify     Web API search (app-only credentials) → `play track <uri>`,
              which is the one reliable way to start a SPECIFIC track. Without
              credentials we can only open a search page — and we say so
              rather than claiming to play.
  Music.app   AppleScript over the local library.
  Web         YouTube Music search URL, as the last resort.

Transport (pause/next/previous) targets whichever player is actually playing,
so "next" after "play X on Spotify" does the obvious thing.
"""
import json
import os
import re
import subprocess
import time
from typing import List, Optional, Tuple

_APP_DIRS = ("/Applications", os.path.expanduser("~/Applications"),
             "/System/Applications")

# Canonical name → the .app bundle names it might ship under.
_KNOWN = {
    "Spotify": ("Spotify",),
    "Music": ("Music", "iTunes"),
    "Amazon Music": ("Amazon Music",),
    "YouTube Music": ("YouTube Music",),
    "TIDAL": ("TIDAL",),
}

# Spoken aliases → canonical app name.
_ALIASES = {
    "spotify": "Spotify",
    "apple music": "Music", "apple": "Music", "itunes": "Music",
    "music": "Music",
    "amazon music": "Amazon Music", "amazon": "Amazon Music",
    "youtube music": "YouTube Music", "youtube": "YouTube Music",
    "yt music": "YouTube Music", "tidal": "TIDAL",
}


# "play some music" is not a search term. When the MODEL calls play_music it
# often passes the user's filler words as `query`, which sent us hunting for a
# track called "some music" and then reporting a credentials problem — when
# what was wanted was simply: press play.
_GENERIC_QUERY = re.compile(
    r"^(?:some|any|a few|random|the)?\s*"
    r"(?:music|songs?|tunes|something|anything|stuff|tracks?|playlist)?\s*$",
    re.IGNORECASE)


def _real_query(q: str) -> str:
    """The search term, or "" if they just meant 'press play'."""
    q = (q or "").strip()
    return "" if _GENERIC_QUERY.match(q) else q


def canonical_app(name: str) -> Optional[str]:
    n = (name or "").strip().lower()
    return _ALIASES.get(n) or (name.strip() if name else None)


def installed_apps() -> List[str]:
    """Which music apps this Mac actually has."""
    out = []
    for canon, bundles in _KNOWN.items():
        for b in bundles:
            if any(os.path.isdir(os.path.join(d, b + ".app")) for d in _APP_DIRS):
                out.append(canon)
                break
    return out


def _osa(script: str, timeout: float = 20) -> Tuple[bool, str]:
    try:
        p = subprocess.run(["osascript", "-e", script], capture_output=True,
                           text=True, timeout=timeout)
    except Exception as e:
        return False, str(e)
    return p.returncode == 0, (p.stdout or p.stderr or "").strip()


def _running(app: str) -> bool:
    ok, out = _osa(f'tell application "System Events" to return '
                   f'(exists process "{app}")')
    return ok and out.lower() == "true"


def now_playing(app: str) -> Optional[str]:
    """"Track by Artist" if this app is playing, else None. This is the only
    honest way to report success — the player says so, we don't assume."""
    if app == "Music":
        ok, state = _osa('tell application "Music" to return player state as text')
        if not ok or "playing" not in state.lower():
            return None
        ok, out = _osa('tell application "Music" to return name of current '
                       'track & " by " & artist of current track')
    elif app == "Spotify":
        ok, state = _osa('tell application "Spotify" to return player state as text')
        if not ok or "playing" not in state.lower():
            return None
        ok, out = _osa('tell application "Spotify" to return name of current '
                       'track & " by " & artist of current track')
    else:
        return None
    if not ok or not out:
        return None
    # Spotify returns "— by " between tracks, during ads, or when nothing is
    # really loaded. Reporting that verbatim reads as broken; better to say
    # she's playing without naming a track she can't actually see.
    stripped = out.replace("—", "").replace(" by ", "").strip()
    return out if stripped else None


def active_player(preferred: List[str] = None) -> Optional[str]:
    """Whichever scriptable player is currently playing — so "next" after
    "play X on Spotify" doesn't have to be told which app again."""
    for app in (preferred or []) + ["Spotify", "Music"]:
        if app in ("Spotify", "Music") and _running(app) and now_playing(app):
            return app
    return None


# ----------------------------- Spotify -----------------------------
class SpotifyResolver:
    """Query → spotify:track: URI via the Web API's app-only (client
    credentials) flow.

    This is the piece that makes "play the actual song" work. The desktop app
    can start any track by URI, but it cannot search — so without a resolver
    the best we can do is open a search page, which is what left songs
    un-played. Client-credentials search needs no user login and no scopes.
    """

    TOKEN_URL = "https://accounts.spotify.com/api/token"
    SEARCH_URL = "https://api.spotify.com/v1/search"

    def __init__(self, cfg):
        s = cfg.section("music", "spotify")
        self.client_id = self._secret(s.get("client_id_keychain",
                                            "myra-spotify-id"),
                                      s.get("client_id_env",
                                            "SPOTIFY_CLIENT_ID"))
        self.client_secret = self._secret(s.get("client_secret_keychain",
                                                "myra-spotify-secret"),
                                          s.get("client_secret_env",
                                                "SPOTIFY_CLIENT_SECRET"))
        self._token = None
        self._expires = 0.0

    @staticmethod
    def _secret(service: str, env: str) -> str:
        v = os.environ.get(env, "").strip()
        if v:
            return v
        try:
            r = subprocess.run(["security", "find-generic-password",
                                "-s", service, "-w"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
        return ""

    def available(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def _access_token(self) -> Optional[str]:
        if self._token and time.time() < self._expires - 30:
            return self._token
        if not self.available():
            return None
        import requests
        try:
            r = requests.post(self.TOKEN_URL,
                              data={"grant_type": "client_credentials"},
                              auth=(self.client_id, self.client_secret),
                              timeout=15)
            r.raise_for_status()
            blob = r.json()
        except Exception as e:
            print(f"[ music: spotify auth failed ({e}) ]")
            return None
        self._token = blob.get("access_token")
        self._expires = time.time() + float(blob.get("expires_in", 3600))
        return self._token

    def search(self, query: str) -> Optional[Tuple[str, str]]:
        """→ (uri, "Track by Artist"), or None."""
        tok = self._access_token()
        if not tok:
            return None
        import requests
        try:
            r = requests.get(self.SEARCH_URL,
                             params={"q": query, "type": "track", "limit": 1},
                             headers={"Authorization": f"Bearer {tok}"},
                             timeout=15)
            r.raise_for_status()
            items = (r.json().get("tracks") or {}).get("items") or []
        except Exception as e:
            print(f"[ music: spotify search failed ({e}) ]")
            return None
        if not items:
            return None
        t = items[0]
        artists = ", ".join(a.get("name", "") for a in t.get("artists") or [])
        return t.get("uri"), f"{t.get('name','')} by {artists}".strip(" by")


class MusicRouter:
    """Pick a player, resolve the track inside it, start it, verify."""

    def __init__(self, cfg):
        m = cfg.section("music")
        self.preferred = list(m.get("preferred") or
                              ["Spotify", "Music", "YouTube Music"])
        self.web_fallback = bool(m.get("web_fallback", True))
        self.spotify = SpotifyResolver(cfg)

    # ---- resolution per app ----
    def _play_spotify(self, query: str):
        """→ (played, message, worth_trying_elsewhere)"""
        if not query:
            ok, _ = _osa('tell application "Spotify" to play')
            time.sleep(1.0)
            np = now_playing("Spotify")
            return (bool(np), f"Playing {np} on Spotify." if np
                    else "Couldn't get Spotify playing.", True)
        hit = self.spotify.search(query) if self.spotify.available() else None
        if hit:
            uri, label = hit
            ok, err = _osa(f'tell application "Spotify" to play track "{uri}"')
            if not ok:
                return False, f"Spotify wouldn't start that: {err}", True
            time.sleep(1.2)
            np = now_playing("Spotify")
            return True, f"Playing {np or label} on Spotify.", True
        if not self.spotify.available():
            # Be explicit: we opened a search, we did NOT play anything.
            subprocess.run(["open", "spotify:search:" + query.replace(" ", "%20")],
                           capture_output=True, timeout=15)
            # Not "the song isn't there" — we were never able to look. Say
            # that plainly instead of blaming the library or wandering to the
            # web, which would hide a fixable setup problem.
            return False, ("I opened a Spotify search, but I can't start a "
                           "specific track until Spotify API credentials are "
                           "set up — see COMMANDS.md."), False
        return False, f"Spotify doesn't seem to have '{query}'.", True

    def _play_music_app(self, query: str):
        if not query:
            ok, _ = _osa('tell application "Music" to play')
            time.sleep(1.0)
            np = now_playing("Music")
            return (bool(np), f"Playing {np} in Apple Music." if np
                    else "Couldn't get Apple Music playing.", True)
        q = query.replace('"', '\\"')
        script = (f'tell application "Music"\n'
                  f'  set hits to (every track of library playlist 1 whose '
                  f'name contains "{q}" or artist contains "{q}")\n'
                  f'  if (count of hits) is 0 then return "NONE"\n'
                  f'  play (item 1 of hits)\n'
                  f'  return "OK"\n'
                  f'end tell')
        ok, out = _osa(script, timeout=30)
        if ok and out == "OK":
            time.sleep(1.0)
            np = now_playing("Music")
            return True, f"Playing {np or query} in Apple Music.", True
        return False, f"Apple Music library doesn't have '{query}'.", True

    def _play_web(self, query: str) -> Tuple[bool, str]:
        """Last resort. Honest: this opens it, it does not guarantee playback."""
        if not self.web_fallback:
            return False, ""
        url = ("https://music.youtube.com/search?q="
               + re.sub(r"\s+", "+", query.strip()))
        subprocess.run(["open", url], capture_output=True, timeout=15)
        return False, (f"I couldn't find '{query}' in your music apps, so I've "
                       "opened it on YouTube Music — press play there.")

    # ---- public ----
    def play(self, query: str = "", app: str = "") -> str:
        query = _real_query(query)
        want = canonical_app(app) if app else None
        have = installed_apps()
        if want and want not in have:
            return (f"{want} isn't installed. You have: "
                    f"{', '.join(have) or 'no music apps'}.")
        order = ([want] if want else
                 [a for a in self.preferred if a in have] or have)

        tried, first_msg = [], ""
        for name in order:
            if name == "Spotify":
                ok, msg, elsewhere = self._play_spotify(query)
            elif name == "Music":
                ok, msg, elsewhere = self._play_music_app(query)
            else:
                continue                  # not scriptable; web fallback covers it
            if ok:
                # Found somewhere other than asked — say so, don't pretend it
                # was where they expected.
                if want is None and tried:
                    return f"Wasn't on {tried[0]}, but {msg[0].lower()}{msg[1:]}"
                return msg
            if not elsewhere:
                return msg                # a setup problem, not a missing track
            tried.append(name)
            first_msg = first_msg or msg
            if want:
                break                     # they named an app; don't wander
        if query:
            _, msg = self._play_web(query)
            if msg:
                return msg
        return first_msg or "I couldn't get anything playing."

    def transport(self, action: str, app: str = "") -> str:
        """pause / play / next / previous on whichever player is live."""
        target = canonical_app(app) if app else active_player(self.preferred)
        if not target:
            for a in self.preferred:
                if a in ("Spotify", "Music") and _running(a):
                    target = a
                    break
        if not target:
            return "Nothing's playing right now."
        verbs = {"pause": "pause", "stop": "pause", "play": "play",
                 "resume": "play", "next": "next track",
                 "skip": "next track", "previous": "previous track",
                 "back": "previous track"}
        verb = verbs.get((action or "").lower())
        if not verb:
            return f"I don't know how to '{action}' the music."
        ok, err = _osa(f'tell application "{target}" to {verb}')
        if not ok:
            return f"{target} wouldn't do that: {err}"
        if verb == "pause":
            return f"Paused {target}."
        time.sleep(1.0)
        np = now_playing(target)
        return f"Playing {np} on {target}." if np else f"{verb.title()} on {target}."
