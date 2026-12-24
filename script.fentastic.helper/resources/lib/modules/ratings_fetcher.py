# -*- coding: utf-8 -*-
"""The ratings of one title from MDBList: which login to use, what to ask, and when NOT to ask.

service.py's loop calls begin() for the focused title (cheap, no I/O) and runs fetch() on a thread of its own. Nothing here touches
the GUI, and nothing here logs an address, a key, a token or an exception's text (requests puts the whole address in it).

The login comes from the skin string mdblist_api_key:
  MARKER       MDBList is connected in POV (the Wizard's Account Hub writes the marker, never a key). POV's stored login is read
               each time a request is needed. POV alone refreshes it: a refresh replaces both tokens, so a second refresher would
               log POV out.
  other text   the viewer's own MDBList API key.

MDBList allows 1,000 requests a day on a free account, shared by everything that uses the account, so every failure has a pause.
"""
import re
import threading
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

MARKER = "pov_mdblist"
POV_SETTINGS = "special://profile/addon_data/plugin.video.pov/settings.xml"
API_URL = "https://api.mdblist.com/imdb/%s/%s/"
TIMEOUT = (3.05, 4.0)       # bounded: Kodi waits for this thread when it stops the service
IMAGE_PATH = "special://home/addons/skin.fentastic/resources/rating_images/"

MAX_RUNNING = 4             # titles asked for at once (the viewer scrolls faster than a slow network answers)
NO_LOGIN_WAIT = 10          # seconds until POV's login is looked for again
RECHECK = 30                # a title held back by a refused login or a rate limit is looked at again this often, without a request
FIRST_RETRY, MAX_RETRY = 5, 300         # network and server errors: 5, 10, 20 ... seconds per title
FAILURES_IN_A_ROW, OUTAGE_WAIT = 3, 30  # after this many failures in a row nothing is asked for a while
NOT_FOUND_WAIT = 6 * 3600   # MDBList does not know the title
FORBIDDEN_WAIT = 3600       # 403: a blocked account, or a firewall in the way
LIMIT_WAIT, MAX_LIMIT_WAIT = 300, 25 * 3600     # 429 without a usable header; the daily limit resets within a day
MAX_REMEMBERED = 1000

_IMDB_ID = re.compile(r"tt\d{5,12}")
_SHOW_TYPES = ("tvshow", "season", "episode")

# Every property a result sets, so nothing of the previous title is left on the screen. The two popularity fields are always empty:
# MDBList's current API has no such number.
EMPTY = dict.fromkeys(
    ("imdbRating", "imdbImage", "popularRating", "popularImage", "metascore", "metascoreImage", "tomatoMeter", "tomatoImage",
     "tomatoUserMeter", "tomatoUserImage", "tmdbRating", "tmdbImage", "trailer"), "")


def media_types(dbtype):
    """The two media types in the order to try them; the second one only after a 404."""
    return ("show", "movie") if (dbtype or "").lower() in _SHOW_TYPES else ("movie", "show")


def parse_ratings(body):
    """The skin's properties (all of EMPTY's keys) from an MDBList answer."""
    data = dict(EMPTY)
    for rating in body.get("ratings") or []:
        source, value = rating.get("source"), rating.get("value")
        if value is None:
            continue
        if source == "imdb":
            data.update(imdbRating=str(value), imdbImage=IMAGE_PATH + "imdb.png")
        elif source == "metacritic":
            data.update(metascore=str(value), metascoreImage=IMAGE_PATH + "metacritic.png")
        elif source == "tomatoes":
            fresh = rating.get("fresh")         # 1 / 0; Rotten Tomatoes' own line is 60%
            fresh = value > 59 if fresh is None else bool(fresh)
            image = "rtrotten.png" if not fresh else "rtcertified.png" if value > 74 else "rtfresh.png"
            data.update(tomatoMeter=str(value), tomatoImage=IMAGE_PATH + image)
        elif source in ("popcorn", "tomatoesaudience"):     # the audience score: its name today, and in the older API
            data.update(tomatoUserMeter=str(value), tomatoUserImage=IMAGE_PATH + ("popcorn.png" if value > 59 else "popcorn_spilt.png"))
        elif source == "tmdb":
            data.update(tmdbRating=str(value / 10.0), tmdbImage=IMAGE_PATH + "tmdb.png")
    data["trailer"] = body.get("trailer") or ""
    return data


def _read_file(path):
    import xbmcvfs
    handle = xbmcvfs.File(path)
    try:
        return bytes(handle.readBytes())
    finally:
        handle.close()


def read_login(skin_value, read_file=_read_file):
    """('bearer', token), ('apikey', key), or None: not connected, or the file cannot be read right now (POV may be writing it)."""
    if skin_value != MARKER:
        return ("apikey", skin_value) if skin_value else None
    try:
        root = ET.fromstring(read_file(POV_SETTINGS))
    except Exception:
        return None
    values = {node.get("id"): (node.text or "").strip() for node in root.iter("setting")}
    token = values.get("mdblist.token")
    if not token:
        return None
    # POV's own rule: a token without a refresh token is a plain API key
    return ("bearer" if values.get("mdblist.refresh") else "apikey", token)


def _http_get(url, params, headers):
    import requests
    # No redirects: the login must not travel to another address
    return requests.get(url, params=params, headers=headers, timeout=TIMEOUT, allow_redirects=False)


def limit_wait(headers, now):
    """Seconds to stay quiet after a 429: Retry-After (seconds or a date), else X-RateLimit-Reset (a Unix time), else LIMIT_WAIT."""
    wait = None
    after = (headers.get("Retry-After") or "").strip()
    if after:
        try:
            wait = float(after)
        except ValueError:
            try:
                wait = parsedate_to_datetime(after).timestamp() - now
            except (TypeError, ValueError, OverflowError):
                pass
    if wait is None:
        try:
            wait = float(headers.get("X-RateLimit-Reset")) - now
        except (TypeError, ValueError):
            pass
    if wait is None or not 0 < wait < float("inf"):
        wait = LIMIT_WAIT
    return min(max(wait, FIRST_RETRY), MAX_LIMIT_WAIT)


class RatingsFetcher:
    """One per service. begin() and running() belong to the loop, fetch() to its threads."""

    def __init__(self, store, stopping=lambda: False, http_get=_http_get, login=read_login, clock=time.monotonic, wall=time.time,
                 log=lambda message: None):
        self._store = store             # a function that opens the ratings database (MDbList.MDbListAPI)
        self._stopping, self._http_get, self._read_login = stopping, http_get, login
        self._clock, self._wall, self._log = clock, wall, log
        self._lock = threading.Lock()
        self._running = set()
        self._next = {}                 # {IMDb id: when it may be asked for again}
        self._failures = {}             # {IMDb id: network failures so far}
        self._in_a_row = 0
        self._login = None              # the last login used
        self._refused = False           # ... and MDBList answered 401 to it
        self._quiet_until = 0.0         # no request of any title before this moment

    # ------------------------------------------------------------ the loop's side
    def begin(self, imdb_id):
        """True when the caller must run fetch(imdb_id) now. False: it already runs, or it is too early to try again."""
        with self._lock:
            if imdb_id in self._running or len(self._running) >= MAX_RUNNING or self._clock() < self._next.get(imdb_id, 0):
                return False
            self._running.add(imdb_id)
            return True

    def give_up(self, imdb_id):
        """The thread of a begin() could not be started."""
        with self._lock:
            self._running.discard(imdb_id)
            self._next[imdb_id] = self._clock() + FIRST_RETRY

    def running(self, imdb_id):
        with self._lock:
            return imdb_id in self._running

    # ------------------------------------------------------------ the thread's side
    def fetch(self, imdb_id, dbtype, skin_value):
        """The title's ratings, or None (then begin() says when to try again). Never raises."""
        ratings, wait = None, FIRST_RETRY
        try:
            ratings, wait = self._fetch(imdb_id, dbtype, skin_value)
        except Exception as exc:
            self._log("ratings failed: %s" % type(exc).__name__)
            wait = self._failed(imdb_id)
        finally:
            with self._lock:
                if len(self._next) >= MAX_REMEMBERED:
                    now = self._clock()
                    self._next = {key: at for key, at in self._next.items() if at > now}
                    if len(self._next) >= MAX_REMEMBERED:
                        self._next.clear()
                    self._failures.clear()
                if wait:
                    self._next[imdb_id] = self._clock() + wait
                else:
                    self._next.pop(imdb_id, None)
                self._running.discard(imdb_id)
        return ratings

    def _fetch(self, imdb_id, dbtype, skin_value):
        """(ratings or None, seconds until this title may be tried again)."""
        if not _IMDB_ID.fullmatch(imdb_id):
            return None, NOT_FOUND_WAIT
        store = self._store()
        try:
            known = store.get_cached_info(imdb_id)
            if known:
                return dict(EMPTY, **dict(known, popularRating="", popularImage="")), 0
            login = self._read_login(skin_value)
            if not login:
                return None, NO_LOGIN_WAIT
            held = self._held_back(login)
            if held:
                return None, held
            body, wait = self._ask(imdb_id, dbtype, login)
            if body is None:
                return None, wait
            ratings = parse_ratings(body)
            store.insert_or_update_ratings(imdb_id, ratings)
            return ratings, 0
        finally:
            store.close()

    def _held_back(self, login):
        """Seconds this title waits because of an earlier answer to another one, or 0. A new login starts afresh."""
        with self._lock:
            if login != self._login:
                self._login, self._refused, self._quiet_until, self._in_a_row = login, False, 0.0, 0
            if self._refused:
                return RECHECK
            left = self._quiet_until - self._clock()
            return min(left, RECHECK) if left > 0 else 0

    def _ask(self, imdb_id, dbtype, login):
        """(the answer's body or None, seconds until this title may be tried again)."""
        kind, secret = login
        headers, params = {"Accept": "application/json"}, {}
        if kind == "bearer":
            headers["Authorization"] = "Bearer " + secret
        else:
            params["apikey"] = secret
        for media_type in media_types(dbtype):
            if self._stopping():
                return None, FIRST_RETRY
            response = self._http_get(API_URL % (media_type, imdb_id), params, headers)
            status = response.status_code
            if status == 404:
                continue                # not of this type: try the other one, once
            if status == 200:
                body = response.json()
                if not isinstance(body, dict):
                    raise ValueError
                with self._lock:
                    self._in_a_row = 0
                    self._failures.pop(imdb_id, None)
                return body, 0
            self._log("MDBList answered %s" % status)
            if status == 401:
                with self._lock:
                    if login == self._login:
                        self._refused = True        # until the login changes
                return None, RECHECK
            if status in (403, 429):
                return None, self._quiet(login, FORBIDDEN_WAIT if status == 403 else limit_wait(response.headers, self._wall()))
            if status == 400:
                return None, NOT_FOUND_WAIT         # not an id MDBList accepts
            return None, self._failed(imdb_id)
        with self._lock:
            self._in_a_row = 0
        return None, NOT_FOUND_WAIT

    def _quiet(self, login, seconds):
        with self._lock:
            if login == self._login:
                self._quiet_until = max(self._quiet_until, self._clock() + seconds)
        return min(seconds, RECHECK)

    def _failed(self, imdb_id):
        """A network or server error: how long this title waits. Several in a row quieten the others too."""
        with self._lock:
            count = self._failures[imdb_id] = self._failures.get(imdb_id, 0) + 1
            self._in_a_row += 1
            if self._in_a_row >= FAILURES_IN_A_ROW:
                self._quiet_until = max(self._quiet_until, self._clock() + OUTAGE_WAIT)
        return min(MAX_RETRY, FIRST_RETRY * 2 ** min(count - 1, 10))
