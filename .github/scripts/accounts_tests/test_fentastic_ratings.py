#!/usr/bin/env python3
"""Offline tests of script.fentastic.helper's ratings: the login, the request, the pauses, the loop. Stdlib only, no Kodi, no network.

    python .github/scripts/accounts_tests/test_fentastic_ratings.py

The clock and the answers are scripted. All credentials below are invented.
"""
import collections
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import types
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
LIB = os.path.join(REPO, 'script.fentastic.helper', 'resources', 'lib')
sys.path.insert(0, LIB)
sys.dont_write_bytecode = True

from modules import ratings_fetcher as rf  # noqa: E402

TOKEN, OTHER = 'S3cr3t-token', 'S3cr3t-other'
MOVIE, SHOW = 'tt0133093', 'tt0903747'
IMAGES = os.path.join(REPO, 'skin.fentastic', 'resources', 'rating_images')
# The shape of a live answer (24 Dec 2026)
MATRIX = {'title': 'The Matrix', 'type': 'movie', 'trailer': 'https://www.youtube.com/watch?v=FVI84Dfx2-I', 'ratings': [
    {'source': 'imdb', 'value': 8.7, 'score': 87, 'votes': 2000000, 'url': None}, {'source': 'metacritic', 'value': 73},
    {'source': 'metacriticuser', 'value': None}, {'source': 'trakt', 'value': 87}, {'source': 'tomatoes', 'value': 83, 'fresh': 1},
    {'source': 'popcorn', 'value': 85}, {'source': 'tmdb', 'value': 82}, {'source': 'letterboxd', 'value': 4.2},
    {'source': 'rogerebert', 'value': 3.0}, {'source': 'myanimelist', 'value': None}]}


def pov(**values):
    root = ET.Element('settings', {'version': '2'})
    for key, value in values.items():
        ET.SubElement(root, 'setting', {'id': key.replace('__', '.')}).text = value
    return ET.tostring(root)


class Answer:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def json(self):
        if self.body is None:
            raise ValueError('not JSON ' + TOKEN)
        return self.body


class Store:
    """MDbListAPI without a file."""
    rows = {}
    opened = closed = 0

    def __init__(self):
        Store.opened += 1

    def get_cached_info(self, imdb_id):
        return self.rows.get(imdb_id)

    def insert_or_update_ratings(self, imdb_id, ratings):
        self.rows[imdb_id] = ratings

    def close(self):
        Store.closed += 1


class Login(unittest.TestCase):
    def read(self, data):
        return rf.read_login(rf.MARKER, lambda path: self.assertEqual(path, rf.POV_SETTINGS) or data)

    def test_the_login_of_pov(self):
        self.assertEqual(self.read(pov(mdblist__token=TOKEN, mdblist__refresh='r')), ('bearer', TOKEN))
        self.assertEqual(self.read(pov(mdblist__token=TOKEN, mdblist__refresh='')), ('apikey', TOKEN))
        self.assertEqual(self.read(pov(mdblist__token=TOKEN)), ('apikey', TOKEN))

    def test_no_login(self):
        whole = pov(mdblist__token=TOKEN, mdblist__refresh='r')
        for data in (b'', b'not xml', whole[:-12], pov(), pov(mdblist__token='', mdblist__refresh='r'), b'\xff\xfe\x00'):
            self.assertIsNone(self.read(data), data)
        self.assertIsNone(rf.read_login(rf.MARKER, mock.Mock(side_effect=OSError('locked'))))

    def test_a_manual_key_never_opens_povs_file(self):
        self.assertEqual(rf.read_login('my-key', mock.Mock(side_effect=AssertionError)), ('apikey', 'my-key'))
        self.assertIsNone(rf.read_login('', mock.Mock(side_effect=AssertionError)))


class Parse(unittest.TestCase):
    def test_a_live_answer(self):
        image = lambda name: rf.IMAGE_PATH + name  # noqa: E731
        self.assertEqual(rf.parse_ratings(MATRIX), {
            'imdbRating': '8.7', 'imdbImage': image('imdb.png'), 'metascore': '73', 'metascoreImage': image('metacritic.png'),
            'tomatoMeter': '83', 'tomatoImage': image('rtcertified.png'), 'tomatoUserMeter': '85', 'tomatoUserImage': image('popcorn.png'),
            'tmdbRating': '8.2', 'tmdbImage': image('tmdb.png'), 'popularRating': '', 'popularImage': '',
            'trailer': 'https://www.youtube.com/watch?v=FVI84Dfx2-I'})

    def one(self, field, **rating):
        value = rf.parse_ratings({'ratings': [rating]})[field]
        if value.startswith(rf.IMAGE_PATH):
            self.assertTrue(os.path.isfile(os.path.join(IMAGES, os.path.basename(value))), value)
        return os.path.basename(value)

    def test_tomato_icons(self):
        for value, fresh, image in ((75, 1, 'rtcertified'), (74, 1, 'rtfresh'), (60, 1, 'rtfresh'), (59, 0, 'rtrotten'), (6, 0, 'rtrotten'),
                                    (90, 0, 'rtrotten'), (75, None, 'rtcertified'), (60, None, 'rtfresh'), (59, None, 'rtrotten')):
            self.assertEqual(self.one('tomatoImage', source='tomatoes', value=value, fresh=fresh), image + '.png', (value, fresh))

    def test_both_names_of_the_audience_score(self):
        for source in ('popcorn', 'tomatoesaudience'):
            self.assertEqual(self.one('tomatoUserMeter', source=source, value=60), '60')
            self.assertEqual(self.one('tomatoUserImage', source=source, value=60), 'popcorn.png')
            self.assertEqual(self.one('tomatoUserImage', source=source, value=59), 'popcorn_spilt.png')

    def test_nothing_is_left_of_the_previous_title(self):
        for body in ({}, {'ratings': None, 'trailer': None}, {'ratings': [{'source': 'imdb', 'value': None, 'popular': 3}]}):
            self.assertEqual(rf.parse_ratings(body), rf.EMPTY)
        self.assertEqual(self.one('popularRating', source='imdb', value=8, popular=3), '')

    def test_the_trailer_button_understands_the_address(self):
        with open(os.path.join(LIB, 'modules', 'MDbList.py'), encoding='utf-8') as handle:
            pattern = re.search(r're\.search\(r"(v=[^"]+)"', handle.read()).group(1)
        self.assertEqual(re.search(pattern, rf.parse_ratings(MATRIX)['trailer']).group(1), 'FVI84Dfx2-I')


class Fetch(unittest.TestCase):
    def setUp(self):
        Store.rows, Store.opened, Store.closed = {}, 0, 0
        self.now, self.answers, self.calls, self.logged = 1000.0, [], [], []
        self.login = ('bearer', TOKEN)
        self.fetcher = rf.RatingsFetcher(Store, http_get=self.get, login=lambda skin: self.login, clock=lambda: self.now,
                                         wall=lambda: 5000000.0 + self.now, log=self.logged.append)

    def tearDown(self):
        self.assertEqual(Store.opened, Store.closed)
        self.assertNotIn('S3cr3t', ' '.join(self.logged))
        self.assertNotIn('http', ' '.join(self.logged))

    def get(self, url, params, headers):
        self.calls.append((url, params, headers))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def ask(self, imdb_id=MOVIE, dbtype='movie'):
        """What the loop does for a focused title; 'early' when it is not time yet."""
        return self.fetcher.fetch(imdb_id, dbtype, rf.MARKER) if self.fetcher.begin(imdb_id) else 'early'

    def paths(self):
        return [url.replace('https://api.mdblist.com/imdb/', '') for url, _params, _headers in self.calls]

    def test_bearer_and_key(self):
        self.answers = [Answer(200, MATRIX)]
        self.assertEqual(self.ask()['imdbRating'], '8.7')
        self.login = ('apikey', OTHER)
        self.ask(SHOW, 'tvshow')
        self.assertEqual(self.paths(), ['movie/%s/' % MOVIE, 'show/%s/' % SHOW])
        self.assertEqual((self.calls[0][1], self.calls[0][2]['Authorization']), ({}, 'Bearer ' + TOKEN))
        self.assertEqual(self.calls[1][1], {'apikey': OTHER})
        self.assertNotIn('Authorization', self.calls[1][2])

    def test_the_type_of_the_title(self):
        for dbtype, first in (('movie', 'movie'), ('tvshow', 'show'), ('season', 'show'), ('episode', 'show'), ('', 'movie'), ('video', 'movie')):
            self.assertEqual(rf.media_types(dbtype), (first, {'movie': 'show', 'show': 'movie'}[first]), dbtype)

    def test_one_404_tries_the_other_type(self):
        self.answers = [Answer(404), Answer(200, MATRIX)]
        self.assertEqual(self.ask(SHOW, '')['tmdbRating'], '8.2')
        self.assertEqual(self.paths(), ['movie/%s/' % SHOW, 'show/%s/' % SHOW])

    def test_an_unknown_title_is_not_asked_again(self):
        self.answers = [Answer(404)]
        self.assertIsNone(self.ask())
        for _ in range(500):
            self.now += 0.2
            self.assertEqual(self.ask(), 'early')
        self.assertEqual((len(self.calls), Store.rows), (2, {}))
        self.now += rf.NOT_FOUND_WAIT
        self.ask()
        self.assertEqual(len(self.calls), 4)

    def test_a_bad_id_costs_no_request(self):
        for bad in ('0133093', 'tt', 'tt12/../user', 'nm0000206', 'tt0133093 '):
            self.assertIsNone(self.ask(bad))
            self.assertEqual(self.ask(bad), 'early')
        self.assertEqual((self.calls, Store.opened), ([], 0))

    def test_the_database_comes_first(self):
        Store.rows[MOVIE] = {'imdbRating': '7.1', 'popularRating': '#3', 'popularImage': 'x'}      # as 0.6.26 stored it
        self.login = None
        self.assertEqual(self.ask(), dict(rf.EMPTY, imdbRating='7.1'))
        self.assertEqual(self.calls, [])

    def test_no_login_is_quiet(self):
        self.login = None
        for _ in range(100):
            self.now += 0.45
            self.ask()
        self.assertEqual((self.calls, self.logged), ([], []))
        self.assertLessEqual(Store.opened, 6)
        self.login, self.answers = ('bearer', TOKEN), [Answer(200, MATRIX)]
        self.now += rf.NO_LOGIN_WAIT
        self.assertTrue(self.ask())

    def test_401_waits_for_another_login(self):
        self.answers = [Answer(401)]
        for number in range(200):
            self.now += 60
            self.assertIn(self.ask('tt%07d' % (number + 1)), (None, 'early'))
        self.assertEqual(len(self.calls), 1)
        self.login, self.answers = ('bearer', OTHER), [Answer(200, MATRIX)]
        self.now += rf.RECHECK
        self.assertTrue(self.ask('tt0000001'))
        self.assertEqual(len(self.calls), 2)

    def test_a_late_401_of_the_old_login_does_not_stop_the_new_one(self):
        def slow(url, params, headers):
            self.calls.append(url)
            if len(self.calls) == 1:                    # while it waits, POV refreshes and another title succeeds
                self.login = ('bearer', OTHER)
                self.assertTrue(self.ask(SHOW, 'tvshow'))
                return Answer(401)
            return Answer(200, MATRIX)
        self.fetcher._http_get = slow
        self.assertIsNone(self.ask())
        self.assertTrue(self.ask('tt0111161'))

    def test_429(self):
        for headers, seconds in (({'Retry-After': '120', 'X-RateLimit-Reset': '1'}, 120), ({'X-RateLimit-Reset': '5009000'}, 8000),
                                 ({}, rf.LIMIT_WAIT), ({'Retry-After': 'soon'}, rf.LIMIT_WAIT), ({'X-RateLimit-Reset': '7'}, rf.LIMIT_WAIT),
                                 ({'Retry-After': 'nan'}, rf.LIMIT_WAIT), ({'Retry-After': '99999999'}, rf.MAX_LIMIT_WAIT)):
            with self.subTest(headers=headers):
                self.setUp()
                self.answers = [Answer(429, headers=headers)]
                self.assertIsNone(self.ask())
                self.now += seconds - 1
                self.assertIsNone(self.ask(SHOW, 'tvshow'))         # another title is held back too
                self.assertEqual(len(self.calls), 1)
                self.answers = [Answer(200, MATRIX)]
                self.now += rf.RECHECK
                self.assertTrue(self.ask(SHOW, 'tvshow'))

    def test_retry_after_as_a_date(self):
        from email.utils import formatdate
        self.assertAlmostEqual(rf.limit_wait({'Retry-After': formatdate(5000090, usegmt=True)}, 5000000), 90, delta=1)

    def test_no_hot_loop_after_failures(self):
        for answer in (ConnectionError('https://api.mdblist.com/?apikey=' + TOKEN), Answer(500), Answer(503), Answer(302), Answer(200, None),
                       Answer(200, [])):
            with self.subTest(answer=answer):
                self.setUp()
                self.answers = [answer]
                for _ in range(3000):                               # ten minutes on one title, a cycle every 0.2 s
                    self.now += 0.2
                    self.ask()
                self.assertTrue(4 <= len(self.calls) <= 8, len(self.calls))
                self.assertNotRegex(' '.join(self.logged), 'S3cr3t|http')
                self.assertEqual(Store.rows, {})
                self.answers = [Answer(200, MATRIX)]
                self.now += rf.MAX_RETRY
                self.assertTrue(self.ask())
                self.assertEqual(self.fetcher._failures, {})

    def test_an_outage_quietens_the_other_titles(self):
        self.answers = [ConnectionError()]
        for number in range(50):
            self.now += 0.2
            self.ask('tt%07d' % (number + 1))
        self.assertEqual(len(self.calls), rf.FAILURES_IN_A_ROW)

    def test_403_and_400(self):
        self.answers = [Answer(400)]
        self.assertIsNone(self.ask())
        self.now += 3600
        self.assertEqual(self.ask(), 'early')
        self.answers = [Answer(403)]
        self.ask(SHOW, 'tvshow')
        self.now += 60
        self.ask('tt0111161')
        self.assertEqual(len(self.calls), 2)

    def test_one_request_per_title(self):
        inside, go = threading.Event(), threading.Event()

        def slow(url, params, headers):
            inside.set()
            go.wait(5)
            return Answer(200, MATRIX)
        self.fetcher._http_get = slow
        self.assertTrue(self.fetcher.begin(MOVIE))
        thread = threading.Thread(target=self.fetcher.fetch, args=(MOVIE, 'movie', rf.MARKER))
        thread.start()
        self.assertTrue(inside.wait(5))
        self.assertTrue(self.fetcher.running(MOVIE))
        self.assertFalse(self.fetcher.begin(MOVIE))
        for number in range(rf.MAX_RUNNING - 1):
            self.assertTrue(self.fetcher.begin('tt%07d' % (number + 1)))
        self.assertFalse(self.fetcher.begin(SHOW))
        go.set()
        thread.join(5)
        self.assertFalse(self.fetcher.running(MOVIE))

    def test_give_up_and_stop(self):
        self.assertTrue(self.fetcher.begin(MOVIE))
        self.fetcher.give_up(MOVIE)
        self.assertEqual((self.fetcher.running(MOVIE), self.fetcher.begin(MOVIE)), (False, False))
        self.fetcher._stopping = lambda: True
        self.assertIsNone(self.ask(SHOW, 'tvshow'))
        self.assertEqual(self.calls, [])

    def test_what_is_remembered_is_bounded(self):
        self.answers = [Answer(404)]
        for number in range(rf.MAX_REMEMBERED + 50):
            self.ask('tt%07d' % (number + 1))
        self.assertLessEqual(len(self.fetcher._next), rf.MAX_REMEMBERED)


class Database(unittest.TestCase):
    """The real MDbListAPI on a real file."""

    def test_round_trip(self):
        folder = tempfile.mkdtemp(prefix='povil-ratings-')
        self.addCleanup(shutil.rmtree, folder, True)
        vfs = types.SimpleNamespace(translatePath=lambda path: os.path.join(folder, path.rsplit('/', 1)[1]), exists=lambda path: True)
        with mock.patch.dict(sys.modules, {'xbmc': types.ModuleType('xbmc'), 'xbmcgui': types.ModuleType('xbmcgui'), 'xbmcvfs': vfs}):
            sys.modules.pop('modules.MDbList', None)
            from modules.MDbList import MDbListAPI
        calls = []
        fetcher = rf.RatingsFetcher(MDbListAPI, http_get=lambda *a: calls.append(a) or Answer(200, MATRIX), login=lambda skin: ('apikey', 'k'))
        for _ in range(2):
            self.assertTrue(fetcher.begin(MOVIE))
            self.assertEqual(fetcher.fetch(MOVIE, 'movie', 'k'), rf.parse_ratings(MATRIX))
        self.assertEqual(len(calls), 1)
        os.remove(os.path.join(folder, 'ratings_cache.db'))         # every connection was closed (Windows would refuse)


class Loop(unittest.TestCase):
    """service.py itself, one scripted focus per cycle. Its text is never printed: it holds shared keys."""

    def run_loop(self, focus, answer, skin_string=rf.MARKER):
        """focus: a list of (IMDb id, DBType), one per cycle. (window properties, requests, waits)."""
        props, calls, waits, cycle = collections.defaultdict(dict), [], [], [0]
        folder = tempfile.mkdtemp(prefix='povil-loop-')
        self.addCleanup(shutil.rmtree, folder, True)
        labels = {'Skin.String(mdblist_api_key)': lambda: skin_string, 'ListItem.IMDBNumber': lambda: focus[cycle[0]][0],
                  'ListItem.DBType': lambda: focus[cycle[0]][1]}

        class Monitor:
            def abortRequested(self):
                return cycle[0] >= len(focus)

            def waitForAbort(self, seconds=0):
                for thread in threading.enumerate():
                    if thread is not threading.current_thread() and thread.daemon:
                        thread.join(5)
                waits.append(seconds)
                cycle[0] += 1
                return self.abortRequested()

        class Window:
            def __init__(self, ident):
                self.box = props[ident]

            def getProperty(self, key):
                return self.box.get(key, '')

            def setProperty(self, key, value):
                self.box[key] = value

            def clearProperty(self, key):
                self.box.pop(key, None)

        visible = lambda text: text.startswith('Window.IsVisible') or 'IsVisible(' in text  # noqa: E731
        kodi = {
            'xbmc': types.SimpleNamespace(Monitor=Monitor, log=lambda *a, **k: None, getSkinDir=lambda: 'skin.fentastic', executebuiltin=lambda *a: None,
                                          getInfoLabel=lambda label: labels.get(label, lambda: '')(), getCondVisibility=visible,
                                          LOGDEBUG=0, LOGINFO=1, LOGWARNING=2, LOGERROR=3),
            'xbmcgui': types.SimpleNamespace(Window=Window, getCurrentWindowId=lambda: 10000),
            'xbmcvfs': types.SimpleNamespace(translatePath=lambda path: os.path.join(folder, path.rsplit('/', 1)[1]), exists=lambda path: True,
                                             File=lambda path: mock.Mock(readBytes=lambda: pov(mdblist__token=TOKEN, mdblist__refresh='r'))),
            'xbmcaddon': mock.MagicMock(),
            'requests': types.SimpleNamespace(get=lambda url, **kw: calls.append((url, kw)) or answer),
        }
        path = os.path.join(LIB, 'service.py')
        with mock.patch.dict(sys.modules, kodi):
            sys.modules.pop('modules.MDbList', None)
            with io.open(path, encoding='utf-8') as handle:
                code = compile(handle.read(), 'service.py', 'exec')
            exec(code, {'__name__': '__main__', '__file__': path})
        return props[10000], calls, waits

    def test_ratings_reach_the_window(self):
        props, calls, _waits = self.run_loop([(MOVIE, 'movie')] * 5, Answer(200, MATRIX))
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0][0], calls[0][1]['timeout'], calls[0][1]['allow_redirects']),
                         ('https://api.mdblist.com/imdb/movie/%s/' % MOVIE, rf.TIMEOUT, False))
        self.assertEqual({key: props['fentastic.' + key] for key in rf.EMPTY}, rf.parse_ratings(MATRIX))
        self.assertEqual(json.loads(props['fentastic.cachedRatings.' + MOVIE]), rf.parse_ratings(MATRIX))

    def test_a_failure_is_asked_once_and_the_previous_title_is_cleared(self):
        real = rf._http_get
        answers = {MOVIE: Answer(200, MATRIX), SHOW: Answer(500)}
        seen = []
        with mock.patch.object(rf, '_http_get', lambda url, params, headers: seen.append(url) or answers[url.split('/')[-2]]):
            # RatingsFetcher bound its default at definition time: hand it the scripted one
            with mock.patch.object(rf.RatingsFetcher.__init__, '__defaults__', tuple(
                    rf._http_get if value is real else value for value in rf.RatingsFetcher.__init__.__defaults__)):
                props, _calls, waits = self.run_loop([(MOVIE, 'movie')] * 4 + [(SHOW, 'tvshow')] * 30, None)
        self.assertEqual(len(seen), 2)
        self.assertEqual([props['fentastic.' + key] for key in ('imdbRating', 'tomatoMeter', 'tmdbRating', 'trailer')], [''] * 4)
        self.assertGreater(sum(waits[-25:]) / 25, 0.4)              # the idle pace, not 0.2 s


class OneMarker(unittest.TestCase):
    def test_the_same_text_everywhere(self):
        def text(*parts):
            with open(os.path.join(REPO, *parts), encoding='utf-8') as handle:
                return handle.read()
        wizard = text('plugin.program.kodipovilwizard', 'resources', 'libs', 'accounts_auth', 'fentastic_ratings.py')
        self.assertIn("MARKER = '%s'" % rf.MARKER, wizard)
        self.assertIn('Skin.String(mdblist_api_key),%s)' % rf.MARKER, text('skin.fentastic', 'xml', 'Variables.xml'))
        self.assertIn(rf.MARKER, text('plugin.program.kodipovilwizard', 'resources', 'libs', 'common', 'log_privacy.py'))
        settings = text('skin.fentastic', 'xml', 'SkinSettings.xml')
        self.assertNotIn('$INFO[Skin.String(mdblist_api_key)', settings)
        self.assertIn('<label2>$VAR[MDbListKeyStatusVar]</label2>', settings)


if __name__ == '__main__':
    unittest.main()
