# -*- coding: utf-8 -*-
"""The viewer's place in a POV film or episode, kept while it plays.

POV saves its resume point once, when a playback ends the ordinary way. A Kodi that crashes, is closed or loses its power
in the middle saves nothing, and the title is missing from "continue watching".

start() is called once per playback (patches_config.py, pov_periodic_bookmark), just before POV's playback loop. That loop
looks at the player about once a second; the same look now also saves the place, once a minute, while it is between POV's
own limits (5% .. 80%) and the video is not paused. POV's save at the stop is unchanged and replaces the last one.

Only the database on this device is written, also when Trakt or MDBList keeps the watch status: no request is sent, and
their id of a saved place is kept (POV clears the place there by it). Once the title is watched, or was left before the
lower limit, a row this module added is removed first, so POV asks neither service to clear a place it never had.

No thread and no wait of its own: when POV's loop ends, this ends.
"""
import time
import weakref

SAVE_S = 60.0
LOCK_WAIT_S = 1         # another reader holds the database: skip this minute, do not hold POV's loop
_KEY = 'db_type = ? AND media_id = ? AND season = ? AND episode = ?'
_UPDATE = 'UPDATE progress SET resume_point = ?, curr_time = ?, last_played = ? WHERE ' + _KEY


class _Place(object):
    def __init__(self, ws, clock):
        self.ws, self.clock = ws, clock
        self.saved_at, self.seen_time = clock(), None
        self.added = None       # (watch-status service, key) of a row that was not there before

    @staticmethod
    def _key(player):
        return (player.mediatype, str(player.tmdb_id), player.season, player.episode)

    def _write(self, service, statements):
        """Runs the statements until one touches a row; its index, or None. SQLite's own journal stays on (POV turns it
        off for speed): a power cut in the middle of a write is the very case this is for."""
        kodi_utils = self.ws.kodi_utils
        dbcon = kodi_utils.database_connect(kodi_utils.get_database(service), timeout=LOCK_WAIT_S, isolation_level=None)
        try:
            for index, (command, values) in enumerate(statements):
                if dbcon.execute(command, values).rowcount > 0:
                    return index
        finally:
            dbcon.close()
        return None

    @staticmethod
    def _inside(player):
        return player.set_resume <= player.current_point < player.set_watched

    def look(self, player):
        """After each of POV's own looks at the player."""
        try:
            moved = self.seen_time is not None and player.curr_time != self.seen_time
            self.seen_time = player.curr_time
            if not moved or player.media_marked or not self._inside(player):
                return
            now = self.clock()
            if now - self.saved_at < SAVE_S or player.monitor.abortRequested():
                return
            self.saved_at = now
            service = self.ws.settings.watched_indicators()
            key = self._key(player)
            percent = str(round((float(player.curr_time) - 5) / float(player.total_time) * 100, 1))
            place, played = str(player.curr_time), self.ws.get_last_played_value(service)
            if self._write(service, ((_UPDATE, (percent, place, played) + key),
                                     (self.ws.SET_BM, key + (percent, place, played, 0, player.title)))) == 1:
                self.added = (service, key)
        except Exception:
            pass

    def before_mark(self, player):
        """Before POV's own last word on this playback."""
        try:
            if self.added and not self._inside(player):
                service, key = self.added
                self.added = None
                self._write(service, ((self.ws.DELETE_BM, key),))
        except Exception:
            pass


def start(player, ws, clock=time.monotonic):
    """Follow this playback. The player is held weakly: it must not outlive POV's own use of it."""
    kind, held, place = type(player), weakref.ref(player), _Place(ws, clock)

    def check_playback_events():
        this = held()
        kind.check_playback_events(this)
        place.look(this)

    def media_watched_marker():
        this = held()
        place.before_mark(this)
        kind.media_watched_marker(this)

    player.check_playback_events = check_playback_events
    player.media_watched_marker = media_watched_marker
