# -*- coding: utf-8 -*-
"""Tells the viewer why the picture stopped: a slow source, a source that is getting slow, or a stuck player.

PASSIVE ONLY: no request of its own, no speed test, no pause, no seek. Everything comes from Kodi's own playback state:

    every second        Player.isPlayingVideo / getTime / getPlayingFile   (no GUI lock)
    every 5 s (2 s      JSON-RPC Player.GetProperties, playerid 1          (no GUI lock in Kodi 21.3)
     while stuck)
    only while stuck    getCondVisibility('Player.Caching'), and the menu / seek conditions once before a "stuck" toast (GUI lock)
    once, slow toast    two Home-window properties, for the file's size (GUI lock)

The host-repair runner polls PlaybackWatch from its idle loop (host_repairs/flow/runner.py): one isPlayingVideo() per tick while nothing
plays. A thread lives only while an http(s) video plays; it ends with the playback, with the runner's stop event or with Kodi's abort
request, within about a second. While Kodi installs updates (the park file, provisioning/update_mode.py) it asks Kodi nothing.

What the numbers mean (Kodi 21.3, VideoPlayer.cpp / FileCache.cpp / Application.cpp):
  - `cachepercentage` is the END of the buffered film, in % of the running time: position + (file cache + packet queue) in bytes / file
    size. So `loaded` (seconds) grows by the seconds of film received, and its growth per second of clock is the received rate as a share
    of the file's AVERAGE rate. A scene heavier than the average makes it approximate.
  - A slow source keeps Player.CacheLevel at 0: the packet queue (8 s of film) takes every byte before the file cache can grow. Kodi
    resumes once that queue is full, so a source at 25 % gives stalls of about 24 s with 8 s of film between them.
  - A read that gets no data blocks the player's loop for up to 10 s BEFORE Kodi sets Player.Caching. "Stuck and not caching" is a stuck
    player only when there is film in the buffer; with little film ahead it is the source again.
  - `live` is true for Kodi's own PVR channels only, so a stream without a steady running time is left out of the arithmetic as well.

The file's size: Kodi exposes none for an HTTP stream (List.Fields.All, which Player.GetItem takes, has no `size`; the video bitrate is
0 for MKV). POV's picked source is known, though: patches/pov_source_remember saves its size (GB, as POV's source list shows it) and
names its URL in a window property. picked_size() uses it only when that URL is the one playing; otherwise the toast names no size.

A log line carries the host name only, never a URL (a debrid link holds a token).
"""
import collections
import json
import os
import threading
import time
from urllib.parse import urlsplit

try:
    import xbmc
except ImportError:
    xbmc = None

SETTING_ID = 'playback_watch'
SETTING_EARLY = 'playback_watch_early'

TICK = 1.0
PROBE_SECONDS = 5.0             # JSON-RPC while the film plays
PROBE_STUCK_SECONDS = 2.0       # ... and while it stands still
START_GRACE = 20.0
SEEK_GRACE = 6.0                # after a jump, a resume or an audio change
CLOCK_GAP = 5.0                 # no tick for this long: the device slept
STUCK_SECONDS = 2.0             # a position that stands still this long is a stall
LONG_STALL = 15.0
MANY_STALLS = 3
STALL_WINDOW = 180.0
FREEZE_SECONDS = 12.0
FREEZE_AHEAD = 12.0             # more than the 8 s packet queue: Kodi's file cache has film too
EARLY_AHEAD = 20.0
EARLY_RATE = 0.9
EARLY_SPAN = (20.0, 30.0)       # the rate is measured over at least / at most this long
SLOW_SPAN = (15.0, 60.0)
MIN_TOTAL = 300.0               # trailers and streams without a running time: no arithmetic
END_MARGIN = 15.0
TOAST_GAP = 60.0
TOAST_MS = 9000
HEADROOM = 0.72                 # heavy scenes run well above a file's average rate
MIN_ADVISED_GB = 0.3            # below this no sensible file exists: name no size
MAX_STALL_LINES = 10            # per film, in the log

TEXTS = {
    'he': {
        'early': ('הטעינה מאטה', 'הקובץ מגיע לאט מהנדרש. ייתכן שהצפייה תיעצר לטעינה.'),
        'slow': ('המקור איטי מדי לקובץ הזה', 'הקובץ מגיע לאט מהנדרש. כדאי לבחור קובץ קטן יותר.'),
        'slow_rate': ('המקור איטי מדי לקובץ הזה', 'מגיע כ-{n}% מהקצב הנדרש. כדאי לבחור קובץ קטן יותר.'),
        'slow_size': ('המקור איטי מדי לקובץ הזה', 'מגיע כ-{n}% מהנדרש (מומלץ עד כ-{size})'),
        'freeze': ('הניגון נתקע', 'הסרט טעון אבל לא מתקדם. לחצו על השהיה ואז על ניגון.'),
    },
    'en': {
        'early': ('Loading is slowing down', 'The file is arriving slower than it plays. It may pause to load.'),
        'slow': ('Source too slow for this file', 'The file is arriving slower than it plays. Try a smaller file.'),
        'slow_rate': ('Source too slow for this file', 'Receiving about {n}% of the rate it needs. Try a smaller file.'),
        'slow_size': ('Source too slow for this file', '~{n}% of needed rate (try up to ~{size})'),
        'freeze': ('Playback is stuck', 'The video is loaded but not moving. Press Pause, then Play.'),
    },
}

Probe = collections.namedtuple('Probe', 'speed position loaded total live audio')


# ---- pure helpers ---------------------------------------------------------------------------------------------------------
def percent(rate):
    """The rate for the toast: the nearest 5 %, None when there is nothing honest to say (not measured, about 0, or enough)."""
    if rate is None or rate >= 1.0:
        return None
    value = min(95, int(round(rate * 20)) * 5)
    return value if value >= 5 else None


def advised_size(size, rate):
    """The largest file (GB) this source could have played, with headroom; None when it cannot be told."""
    if not size or percent(rate) is None:
        return None
    advised = size * rate * HEADROOM
    return advised if advised >= MIN_ADVISED_GB else None


def format_size(size, space=''):
    """Rounded DOWN: 0.5 GB steps from 10 GB, 0.1 GB from 1 GB, 50 MB below. No space in Hebrew: with one, right-to-left text would
    show the unit on the wrong side of the number."""
    if size >= 10:
        text, unit = '%.1f' % (int(size * 2) / 2.0), 'GB'
    elif size >= 1:
        text, unit = '%.1f' % (int(size * 10 + 1e-6) / 10.0), 'GB'
    else:
        text, unit = str(int(size * 1024 // 50 * 50)), 'MB'
    return (text[:-2] if text.endswith('.0') else text) + space + unit


def toast_text(kind, language, rate=None, size=None):
    """(heading, message)"""
    texts = TEXTS['he' if language == 'he' else 'en']
    share, advised = percent(rate), advised_size(size, rate)
    if kind == 'slow' and share is not None:
        kind = 'slow_size' if advised else 'slow_rate'
    heading, message = texts[kind]
    if advised:
        message = message.replace('{size}', format_size(advised, '' if language == 'he' else ' '))
    message = message.replace('{n}', str(share))
    if language == 'he':
        message = '\u202b' + message + '\u202c'     # right-to-left even with numbers and Latin letters inside
    return heading, message


def parse_probe(result):
    """A Probe from the `result` of Player.GetProperties, None when unreadable."""
    try:
        clock = result.get('totaltime') or {}
        total = ((clock.get('hours') or 0) * 3600 + (clock.get('minutes') or 0) * 60 + (clock.get('seconds') or 0)
                 + (clock.get('milliseconds') or 0) / 1000.0)
        audio = result.get('currentaudiostream') or {}
        return Probe(int(result['speed']), float(result['percentage']) / 100.0 * total, float(result['cachepercentage']) / 100.0 * total,
                     total, bool(result.get('live')), audio.get('index'))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def host_of(url):
    try:
        return urlsplit(url).hostname or '?'
    except ValueError:
        return '?'


def is_stream(url):
    return url.lower().startswith(('http://', 'https://'))


class Decider(object):
    """One film: samples in, alerts out. No Kodi, no clock of its own (`now` = monotonic seconds, `wall` = time.time())."""

    def __init__(self, now, wall, early=True, done=(), last_toast=None):
        self.early = early
        self.done = set(done)
        self.last_toast = last_toast
        self.stalls = []                # (start, end) of the finished ones
        self.total_stalls = 0
        self.total_stalled = 0.0
        self.probe = None
        self.position = None
        self._tick_at, self._wall_at = now, wall
        self._changed_total_at = None
        self._restart(now, START_GRACE)

    # -- what the caller should ask Kodi next
    def stuck(self, now):
        """Seconds without progress, not counting a grace period."""
        return now - max(self.moved_at, self.grace_until)

    def wants_probe(self, now):
        if self._probe_at is None or (self.paused and self.moved_at > self._probe_at):
            return True
        standing = now - self.moved_at >= STUCK_SECONDS
        if standing and self._probe_at < self.moved_at + STUCK_SECONDS:
            return True
        return now - self._probe_at >= (PROBE_STUCK_SECONDS if standing and not self.paused else PROBE_SECONDS)

    def wants_caching(self, now):
        return not self.paused and not self._ending() and self.stuck(now) >= STUCK_SECONDS

    # -- samples
    def tick(self, now, wall, position):
        """Every second. Returns the (start, end) of a stall that just ended, else None."""
        gap = max(now - self._tick_at, wall - self._wall_at)
        self._tick_at, self._wall_at = now, wall
        if gap > CLOCK_GAP:
            self.stalls = []
            self._restart(now, SEEK_GRACE)
            self.position = position
            return None
        if self.position is None:
            self.position = position
            return None
        step = position - self.position
        if step < -0.5 or step > now - self.moved_at + 3.0:
            ended = self._close_stall(now)
            self._restart(now, SEEK_GRACE)
            self.position = position
            return ended
        if step > 0.2:
            ended = self._close_stall(now)
            self.position, self.moved_at, self.caching = position, now, None
            return ended
        return None

    def feed(self, now, probe):
        """After a wants_probe(). `probe` is None when Kodi's answer could not be read. Returns a stall that just ended, or None."""
        self._probe_at = now
        if probe is None:
            return None
        old, self.probe = self.probe, probe
        if probe.speed != 1:
            ended = self._close_stall(now)
            self.paused = True
            self._loaded.clear()
            return ended
        if self.paused or (old is not None and old.audio != probe.audio):
            ended = self._close_stall(now)
            self._restart(now, SEEK_GRACE)
            self._probe_at = now
            return ended
        if old is not None and old.total and abs(old.total - probe.total) > 2.0:
            self._changed_total_at = now
            self._loaded.clear()
        if self.measurable(now):
            self._loaded.append((now, probe.loaded))
            while now - self._loaded[0][0] > SLOW_SPAN[1]:
                self._loaded.popleft()
        return None

    def feed_caching(self, now, caching):
        """After a wants_caching(): Player.Caching."""
        self.caching = bool(caching)
        ahead = self.ahead(now)
        if self.caching or (ahead is not None and ahead < FREEZE_AHEAD):
            if self._stall_from is None:
                self._stall_from = max(self.moved_at, self.grace_until)

    # -- what is known
    def measurable(self, now):
        """A film with a running time that stays put (a live stream has none, or one that grows)."""
        p = self.probe
        return bool(p and not p.live and p.total >= MIN_TOTAL
                    and (self._changed_total_at is None or now - self._changed_total_at > SLOW_SPAN[1]))

    def ahead(self, now):
        """Seconds of film loaded ahead of the picture, None when unknown."""
        return max(0.0, self.probe.loaded - self.probe.position) if self.measurable(now) else None

    def rate(self, now, span):
        """Film seconds received per second over the last span[1] s; None with less than span[0] s of samples, or once the file's end
        is loaded (nothing more arrives then)."""
        points = [p for p in self._loaded if now - p[0] <= span[1]]
        if len(points) < 2 or points[-1][0] - points[0][0] < span[0] or self._loaded_to_end():
            return None
        return max(0.0, (points[-1][1] - points[0][1]) / (points[-1][0] - points[0][0]))

    def recent(self, now):
        """(number of stalls, seconds stalled) in the last STALL_WINDOW seconds, the running one included."""
        spans = [end - start for start, end in self.stalls if end > now - STALL_WINDOW]
        running = self._running(now)
        if running >= STUCK_SECONDS:
            spans.append(running)
        return len(spans), sum(spans)

    def alert(self, now):
        """'freeze', 'slow', 'early' or None. The caller answers with shown() or, for a freeze it cannot confirm, not_frozen()."""
        if self.paused or now < self.grace_until or self._ending() or not self.measurable(now):
            return None
        if self.last_toast is not None and now - self.last_toast < TOAST_GAP:
            return None
        ahead = self.ahead(now)
        if 'freeze' not in self.done and self.caching is False and ahead >= FREEZE_AHEAD and self.stuck(now) >= FREEZE_SECONDS:
            return 'freeze'
        if 'slow' not in self.done and (self._running(now) >= LONG_STALL or self.recent(now)[0] >= MANY_STALLS):
            return 'slow'
        if self.early and 'early' not in self.done and 'slow' not in self.done and ahead < EARLY_AHEAD \
                and now - self.moved_at < STUCK_SECONDS:
            rate = self.rate(now, EARLY_SPAN)
            if rate is not None and rate < EARLY_RATE:
                return 'early'
        return None

    def shown(self, now, kind):
        self.done.add(kind)
        self.last_toast = now

    def not_frozen(self, now):
        """A disc menu or a jump that is still loading: look again later."""
        self.grace_until = now + 2 * SEEK_GRACE

    # -- internals
    def _restart(self, now, grace):
        self.moved_at = now
        self.grace_until = now + grace
        self.paused = False
        self.caching = None
        self._probe_at = None
        self._stall_from = None
        self._loaded = collections.deque()

    def _running(self, now):
        return now - self._stall_from if self._stall_from is not None else 0.0

    def _close_stall(self, now):
        start, self._stall_from = self._stall_from, None
        if start is None or now - start < STUCK_SECONDS:
            return None
        self.stalls = [s for s in self.stalls if s[1] > now - STALL_WINDOW] + [(start, now)]
        self.total_stalls += 1
        self.total_stalled += now - start
        return start, now

    def _loaded_to_end(self):
        return self.probe.loaded >= self.probe.total - 2.0

    def _ending(self):
        p = self.probe
        return bool(p and p.total and (self.position or 0.0) >= p.total - END_MARGIN)


# ---- Kodi -----------------------------------------------------------------------------------------------------------------
def _log(msg, level='INFO'):
    from resources.libs.host_repairs import kodi_utils
    kodi_utils.log('[PlaybackWatch] ' + msg, level=level)


def _read_probe():
    query = {'jsonrpc': '2.0', 'id': 1, 'method': 'Player.GetProperties', 'params': {'playerid': 1, 'properties': [
        'speed', 'percentage', 'cachepercentage', 'totaltime', 'live', 'currentaudiostream']}}
    try:
        return parse_probe(json.loads(xbmc.executeJSONRPC(json.dumps(query)) or '{}').get('result'))
    except (AttributeError, TypeError, ValueError):
        return None


def picked_size(url, folder=None):
    """The size (GB) of the source POV is playing, None when unknown. Local only: see the module's docstring."""
    try:
        import xbmcgui
        import xbmcvfs
        home = xbmcgui.Window(10000)
        picked, name = home.getProperty('pov_picked_source_url'), home.getProperty('pov_picked_source_name')
        if not name or not picked or picked.split('|', 1)[0] != url.split('|', 1)[0]:
            return None
        if folder is None:
            from resources.libs.common.config import CONFIG
            folder = xbmcvfs.translatePath('special://profile/addon_data/{0}/source_memory/'.format(CONFIG.ADDON_ID))
        newest = max((e for e in os.scandir(folder) if e.name.endswith('.json')), key=lambda e: e.stat().st_mtime)
        with open(newest.path, encoding='utf-8') as handle:
            record = json.load(handle)
        size = float(record.get('size') or 0)
        return size if record.get('name') == name and 0.05 <= size <= 500 else None
    except Exception:
        return None         # no POV, "remember source" switched off, an unreadable record: no size


class PlaybackWatch(object):
    """Owned by the host-repair runner. poll() is called every idle tick and starts the thread when a stream plays."""

    def __init__(self, stop, monitor):
        self._stop = stop
        self._monitor = monitor
        self._thread = None
        self._broken = False
        self._memory = ('', set())      # the last film's URL (in memory only) and its toasts: a replay does not repeat them
        self._last_toast = None

    def poll(self):
        """Never raises."""
        try:
            if self._broken or self._stop.is_set() or (self._thread is not None and self._thread.is_alive()) or self._parked():
                return
            player = xbmc.Player()
            if not player.isPlayingVideo() or not is_stream(player.getPlayingFile()):
                return
            from resources.libs.host_repairs import kodi_utils
            if not kodi_utils.get_bool(SETTING_ID, True):
                return
            self._thread = threading.Thread(target=self._run, args=(player, kodi_utils.get_bool(SETTING_EARLY, True)),
                                            name='povil_playback_watch', daemon=True)
            self._thread.start()
        except Exception:
            pass            # the playback ended between two calls

    @staticmethod
    def _parked():
        from resources.libs.provisioning.update_mode import services_parked
        return services_parked()

    def _run(self, player, early):
        try:
            self._watch(player, early)
        except Exception as err:
            self._broken = True
            _log('stopped until the next Kodi start: {0}: {1}'.format(type(err).__name__, err), 'WARNING')

    def _watch(self, player, early):
        url, film = '', None
        while not self._stop.wait(TICK) and not self._monitor.abortRequested():
            if self._parked():
                continue            # the gap makes the Decider start over
            try:
                if not player.isPlayingVideo():
                    break
                playing, position = player.getPlayingFile(), player.getTime()
            except RuntimeError:
                break               # Kodi: "not playing any file"
            now, wall = time.monotonic(), time.time()
            if playing != url:
                self._summary(url, film)
                if not is_stream(playing):
                    return
                url = playing
                if self._memory[0] != url:
                    self._memory = (url, set())
                film = Decider(now, wall, early, self._memory[1], self._last_toast)
            stall = film.tick(now, wall, position)
            if film.wants_probe(now):
                stall = film.feed(now, _read_probe()) or stall
                if film.wants_caching(now):
                    film.feed_caching(now, xbmc.getCondVisibility('Player.Caching'))
            if stall and film.total_stalls <= MAX_STALL_LINES:
                self._line('stall', url, film, now, length=stall[1] - stall[0])
            kind = film.alert(now)
            if kind == 'freeze' and xbmc.getCondVisibility('VideoPlayer.HasMenu | Player.Seeking | Player.HasPerformedSeek(40)'):
                film.not_frozen(now)
            elif kind:
                self._show(kind, url, film, now)
        self._summary(url, film)

    def _show(self, kind, url, film, now):
        import xbmcgui
        import xbmcvfs
        from resources.libs.common.config import CONFIG
        rate = film.rate(now, SLOW_SPAN)
        size = picked_size(url) if kind == 'slow' else None
        film.shown(now, kind)
        self._last_toast, self._memory = now, (url, film.done)
        self._line(kind, url, film, now, rate=rate, size=size)
        heading, message = toast_text(kind, xbmc.getLanguage(xbmc.ISO_639_1), rate, size)
        icon = xbmcvfs.translatePath('special://home/addons/{0}/icon.jpg'.format(CONFIG.ADDON_ID))
        xbmcgui.Dialog().notification(heading, message, icon, TOAST_MS, False)

    @staticmethod
    def _line(what, url, film, now, length=None, rate=None, size=None):
        count, stalled = film.recent(now)
        seconds = int(film.position or 0)
        parts = [what, 'host=' + host_of(url), 'pos=%d:%02d:%02d' % (seconds // 3600, seconds // 60 % 60, seconds % 60)]
        if length is not None:
            parts.append('length=%ds' % round(length))
        parts += ['stalled=%ds' % round(stalled), 'stalls=%d' % count]
        rate = film.rate(now, SLOW_SPAN) if rate is None else rate
        ahead, advised = film.ahead(now), advised_size(size, rate)
        if rate is not None:
            parts.append('rate=%d%%' % round(rate * 100))
        if ahead is not None:
            parts.append('ahead=%ds' % round(ahead))
        if size:
            parts.append('size=%.2fGB' % size)
        if advised:
            parts.append('rec_size=' + format_size(advised))
        _log(' '.join(parts))

    @staticmethod
    def _summary(url, film):
        """One line when a film that stalled ends."""
        if film is not None and film.total_stalls:
            _log('end host={0} stalls={1} stalled={2}s'.format(host_of(url), film.total_stalls, int(round(film.total_stalled))))
