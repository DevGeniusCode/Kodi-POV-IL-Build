#!/usr/bin/env python3
"""Offline tests of the Wizard's playback notices (resources/libs/system/playback_watch.py). Stdlib only, no Kodi, no network, no waiting.

    python .github/scripts/test_playback_watch.py

Player is a small model of Kodi 21.3's player: a packet queue of 8 s of film that fills first, a file cache behind it, a stall when both
are empty, playback again once the queue is full. The clock is simulated. Hosts, names and tokens below are invented.
"""
import json
import os
import re
import sys
import tempfile
import threading
import types
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
WIZARD = os.path.join(REPO, 'plugin.program.kodipovilwizard')
sys.path.insert(0, WIZARD)
sys.dont_write_bytecode = True

from resources.libs.system import playback_watch as pw  # noqa: E402

URL = 'https://nexus-1.example.st/dl/film.mkv?token=S3cr3t'


class Player:
    """`net(t)` = film seconds received per second. `cache` = the file cache, in seconds of this film."""

    def __init__(self, net, cache=280.0, total=7200.0, position=0.0, live=False):
        self.net, self.cache_max, self.total, self.position, self.live = net, cache, total, position, live
        self.queue = self.cache = 0.0
        self.caching, self.speed, self.audio, self.hung, self.t = True, 1, 0, False, 0.0

    def step(self, dt=0.25):
        room = min(self.total - self.position - self.queue - self.cache, 8.0 - self.queue + self.cache_max - self.cache)
        self.cache += max(0.0, min(self.net(self.t) * dt, room))
        moved = min(self.cache, 8.0 - self.queue)
        self.cache, self.queue = self.cache - moved, self.queue + moved
        self.t += dt
        if self.speed != 1 or self.hung:
            return
        if self.caching:
            self.caching = self.queue < 7.99 and self.position + self.queue < self.total - 0.1
        elif self.queue <= dt:
            self.caching = True
        else:
            self.queue -= dt
            self.position += dt

    def jump(self, position):
        self.position, self.queue, self.cache, self.caching = position, 0.0, 0.0, True

    def probe(self):
        return pw.Probe(self.speed, self.position, self.position + self.queue + self.cache, self.total, self.live, self.audio)


def watch(player, seconds, early=True, events=None, film=None, clock=0.0):
    """Runs the film like PlaybackWatch._watch does. Returns ([(second, kind, rate)], film)."""
    film = film or pw.Decider(player.t + clock, player.t + clock, early)
    alerts, events = [], dict(events or {})
    for second in range(int(player.t) + 1, int(player.t) + int(seconds) + 1):
        for when in [k for k in events if k <= second]:
            events.pop(when)(player)
        for _ in range(4):
            player.step()
        now = second + clock
        film.tick(now, now, player.position)
        if film.wants_probe(now):
            film.feed(now, player.probe())
            if film.wants_caching(now):
                film.feed_caching(now, player.caching)
        kind = film.alert(now)
        if kind:
            alerts.append((second, kind, film.rate(now, pw.SLOW_SPAN)))
            film.shown(now, kind)
    return alerts, film


def kinds(alerts):
    return [kind for _, kind, _ in alerts]


class SlowSource(unittest.TestCase):
    def test_healthy(self):
        for net in (1.2, 3.0, 10.0):
            alerts, film = watch(Player(lambda t: net), 3000)
            self.assertEqual((alerts, film.total_stalls), ([], 0), net)

    def test_a_quarter_of_the_rate(self):
        """Both field logs: about 25 %, long stalls with 8 s of film between them."""
        alerts, _ = watch(Player(lambda t: 0.25, cache=31), 900)
        self.assertEqual(kinds(alerts).count('slow'), 1)
        second, _, rate = next(a for a in alerts if a[1] == 'slow')
        self.assertLess(second, 120)
        self.assertAlmostEqual(rate, 0.25, delta=0.05)

    def test_many_short_stalls(self):
        alerts, film = watch(Player(lambda t: 0.8), 600)
        self.assertIn('slow', kinds(alerts))
        self.assertLess(max(e - s for s, e in film.stalls), pw.LONG_STALL)
        self.assertAlmostEqual(next(a for a in alerts if a[1] == 'slow')[2], 0.8, delta=0.06)

    def test_one_short_stall_is_nothing(self):
        net = lambda t: 0.0 if 100 <= t < 116 else 1.5     # noqa: E731
        alerts, film = watch(Player(net, cache=4), 400, early=False)
        self.assertEqual(alerts, [])
        self.assertEqual(film.total_stalls, 1)

    def test_early_comes_first_and_in_time(self):
        """Fine for five minutes, then the source drops to 25 %."""
        player = Player(lambda t: 5.0 if t < 300 else 0.25, cache=60)
        alerts, _ = watch(player, 900)
        self.assertEqual(kinds(alerts)[:2], ['early', 'slow'])
        drop = 300 + (60 + 8) / 0.75
        self.assertTrue(8 <= drop - alerts[0][0] <= 30, (alerts, drop))
        self.assertGreaterEqual(alerts[1][0] - alerts[0][0], pw.TOAST_GAP)

    def test_early_switched_off(self):
        alerts, _ = watch(Player(lambda t: 5.0 if t < 300 else 0.25, cache=60), 900, early=False)
        self.assertEqual(kinds(alerts), ['slow'])

    def test_a_small_full_cache_is_not_a_falling_one(self):
        """A very heavy file: Kodi's full cache is only 10 s of film."""
        self.assertEqual(watch(Player(lambda t: 3.0, cache=10), 1200)[0], [])

    def test_the_end_of_the_film(self):
        """Everything is loaded and nothing more arrives: not a slow source. (Several lengths: the questions to Kodi are 5 s apart.)"""
        for total in range(400, 406):
            self.assertEqual(watch(Player(lambda t: 4.0, total=total), total + 20)[0], [], total)

    def test_each_notice_once_per_film(self):
        alerts, _ = watch(Player(lambda t: 0.25), 5000)
        self.assertEqual(len(kinds(alerts)), len(set(kinds(alerts))))


class Exceptions(unittest.TestCase):
    def test_pause(self):
        def pause(p): p.speed = 0
        def play(p): p.speed = 1
        alerts, film = watch(Player(lambda t: 2.0), 900, events={100: pause, 500: play})
        self.assertEqual((alerts, film.total_stalls), ([], 0))

    def test_jumps(self):
        events = {n: (lambda p, n=n: p.jump(n * 7.0)) for n in range(60, 400, 12)}
        events[450] = lambda p: p.jump(30.0)
        self.assertEqual(watch(Player(lambda t: 3.0), 700, events=events)[0], [])

    def test_a_jump_into_a_slow_source(self):
        """The first seconds after a jump do not count; what goes on after them does."""
        player = Player(lambda t: 3.0 if t < 200 else 0.2)
        alerts, _ = watch(player, 300, early=False, events={200: lambda p: p.jump(3000.0)})
        self.assertEqual(kinds(alerts), ['slow'])
        self.assertGreaterEqual(alerts[0][0], 200 + pw.SEEK_GRACE + pw.LONG_STALL)

    def test_sleep(self):
        player = Player(lambda t: 2.0)
        _, film = watch(player, 100)
        alerts, film = watch(player, 300, film=film, clock=8 * 3600.0)
        self.assertEqual((alerts, film.total_stalls), ([], 0))

    def test_sleep_seen_by_the_wall_clock_only(self):
        film = pw.Decider(0, 0)
        film.tick(1, 1, 0.0)
        film.tick(2, 5000, 1.0)
        self.assertEqual(film.grace_until, 2 + pw.SEEK_GRACE)

    def test_live_and_no_running_time(self):
        for player in (Player(lambda t: 0.3, live=True), Player(lambda t: 0.3, total=200.0)):
            self.assertEqual(watch(player, 180)[0], [])

    def test_a_growing_stream(self):
        player = Player(lambda t: 0.3, total=1000.0)
        grow = {n: (lambda p: setattr(p, 'total', p.total + 6)) for n in range(5, 600, 6)}
        self.assertEqual(watch(player, 600, events=grow)[0], [])

    def test_audio_change(self):
        film = pw.Decider(0, 0)
        player = Player(lambda t: 3.0)
        watch(player, 60, film=film)
        film.feed(61, player.probe()._replace(audio=1))
        self.assertEqual(film.grace_until, 61 + pw.SEEK_GRACE)

    def test_unreadable_answers(self):
        film = pw.Decider(0, 0)
        for n in range(1, 200):
            film.tick(n, n, 5.0)
            film.feed(n, None)
            self.assertIsNone(film.alert(n))
        for bad in (None, {}, [], {'speed': 1}, {'speed': 1, 'percentage': None, 'cachepercentage': 3}):
            self.assertIsNone(pw.parse_probe(bad))


class StuckPlayer(unittest.TestCase):
    def test_film_loaded_but_not_moving(self):
        alerts, _ = watch(Player(lambda t: 3.0), 300, events={100: lambda p: setattr(p, 'hung', True)})
        self.assertEqual(kinds(alerts), ['freeze'])
        self.assertTrue(111 <= alerts[0][0] <= 116, alerts)

    def test_a_blocked_read_is_the_source_not_the_player(self):
        """Kodi's loop waits for data: not caching, not moving, nothing loaded."""
        film = pw.Decider(0, 0, early=False)
        seen = []
        for n in range(1, 60):
            position = min(n, 30)
            film.tick(n, n, float(position))
            if film.wants_probe(n):
                film.feed(n, pw.Probe(1, position, position + 5.0, 7200.0, False, 0))
                if film.wants_caching(n):
                    film.feed_caching(n, False)
            seen.append(film.alert(n))
        self.assertIn('slow', seen)
        self.assertNotIn('freeze', seen)

    def test_not_confirmed(self):
        player = Player(lambda t: 3.0)
        _, film = watch(player, 100)
        film.not_frozen(100)
        player.hung = True
        self.assertEqual(watch(player, 20, film=film)[0], [])


class Texts(unittest.TestCase):
    def test_size(self):
        self.assertAlmostEqual(pw.advised_size(8.0, 0.25), 1.44)
        for size, rate in ((None, 0.5), (0, 0.5), (8.0, None), (8.0, 1.1), (8.0, 0.0), (1.0, 0.1)):
            self.assertIsNone(pw.advised_size(size, rate), (size, rate))
        for size, text in ((14.9, '14.5GB'), (12.0, '12GB'), (4.59, '4.5GB'), (4.3, '4.3GB'), (2.0, '2GB'), (0.99, '1000MB'), (0.5, '500MB')):
            self.assertEqual(pw.format_size(size), text)

    def test_percent(self):
        for rate, share in ((0.23, 25), (0.02, None), (0.0, None), (0.99, 95), (1.0, None), (None, None)):
            self.assertEqual(pw.percent(rate), share, rate)

    def test_messages(self):
        self.assertEqual(pw.toast_text('slow', 'he', 0.24, 8.0),
                         ('המקור איטי מדי לקובץ הזה', '\u202bמגיע כ-25% מהנדרש (מומלץ עד כ-1.3GB)\u202c'))
        self.assertEqual(pw.toast_text('slow', 'en', 0.24, 8.0)[1], '~25% of needed rate (try up to ~1.3 GB)')
        self.assertEqual(pw.toast_text('slow', 'en', 0.24)[1], 'Receiving about 25% of the rate it needs. Try a smaller file.')
        self.assertEqual(pw.toast_text('early', 'he')[0], 'הטעינה מאטה')
        for language in ('he', 'en', 'fr'):
            for kind in ('early', 'slow', 'freeze'):
                for rate, size in ((None, None), (0.0, 8.0), (0.3, None), (0.3, 8.0), (1.2, 8.0)):
                    text = ' '.join(pw.toast_text(kind, language, rate, size))
                    self.assertNotRegex(text, r'[{}]|None|\b0 ?[GM]B')

    def test_host_only(self):
        self.assertEqual(pw.host_of('https://user:pw@h.example/x?token=1|User-Agent=a'), 'h.example')
        self.assertEqual(pw.host_of('https://[bad'), '?')


class Stop(threading.Event):
    """The runner's stop event, without the waiting (Windows sleeps at least 15 ms per wait, 400 ticks per film)."""

    def wait(self, timeout=None):
        return self.is_set()


class Kodi(unittest.TestCase):
    """PlaybackWatch with a scripted xbmc, on a real thread; the film's clock is simulated."""

    def setUp(self):
        self.model = Player(lambda t: 0.25)
        self.url, self.playing, self.parked, self.settings = URL, True, False, {}
        self.calls, self.log, self.toasts, self.home = [], [], [], {}
        self.stop, case = Stop(), self

        class KodiPlayer:
            def isPlayingVideo(self):
                case.calls.append('isPlayingVideo')
                return case.playing

            def getPlayingFile(self):
                return case.url

            def getTime(self):
                for _ in range(4):
                    case.model.step()
                if case.model.t > 400:
                    case.playing = False
                return case.model.position

        def rpc(text):
            case.calls.append('rpc')
            p = case.model.probe()
            return json.dumps({'result': {
                'speed': p.speed, 'percentage': 100 * p.position / p.total, 'cachepercentage': 100 * p.loaded / p.total, 'live': p.live,
                'totaltime': {'hours': int(p.total // 3600), 'minutes': int(p.total // 60 % 60), 'seconds': int(p.total % 60)},
                'currentaudiostream': {'index': 0}}})

        def cond(text):
            case.calls.append(text)
            return case.model.caching if text == 'Player.Caching' else False

        xbmc = types.ModuleType('xbmc')
        xbmc.Player, xbmc.executeJSONRPC, xbmc.getCondVisibility = KodiPlayer, rpc, cond
        xbmc.getLanguage, xbmc.ISO_639_1 = (lambda form: 'he'), 0
        gui = types.ModuleType('xbmcgui')
        gui.Window = lambda n: types.SimpleNamespace(getProperty=lambda k: case.home.get(k, ''))
        gui.Dialog = lambda: types.SimpleNamespace(notification=lambda *a: case.toasts.append(a))
        vfs = types.ModuleType('xbmcvfs')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        vfs.translatePath = lambda p: self.temp.name
        utils = types.ModuleType('resources.libs.host_repairs.kodi_utils')
        utils.log = lambda msg, level='INFO': case.log.append(msg)
        utils.get_bool = lambda key, default=False: case.settings.get(key, default)
        config = types.ModuleType('resources.libs.common.config')
        config.CONFIG = types.SimpleNamespace(ADDON_ID='plugin.program.kodipovilwizard')
        parent = types.ModuleType('resources.libs.host_repairs')
        parent.__path__, parent.kodi_utils = [], utils
        fake = {'xbmcgui': gui, 'xbmcvfs': vfs, 'resources.libs.host_repairs': parent,
                'resources.libs.host_repairs.kodi_utils': utils, 'resources.libs.common.config': config}
        clock = types.SimpleNamespace(monotonic=lambda: case.model.t, time=lambda: case.model.t)
        for patch in (mock.patch.dict(sys.modules, fake), mock.patch.object(pw, 'xbmc', xbmc), mock.patch.object(pw, 'time', clock),
                      mock.patch.object(pw.PlaybackWatch, '_parked', lambda s: case.parked)):
            patch.start()
            self.addCleanup(patch.stop)
        self.watch = pw.PlaybackWatch(self.stop, types.SimpleNamespace(abortRequested=lambda: False))
        self.addCleanup(self.stop.set)

    def record(self, **values):
        record = dict({'name': 'Film.1080p', 'size': 8.0}, **values)
        with open(os.path.join(self.temp.name, 'movie_1_s0_e0.json'), 'w', encoding='utf-8') as handle:
            json.dump(record, handle)
        self.home.update(pov_picked_source_url=URL, pov_picked_source_name='Film.1080p')

    def play(self):
        self.watch.poll()
        if self.watch._thread:
            self.watch._thread.join(30)
            self.assertFalse(self.watch._thread.is_alive())

    def test_slow_film_with_a_known_size(self):
        self.record()
        self.play()
        slow = [t for t in self.toasts if 'המקור' in t[0]]
        self.assertEqual(len(slow), 1)
        self.assertRegex(slow[0][1], r'כ-25% מהנדרש \(מומלץ עד כ-1\.\dGB\)')
        self.assertIs(slow[0][4], False, 'a notice makes no sound')
        line = next(x for x in self.log if '] slow ' in x)
        self.assertRegex(line, r'host=nexus-1\.example\.st pos=0:\d\d:\d\d stalled=\d+s stalls=\d+ rate=2\d% ahead=\ds size=8\.00GB rec_size=1\.\dGB$')
        self.assertTrue(any('] end ' in x for x in self.log))
        self.assertNotRegex(' '.join(self.log), r'token|S3cr3t|https?:|film\.mkv')
        self.assertFalse(self.watch._broken)

    def test_size_is_never_a_guess(self):
        self.record()
        self.assertEqual(pw.picked_size(URL), 8.0)
        self.assertEqual(pw.picked_size(URL + '|User-Agent=x'), 8.0)
        self.assertIsNone(pw.picked_size('https://other.example/film.mkv'), 'another film (Umbrella, Idan Plus, ...)')
        for bad in ({'size': 0}, {'size': None}, {'size': 'x'}, {'size': 9999}, {'name': 'Another.Film'}):
            self.record(**bad)
            self.assertIsNone(pw.picked_size(URL), bad)
        self.home.clear()
        self.assertIsNone(pw.picked_size(URL))

    def test_no_size(self):
        self.play()
        slow = next(t for t in self.toasts if 'המקור' in t[0])
        self.assertIn('כדאי לבחור קובץ קטן יותר', slow[1])
        self.assertNotIn('size=', ' '.join(self.log))

    def test_a_replay_does_not_repeat(self):
        self.play()
        first = len(self.toasts)
        self.model.position, self.playing = 0.0, True
        self.model.t = 200.0
        self.play()
        self.assertEqual(len(self.toasts), first)

    def test_when_it_stays_quiet(self):
        for name, value in (('playing', False), ('url', 'D:/films/film.mkv'), ('url', 'pvr://channels/1'), ('parked', True),
                            ('settings', {pw.SETTING_ID: False})):
            with self.subTest(name=name, value=value), mock.patch.object(self, name, value):
                self.watch.poll()
                self.assertIsNone(self.watch._thread)
                self.assertNotIn('rpc', self.calls)

    def test_healthy_playback_takes_no_gui_lock(self):
        self.model.net = lambda t: 3.0
        self.play()
        self.assertEqual({c for c in self.calls}, {'isPlayingVideo', 'rpc'})
        self.assertLess(self.calls.count('rpc'), 400 / pw.PROBE_SECONDS + 5)
        self.assertEqual((self.toasts, self.log), ([], []))

    def test_parked_in_the_middle(self):
        self.model.net = lambda t: 3.0
        self.stop = self.watch._stop = threading.Event()        # a real one: this test is about real time
        self.addCleanup(self.stop.set)
        with mock.patch.object(pw, 'TICK', 0.01):
            self.watch.poll()
            self.assertTrue(self.watch._thread.is_alive())
            self.parked = True
            threading.Event().wait(0.1)
            before = len(self.calls)
            threading.Event().wait(0.2)
            self.assertEqual(len(self.calls), before)
            self.stop.set()
            self.watch._thread.join(5)
        self.assertFalse(self.watch._thread.is_alive())

    def test_a_disc_menu_is_not_a_stuck_player(self):
        self.model.net, self.model.hung = (lambda t: 3.0), False
        original = self.model.step

        def step(dt=0.25):
            self.model.hung = self.model.t > 100
            original(dt)
        self.model.step = step
        with mock.patch.object(pw.xbmc, 'getCondVisibility', lambda text: text != 'Player.Caching'):
            self.play()
        self.assertEqual(self.toasts, [])


class Repository(unittest.TestCase):
    def test_settings_are_declared(self):
        root = ET.parse(os.path.join(WIZARD, 'resources', 'settings.xml')).getroot()
        found = {s.get('id'): s.get('default') for s in root.iter('setting') if (s.get('id') or '').startswith('playback_watch')}
        self.assertEqual(found, {pw.SETTING_ID: 'true', pw.SETTING_EARLY: 'true'})

    def test_no_request_and_no_control_of_the_player(self):
        with open(pw.__file__, encoding='utf-8') as handle:
            source = handle.read()
        self.assertIsNone(re.search(r'\b(requests|urlopen|urllib\.request|http\.client|socket|xbmcvfs\.File|executebuiltin)\b'
                                    r'|\.(seekTime|pause|play|stop)\(|Player\.(Seek|PlayPause|SetSpeed)\'', source))

    def test_pov_patch_still_writes_what_the_size_needs(self):
        with open(os.path.join(WIZARD, 'resources', 'libs', 'patches', 'pov_source_remember.py'), encoding='utf-8') as handle:
            source = handle.read()
        for needed in ("setProperty('pov_picked_source_url'", "setProperty('pov_picked_source_name'", "'size': item.get('size'", "source_memory/"):
            self.assertIn(needed, source)

    def test_the_skins(self):
        for skin in ('skin.fentastic', 'skin.estuary', 'skin.povil.nox', 'skin.povil.onyx'):
            with self.subTest(skin=skin):
                window = ET.parse(os.path.join(REPO, skin, 'xml', 'VideoFullScreen.xml')).getroot()
                shown = [v.text for v in window.iter('visible') if 'Player.Caching' in (v.text or '')]
                self.assertEqual(shown, ['Player.Caching',
                                         'Player.Caching + Integer.IsGreaterOrEqual(Skin.TimerElapsedSecs(buffering_hint),8)'])
                timers = ET.parse(os.path.join(REPO, skin, 'xml', 'Timers.xml')).getroot()
                self.assertEqual([t.findtext('start') for t in timers if t.findtext('name') == 'buffering_hint'], ['Player.Caching'])
                for language in ('en_gb', 'he_il'):
                    path = os.path.join(REPO, skin, 'language', 'resource.language.' + language, 'strings.po')
                    with open(path, encoding='utf-8') as handle:
                        self.assertEqual(len(re.findall(r'^msgctxt "#31613"', handle.read(), re.M)), 1)


if __name__ == '__main__':
    unittest.main(verbosity=1)
