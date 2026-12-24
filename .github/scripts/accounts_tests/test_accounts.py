#!/usr/bin/env python3
"""Offline tests of the Account Hub (backend, phone server and page, TV window logic) and the fixes around it. Stdlib only, no Kodi
and no network (the phone server is asked in memory; one test connects to it over the loopback interface).

    python .github/scripts/accounts_tests/test_accounts.py

Kodi is replaced by small stubs: an add-on's settings are one dict per add-on, saved to a real settings.xml in a temp folder the way
Kodi does it (the whole file on every write). HTTP is a scripted list of answers. All credentials below are invented.
"""
import collections
import ctypes
import hashlib
import http.client
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import xml.etree.ElementTree as ET
import zlib
from unittest import mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
sys.path.insert(0, os.path.join(REPO, 'plugin.program.kodipovilwizard'))
sys.dont_write_bytecode = True

HOME = tempfile.mkdtemp(prefix='povil-accounts-')
PROFILE = os.path.join(HOME, 'userdata')
POV, UMBRELLA, WIZARD = 'plugin.video.pov', 'plugin.video.umbrella', 'plugin.program.kodipovilwizard'
LOG, BUILTINS, WINDOW, STORE, WRITES = [], [], {}, {}, []
HOOKS = {}      # 'set' -> called after every setSetting; 'wait' -> called by Monitor.waitForAbort


FOLDERS = {'special://home/': HOME, 'special://profile/': PROFILE, 'special://masterprofile/': PROFILE,
           'special://temp/': os.path.join(HOME, 'temp'), 'special://xbmc/': os.path.join(HOME, 'xbmc')}


def stored_path(addon_id):
    return os.path.join(FOLDERS['special://profile/'], 'addon_data', addon_id, 'settings.xml')


def flush(addon_id):
    root = ET.Element('settings', {'version': '2'})
    for key, value in STORE.get(addon_id, {}).items():
        ET.SubElement(root, 'setting', {'id': key}).text = value
    os.makedirs(os.path.dirname(stored_path(addon_id)), exist_ok=True)
    with open(stored_path(addon_id), 'wb') as handle:
        handle.write(ET.tostring(root))


def put(addon_id, **values):
    """Store settings (a double underscore in a name is a dot)."""
    STORE.setdefault(addon_id, {}).update({k.replace('__', '.'): v for k, v in values.items()})
    flush(addon_id)


def get(addon_id, key):
    return STORE.get(addon_id, {}).get(key, '')


class Addon:
    def __init__(self, ident=WIZARD):
        self.ident = ident

    def getSetting(self, key):
        return get(self.ident, key)

    def setSetting(self, key, value):
        STORE.setdefault(self.ident, {})[key] = value
        if self.ident != WIZARD:
            WRITES.append((self.ident, key))
        if 'set' in HOOKS:
            HOOKS['set'](self.ident, key)
        flush(self.ident)

    def getAddonInfo(self, key):
        return {'version': '6.12.12', 'id': self.ident}.get(key, '')


class Window:
    def __init__(self, _id=10000):
        pass

    def getProperty(self, key):
        return WINDOW.get(key, '')

    def setProperty(self, key, value):
        WINDOW[key] = value

    def clearProperty(self, key):
        WINDOW.pop(key, None)


class Monitor:
    def abortRequested(self):
        return False

    def waitForAbort(self, seconds=0):
        if 'wait' in HOOKS:
            HOOKS['wait'](seconds)
        return False


def translate(path):
    for prefix, real in FOLDERS.items():
        if path.startswith(prefix):
            return os.path.join(real, *path[len(prefix):].split('/'))
    return path


def module(name, **attrs):
    sys.modules[name] = types.ModuleType(name)
    sys.modules[name].__dict__.update(attrs)


module('xbmc', log=lambda msg, level=0: LOG.append(str(msg)), LOGDEBUG=0, LOGINFO=1, LOGWARNING=2, LOGERROR=3, Monitor=Monitor,
       executebuiltin=lambda command, *a: BUILTINS.append(command), getCondVisibility=lambda c: 'plugin.' in c, sleep=lambda ms: None,
       getSkinDir=lambda: '', getInfoLabel=lambda label: '', getIPAddress=lambda: '192.168.1.20')
module('xbmcaddon', Addon=Addon)
module('xbmcgui', Window=Window, Dialog=mock.MagicMock(), WindowXMLDialog=type('WindowXMLDialog', (Window,), {}), ListItem=lambda label='': mock.MagicMock(),
       INPUT_ALPHANUM=0, ALPHANUM_HIDE_INPUT=2, getCurrentWindowDialogId=lambda: 13000)
module('xbmcvfs', translatePath=translate)
module('xbmcplugin')

from resources.libs.host_repairs import kodi_utils  # noqa: E402

kodi_utils.log = lambda msg, level='INFO', *a, **k: LOG.append(str(msg))
kodi_utils.get_setting = lambda key, default='': get(WIZARD, key) or default
kodi_utils.set_setting = lambda key, value: Addon(WIZARD).setSetting(key, value)

# config.py and logging.py want a whole Kodi; the Hub takes a path, a title and two functions from them
NOTICES = []
module('resources.libs.common.config', CONFIG=types.SimpleNamespace(ADDON_PATH='', ADDONTITLE='Kodi POV IL Wizard'))
module('resources.libs.common.logging', log=lambda msg, level=0: LOG.append(str(msg)), log_notify=lambda title, msg, **k: NOTICES.append(msg))

from resources.libs.accounts_auth import (auth_flows, fentastic_ratings, gemini_bridge, hub, hub_actions, hub_window,  # noqa: E402
                                          mirror_state, phone_server, phone_ui, qr_helper, services, static_mirror)
from resources.libs.common import log_privacy  # noqa: E402
from resources.libs.host_repairs import (addon_settings_safe, mdblist_umbrella_mirror, trakt_umbrella_mirror,  # noqa: E402
                                         umbrella_watch_source)
from resources.libs.profiles import hooks, profile_connections  # noqa: E402

SECRET = 'S3cr3t-Va1ue.of_a~login'


def install(addon_id, present=True):
    folder = os.path.join(HOME, 'addons', addon_id)
    shutil.rmtree(folder, ignore_errors=True)
    if present:
        os.makedirs(os.path.join(folder, 'resources'))
        with open(os.path.join(folder, 'addon.xml'), 'w', encoding='utf-8') as handle:
            handle.write('<addon id="%s" version="6.12.12"/>' % addon_id)
        if addon_id == POV:
            with open(os.path.join(folder, 'resources', 'settings.xml'), 'w', encoding='utf-8') as handle:
                handle.write('<settings><category>%s</category></settings>' % ''.join(
                    '<setting id="%s" type="text" default="app-%s"/>' % (i, i) for i in services.POV_APP_IDS))


class Case(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(PROFILE, ignore_errors=True)
        FOLDERS['special://profile/'] = PROFILE
        os.makedirs(os.path.join(HOME, 'temp'), exist_ok=True)
        for box in (LOG, BUILTINS, WINDOW, STORE, WRITES, HOOKS, NOTICES):
            box.clear()
        install(POV)
        install(UMBRELLA)
        install('service.subtitles.kodipovilai', False)

    def assertNoLeak(self, *values):
        text = '\n'.join(LOG)
        for value in values:
            self.assertNotIn(value, text)


# ------------------------------------------------------------------------------------------------ 1. addon_settings_safe
class SafeSettings(Case):
    def test_rotated_login_is_kept_and_other_settings_are_restored(self):
        put(POV, trakt__token='old-token', trakt__refresh='old-refresh', trakt__expires='100', trakt_user='old-user',
            quality='4K', target='a')

        def another_writer(addon_id, key):
            if key == 'target':
                STORE[POV].update({'trakt.token': 'new-token', 'trakt.refresh': 'new-refresh', 'trakt.expires': '200',
                                   'trakt_user': 'new-user', 'quality': 'SD'})
        HOOKS['set'] = another_writer
        changed, restored, failed = addon_settings_safe.apply(POV, (('target', 'b'),))
        self.assertEqual((changed, restored, failed), (['target'], ['quality'], []))
        self.assertEqual([get(POV, k) for k in ('trakt.token', 'trakt.refresh', 'trakt.expires', 'trakt_user', 'quality')],
                         ['new-token', 'new-refresh', '200', 'new-user', '4K'])
        self.assertNoLeak('old-token', 'new-token', 'old-refresh', 'new-refresh', 'old-user', 'new-user')
        self.assertIn('trakt.token', '\n'.join(LOG))        # the id is logged, the value is not

    def test_every_registered_credential_is_exempt(self):
        for ident in sorted(services.ALL_CREDENTIAL_IDS):
            self.assertTrue(services.is_credential_id(ident), ident)
        for ident in ('tb.enabled', 'tb.expires', 'watched_indicators', 'indicators.alt', 'easynews.enable', 'results.quality',
                      'trakt.sync_refresh_widgets', 'favourite.refreshwidgets'):
            self.assertFalse(services.is_credential_id(ident), ident)

    def test_no_value_in_the_log_when_writes_and_restores_fail(self):
        put(POV, tb__token='', quality='secret-old-quality')

        def stubborn(addon_id, key):
            STORE[POV]['quality'] = 'secret-new-quality'        # comes back as fast as it is restored
            STORE[POV]['tb.token'] = 'secret-other'
        HOOKS['set'] = stubborn
        _changed, restored, failed = addon_settings_safe.apply(POV, (('tb.token', 'secret-wanted'),))
        self.assertEqual((restored, failed), (['quality'], ['tb.token']))
        self.assertIn('could NOT restore quality', '\n'.join(LOG))
        self.assertNotIn('secret-', '\n'.join(LOG))

    def test_no_exception_text_in_the_log(self):
        put(POV, tb__token='')
        with mock.patch.object(Addon, 'setSetting', side_effect=RuntimeError('cannot store secret-wanted')):
            _changed, _restored, failed = addon_settings_safe.apply(POV, (('tb.token', 'secret-wanted'),))
        self.assertEqual(failed, ['tb.token'])
        self.assertIn('RuntimeError', '\n'.join(LOG))
        self.assertNoLeak('secret-wanted')


# ------------------------------------------------------------------------------------------------ 2. log_privacy
class LogPrivacy(unittest.TestCase):
    REQUIRED = ('tb.token torboxtoken ad.token alldebridtoken pm.token premiumizetoken oc.token offcloudtoken rd.token rd.refresh '
                'rd.secret realdebridtoken realdebridrefresh realdebridsecret trakt.token trakt.refresh trakt.client_secret '
                'trakt.user.token trakt.refreshtoken trakt.clientsecret mdblist.token mdblist.refresh mdblist.refresh.token tmdb.token '
                'tmdb.session_id tmdb.v4.accesstoken tmdb.sessionid tmdb.apikey easynews_password easynews.password').split()
    FORMS = ('{i}={v}', '{i} = {v}', "{i}='{v}'", '{i}: {v}', '{i}: "{v}"', '"{i}": "{v}"', "'{i}': '{v}'", '{{"{i}":"{v}","x":1}}',
             "('{i}', '{v}')", '\\"{i}\\": \\"{v}\\"', '<setting id="{i}">{v}</setting>', "<setting id='{i}' default=\"true\">{v}</setting>",
             '<setting id="{i}" value="{v}" />', '<setting value="{v}" id="{i}" />', '<setting id="{i}" type="text" default="{v}" />',
             'GET /x?{i}={v}&y=1')

    def test_every_credential_in_every_form(self):
        ids = sorted(services.ALL_CREDENTIAL_IDS | set(self.REQUIRED))
        self.assertTrue(set(self.REQUIRED) <= services.ALL_CREDENTIAL_IDS)
        for ident in ids:
            for form in self.FORMS:
                line = '2026-12-23 10:00:00.000 T:1 info <general>: ' + form.format(i=ident, v=SECRET) + ' end'
                masked = log_privacy.mask(line)
                self.assertNotIn(SECRET, masked, (ident, form))
                self.assertNotIn('login', masked, (ident, form))
                self.assertIn(ident, masked, (ident, form))
                self.assertTrue(masked.startswith('2026-12-23 10:00:00.000 T:1 info'), (ident, form))

    def test_awkward_passwords(self):
        for line in ('<setting id="easynews_password">pa ss&amp;w"ord, x</setting>', '"easynews.password": "pa ss\\"word, x"',
                     '{"easynews_password": "pa ss,word x"}', "easynews_password='pa ss word, x'", '"trakt.expires": 1766480000'):
            masked = log_privacy.mask(line)
            self.assertNotRegex(masked, r'pa ss|word, x|1766480000', line)

    def test_gemini_keys_and_handoffs(self):
        for key in ('AIza' + 'b' * 22, 'AIza' + 'Sy-_' * 9, 'AQ.Ab8' + 'x' * 40):
            for line in ('key ' + key, 'x-goog-api-key: ' + key, 'gemini_api_key=' + key, '"api_key": "%s"' % key):
                self.assertNotIn(key[8:], log_privacy.mask(line), line)
        token = '0123456789abcdef' * 2
        for line in ('special://temp/gemini_handoff_%s.json' % token,
                     'RunScript(service.subtitles.kodipovilai,action=import_gemini_key,token=%s)' % token):
            self.assertNotIn(token, log_privacy.mask(line), line)

    def test_the_mdblist_key_of_the_skin(self):
        for line in ('Skin.SetString(mdblist_api_key,%s)', 'skin.setstring( mdblist_api_key , %s )', 'Skin.SetString("mdblist_api_key",%s)',
                     'ExecBuiltIn: Skin.SetString(mdblist_api_key,%s) called', '<setting id="mdblist_api_key" type="string">%s</setting>',
                     'mdblist_api_key=%s', 'GET https://api.mdblist.com/imdb/movie/tt1/?apikey=%s', 'Authorization: Bearer %s'):
            self.assertNotIn(SECRET, log_privacy.mask(line % SECRET), line)
        self.assertEqual(log_privacy.mask('Skin.SetString(mdblist_api_key,%s), next' % SECRET).split(')')[1], ', next')
        for line in ('Skin.SetString(mdblist_api_key,pov_mdblist)', 'Skin.SetString(mdblist_api_key,)', 'Skin.SetString(other,value)'):
            self.assertEqual(log_privacy.mask(line), line)

    def test_ordinary_lines_stay(self):
        for line in ('<setting id="results.quality">4K</setting>', 'tb.enabled=true', '"watched_indicators": "2"', '<setting id="tb.token" />',
                     '<setting id="tb.token"></setting>', 'could not set tb.token', 'mirror did not stick (trakt.user.token, trakt.refreshtoken)',
                     'rd.token, rd.refresh are empty', 'CAddonSettings[0@plugin.video.pov]: failed to load value 3 for setting rd.priority'):
            self.assertEqual(log_privacy.mask(line), line)

    def test_a_big_log_is_quick(self):
        text = ('2026-12-23 10:00:00.000 T:1 info <general>: ' + 'a.b_c' * 300 + ' "k": "v" <setting id="x">1</setting>\n') * 1500
        started = time.monotonic()
        log_privacy.mask(text)
        self.assertLess(time.monotonic() - started, 20)


# ------------------------------------------------------------------------------------------------ 3. static_mirror
class StaticMirror(Case):
    def state(self):
        return mirror_state.load(mirror_state.STATIC)

    def test_fills_an_empty_umbrella_and_leaves_the_switch(self):
        put(POV, tb__token='tb-1', tb__account_id='cus_1')
        put(UMBRELLA, torbox__enable='false')
        self.assertEqual(static_mirror.sync()['torbox'], 'filled')
        self.assertEqual((get(UMBRELLA, 'torboxtoken'), get(UMBRELLA, 'torbox.username')), ('tb-1', 'cus_1'))
        self.assertEqual(get(UMBRELLA, 'torbox.enable'), 'false')
        self.assertEqual(static_mirror.sync()['torbox'], 'synced')
        self.assertNoLeak('tb-1', 'cus_1')

    def test_updates_and_clears_only_our_copy(self):
        put(POV, ad__token='one', ad__account_id='dana')
        static_mirror.sync()
        put(POV, ad__token='two')
        self.assertEqual(static_mirror.sync()['alldebrid'], 'updated')
        self.assertEqual(get(UMBRELLA, 'alldebridtoken'), 'two')
        put(POV, ad__token='', ad__account_id='')
        self.assertEqual(static_mirror.sync()['alldebrid'], 'cleared')
        self.assertEqual((get(UMBRELLA, 'alldebridtoken'), get(UMBRELLA, 'alldebridusername')), ('', ''))
        self.assertEqual(self.state(), {})

    def test_never_touches_a_foreign_account(self):
        put(POV, pm__token='mine', pm__account_id='1', oc__token='', oc__account_id='')
        put(UMBRELLA, premiumizetoken='theirs', premiumizeusername='2', offcloudtoken='theirs-too')
        out = static_mirror.sync()
        self.assertEqual((out['premiumize'], out['offcloud']), ('foreign', 'idle'))
        self.assertEqual(WRITES, [])
        # the user replaced our copy inside Umbrella: from now on it is theirs, through a POV disconnect too
        put(UMBRELLA, premiumizetoken='')
        static_mirror.sync()
        put(UMBRELLA, premiumizetoken='their-new-one')
        self.assertEqual(static_mirror.sync()['premiumize'], 'foreign')
        put(POV, pm__token='', pm__account_id='')
        static_mirror.sync()
        self.assertEqual(get(UMBRELLA, 'premiumizetoken'), 'their-new-one')

    def test_a_missing_or_broken_pov_file_is_not_a_disconnect(self):
        put(POV, tb__token='tb-1', tb__account_id='c')
        static_mirror.sync()
        for content in (None, '<settings><setting id="tb.tok', '<settings version="2"><setting id="x">1</setting></settings>'):
            os.remove(stored_path(POV))
            if content:
                with open(stored_path(POV), 'w', encoding='utf-8') as handle:
                    handle.write(content)
                    handle.flush()
            static_mirror.sync()
            if not content:
                flush(POV)
            self.assertEqual(get(UMBRELLA, 'torboxtoken'), 'tb-1')

    def test_a_rebuilt_pov_file_forgets_the_ownership(self):
        put(POV, tb__token='tb-1', tb__account_id='c')
        static_mirror.sync()
        mirror_state.forget_all()
        put(POV, tb__token='', tb__account_id='')
        static_mirror.sync()
        self.assertEqual(get(UMBRELLA, 'torboxtoken'), 'tb-1')

    def test_easynews(self):
        put(POV, easynews_user='dana', easynews_password='hunter2', provider__easynews='true')
        self.assertEqual(static_mirror.sync()['easynews'], 'filled')
        self.assertEqual([get(UMBRELLA, k) for k in ('easynews.user', 'easynews.password', 'easynews.enable')], ['dana', 'hunter2', 'true'])
        with open(mirror_state._path('static'), encoding='utf-8') as handle:
            raw = handle.read()
        self.assertEqual(json.loads(raw), {'easynews': mirror_state.fingerprint('dana')})
        for derived in ('hunter2', 'dana', mirror_state.fingerprint('hunter2'), mirror_state.fingerprint('dana', 'hunter2'),
                        mirror_state.fingerprint('hunter2', 'dana')):
            self.assertNotIn(derived, raw)
        put(UMBRELLA, easynews__enable='false')             # the user turned it off in Umbrella; a new password must not undo that
        put(POV, easynews_password='hunter3')
        self.assertEqual(static_mirror.sync()['easynews'], 'updated')
        self.assertEqual((get(UMBRELLA, 'easynews.password'), get(UMBRELLA, 'easynews.enable')), ('hunter3', 'false'))
        put(POV, easynews_user='', easynews_password='', provider__easynews='false')
        self.assertEqual(static_mirror.sync()['easynews'], 'cleared')
        self.assertEqual((get(UMBRELLA, 'easynews.user'), get(UMBRELLA, 'easynews.password')), ('', ''))

    def test_easynews_of_another_user_stays(self):
        put(POV, easynews_user='dana', easynews_password='a', provider__easynews='true')
        put(UMBRELLA, easynews__user='noa', easynews__password='b')
        self.assertEqual(static_mirror.sync()['easynews'], 'foreign')
        put(POV, easynews_user='', easynews_password='')
        static_mirror.sync()
        self.assertEqual(get(UMBRELLA, 'easynews.user'), 'noa')

    def test_without_umbrella(self):
        put(POV, tb__token='x')
        install(UMBRELLA, False)
        self.assertEqual(static_mirror.sync(), {})
        self.assertEqual(WRITES, [])

    def test_a_failed_write_is_not_recorded(self):
        put(POV, tb__token='x', tb__account_id='c')
        with mock.patch.object(Addon, 'setSetting', lambda self, k, v: None):
            self.assertEqual(static_mirror.sync()['torbox'], 'write_failed')
        self.assertEqual(self.state(), {})


# ------------------------------------------------------------------------------------------------ 4. the OAuth mirrors
class TraktMirror(Case):
    APP = 'pov-app'

    def pov(self, token='t1', refresh='r1', expires='1000', **more):
        put(POV, trakt__token=token, trakt__refresh=refresh, trakt__expires=expires, trakt_user='dana', trakt__client_id=self.APP,
            trakt__client_secret='app-secret', **more)

    def umbrella(self, token, refresh, expires, app=APP):
        put(UMBRELLA, **{'trakt__user__token': token, 'trakt__refreshtoken': refresh, 'trakt__token__expires': expires,
                         'trakt__authed__clientid': app, 'trakt__clientid': app, 'traktuserkey__customenabled': 'true'})

    def pair(self, addon=UMBRELLA):
        keys = ('trakt.user.token', 'trakt.refreshtoken') if addon == UMBRELLA else ('trakt.token', 'trakt.refresh')
        return tuple(get(addon, k) for k in keys)

    def test_first_copy_and_a_later_login(self):
        waits = []
        HOOKS['wait'] = waits.append
        self.pov()
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'mirrored')
        self.assertEqual(self.pair(), ('t1', 'r1'))
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'unchanged')
        self.pov('t2', 'r2', '2000')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'mirrored')
        self.assertEqual((self.pair(), waits), (('t2', 'r2'), []))      # our own copy is replaced without the wait
        self.assertNoLeak('t1', 'r1', 't2', 'r2', 'app-secret')

    def test_mid_write_waits_three_seconds_and_adopts_the_finished_pair(self):
        self.pov()
        trakt_umbrella_mirror.mirror()
        put(UMBRELLA, trakt__user__token='t2')                  # Umbrella refreshed: the token is in, the rest is on its way
        waits = []

        def finish(seconds):
            waits.append(seconds)
            put(UMBRELLA, trakt__refreshtoken='r2', trakt__token__expires='2000.5')
        HOOKS['wait'] = finish
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'adopted')
        self.assertEqual((waits, self.pair(), self.pair(POV), get(POV, 'trakt.expires')), ([3], ('t2', 'r2'), ('t2', 'r2'), '2000.5'))

    def test_a_pair_still_half_written_is_not_overwritten(self):
        self.pov()
        trakt_umbrella_mirror.mirror()
        put(UMBRELLA, trakt__user__token='t2')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'umbrella_newer')
        self.assertEqual((self.pair(), self.pair(POV)), (('t2', 'r1'), ('t1', 'r1')))

    def test_only_a_strictly_later_pov_login_replaces_umbrellas(self):
        self.pov(expires='1000')
        for expires in ('1000', '1000.0', '5000'):
            self.umbrella('own', 'own-r', expires, app='umbrella-app')
            self.assertEqual(trakt_umbrella_mirror.mirror(), 'umbrella_newer')
            self.assertEqual(self.pair(), ('own', 'own-r'))
        self.umbrella('own', 'own-r', '999', app='umbrella-app')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'mirrored')

    def test_shutdown_during_the_wait_writes_nothing(self):
        self.pov(expires='9999')
        self.umbrella('own', 'own-r', '10')
        WRITES.clear()
        with mock.patch.object(Monitor, 'waitForAbort', lambda self, seconds=0: True):
            self.assertEqual(trakt_umbrella_mirror.mirror(), 'aborted')
        self.assertEqual(WRITES, [])

    def test_a_disconnect_empties_our_copy(self):
        self.pov()
        trakt_umbrella_mirror.mirror()
        self.assertEqual(get(UMBRELLA, 'indicators.alt'), '')
        put(UMBRELLA, indicators__alt='1', scrobble__source='1', indicators='Trakt', scrobble='Trakt')
        WINDOW['umbrella.trakt.access_token'] = 't1'
        self.pov('', '', '')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'disconnected')
        self.assertEqual(self.pair(), ('', ''))
        self.assertEqual([get(UMBRELLA, k) for k in ('trakt.isauthed', 'trakt.clientid', 'traktuserkey.customenabled', 'indicators.alt',
                                                     'scrobble.source', 'indicators')], ['false', '', 'false', '0', '0', 'Local'])
        self.assertNotIn('umbrella.trakt.access_token', WINDOW)
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'no_token')

    def test_a_disconnect_leaves_umbrellas_own_login(self):
        self.pov()
        trakt_umbrella_mirror.mirror()
        self.umbrella('own', 'own-r', '9000', app='umbrella-app')
        self.pov('', '', '')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'no_token')
        self.assertEqual(self.pair(), ('own', 'own-r'))

    def test_a_lost_pov_file_is_not_a_disconnect(self):
        self.pov()
        trakt_umbrella_mirror.mirror()
        STORE[POV].clear()
        os.remove(stored_path(POV))
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'no_token')
        self.assertEqual(self.pair(), ('t1', 'r1'))

    def test_the_placeholder_refresh_token(self):
        self.pov(refresh='1')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'incomplete')
        self.assertEqual(self.pair(), ('', ''))
        self.pov()
        self.umbrella('t9', '1', '9000')
        self.assertEqual(trakt_umbrella_mirror.mirror(), 'umbrella_newer')      # neither adopted nor overwritten
        self.assertEqual(self.pair(POV), ('t1', 'r1'))

    def test_only_a_fingerprint_is_stored(self):
        self.pov()
        trakt_umbrella_mirror.mirror()
        with open(mirror_state._path('trakt'), encoding='utf-8') as handle:
            self.assertEqual(json.load(handle), {'pair': mirror_state.fingerprint('t1', 'r1')})

    def test_mdblist_reclaim_after_a_connect(self):
        put(POV, mdblist__token='m1', mdblist__refresh='mr')
        put(UMBRELLA, indicators__alt='0', scrobble__source='0')
        self.assertEqual(mdblist_umbrella_mirror.mirror(), 'mirrored')
        self.assertEqual((get(UMBRELLA, 'mdblist.token'), get(UMBRELLA, 'mdblist.refresh.token'), get(UMBRELLA, 'indicators.alt')), ('m1', '', '3'))
        put(UMBRELLA, indicators__alt='0')
        self.assertEqual(mdblist_umbrella_mirror.mirror(), 'unchanged')
        self.assertEqual(mdblist_umbrella_mirror.mirror(reclaim=True), 'mirrored')
        self.assertEqual(get(UMBRELLA, 'indicators.alt'), '3')


# ------------------------------------------------------------------------------------------------ 5. auth_flows
class Web:
    """Scripted answers: {'METHOD url-prefix': [(status, body), ...]}; the last answer repeats. Records every request."""

    def __init__(self, routes):
        self.routes, self.calls = {k: list(v) for k, v in routes.items()}, []

    def __call__(self, method, url, headers=None, json_body=None, form=None):
        self.calls.append((method, url, headers or {}, json_body if json_body is not None else form))
        key = max((k for k in self.routes if ('%s %s' % (method, url)).startswith(k)), key=len, default=None)
        if key is None:
            raise AssertionError('unexpected request %s %s' % (method, url))
        answers = self.routes[key]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


DEVICE = {'device_code': 'DEV-SECRET', 'user_code': 'ABCD', 'verification_url': 'https://site/device', 'verification_uri': 'https://site/device',
          'expires_in': 600, 'interval': 5}


class AuthFlows(Case):
    """The waiting is replaced: _wait() only records its seconds, so a whole login runs in milliseconds."""

    def setUp(self):
        super().setUp()
        self.waits = []

        def wait(stop, seconds):
            self.waits.append(seconds)
            if stop.is_set():
                raise auth_flows.Cancelled
            time.sleep(0.001)
        self.enter(mock.patch.object(auth_flows, '_wait', wait))
        self.engine = auth_flows.Engine()

    def enter(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def login(self, service_id, routes, secrets=()):
        web = Web(routes)
        self.enter(mock.patch.object(auth_flows, 'http', web))
        first = self.engine.start(service_id)
        seen = [first]
        deadline = time.monotonic() + 10
        while seen[-1]['state'] not in auth_flows.FINAL and time.monotonic() < deadline:
            seen.append(self.engine.status(first['session']))
            time.sleep(0.0005)
        for view in seen:
            self.assertEqual(set(view), {'state', 'verification_url', 'verification_url_complete', 'user_code', 'error', 'error_text',
                                         'account', 'needs_watched_choice', 'session', 'service', 'name', 'expires_in'})
            for secret in ('DEV-SECRET',) + tuple(secrets):
                self.assertNotIn(secret, json.dumps(view))
        self.assertNoLeak('DEV-SECRET', 'https://', *secrets)
        return seen[-1], web

    def test_torbox(self):
        base = 'https://api.torbox.app/v1/api/user/'
        view, web = self.login('torbox', {
            'GET ' + base + 'auth/device/start?app=POV%2F6.0': [(200, {'success': True, 'data': {
                'device_code': 'DEV-SECRET', 'code': 'ABCD', 'verification_url': 'https://torbox.app/oauth/device?app=POV',
                'friendly_verification_url': 'https://tor.box/link', 'expires_in': 600, 'interval': 5}})],
            'POST ' + base + 'auth/device/token': [(400, {'success': False, 'error': 'DEVICE_CODE_NOT_USED'}), auth_flows.AuthError('network'),
                                                   (400, {'error': 'DEVICE_CODE_NOT_USED'}), (200, {'success': True, 'data': {'access_token': 'TB-TOKEN'}})],
            'GET ' + base + 'me': [(200, {'data': {'customer': 'cus_7'}})]}, ['TB-TOKEN'])
        self.assertEqual((view['state'], view['account'], view['user_code']), ('connected', 'cus_7', ''))
        self.assertEqual((get(POV, 'tb.token'), get(POV, 'tb.account_id')), ('TB-TOKEN', 'cus_7'))
        self.assertEqual((get(UMBRELLA, 'torboxtoken'), get(UMBRELLA, 'torbox.username')), ('TB-TOKEN', 'cus_7'))
        self.assertEqual(len([c for c in web.calls if c[0] == 'POST']), 4)

    def test_torbox_expired(self):
        base = 'https://api.torbox.app/v1/api/user/'
        view, _web = self.login('torbox', {
            'GET ' + base: [(200, {'data': {'device_code': 'DEV-SECRET', 'code': 'A', 'verification_url': 'https://torbox.app/x'}})],
            'POST ' + base: [(400, {'error': 'DEVICE_CODE_EXPIRED'})]})
        self.assertEqual((view['state'], view['error'], get(POV, 'tb.token')), ('expired', 'expired', ''))

    def test_alldebrid(self):
        base = 'https://api.alldebrid.com/v4/'
        view, _web = self.login('alldebrid', {
            'GET ' + base + 'pin/get': [(200, {'data': {'pin': 'PIN1', 'check_url': base + 'pin/check?check=DEV-SECRET&pin=PIN1',
                                                        'user_url': 'https://alldebrid.com/pin/?pin=PIN1', 'base_url': 'https://alldebrid.com/pin/', 'expires_in': 600}})],
            'GET ' + base + 'pin/check': [(200, {'data': {'activated': False}}), (200, {'data': {'activated': True, 'apikey': 'AD-KEY'}})],
            'GET ' + base + 'user': [(200, {'data': {'user': {'username': 'dana'}}})]}, ['AD-KEY'])
        self.assertEqual((view['state'], get(POV, 'ad.token'), get(UMBRELLA, 'alldebridusername')), ('connected', 'AD-KEY', 'dana'))
        self.assertEqual(self.waits[:2], [5, 5])

    def test_premiumize(self):
        view, web = self.login('premiumize', {
            'POST https://www.premiumize.me/token': [(200, dict(DEVICE)), (400, {'error': 'authorization_pending'}), (200, {'access_token': 'PM-TOKEN'})],
            'GET https://www.premiumize.me/api/account/info': [(200, {'customer_id': 123456})]}, ['PM-TOKEN'])
        self.assertEqual((view['state'], view['account'], get(POV, 'pm.token')), ('connected', '123456', 'PM-TOKEN'))
        self.assertEqual(web.calls[0][3], {'client_id': '384733001', 'response_type': 'device_code'})
        self.assertEqual(web.calls[1][3], {'client_id': '384733001', 'code': 'DEV-SECRET', 'grant_type': 'device_code'})

    def offcloud(self, *answers):
        return self.login('offcloud', {
            'POST https://offcloud.com/oauth/device/code': [(200, dict(DEVICE, verification_uri_complete='https://offcloud.com/activate?c=ABCD'))],
            'POST https://offcloud.com/oauth/token': list(answers),
            'GET https://offcloud.com/api/account/info?key=OC-TOKEN': [(200, {'user_id': 'u1'})]}, ['OC-TOKEN'])

    def test_offcloud_slow_down(self):
        view, _web = self.offcloud((400, {'error': 'authorization_pending'}), (400, {'error': 'slow_down'}), (400, {'error': 'slow_down'}),
                                   (200, {'access_token': 'OC-TOKEN'}))
        self.assertEqual((view['state'], self.waits[:4]), ('connected', [5, 5, 10, 15]))

    def test_offcloud_expired_and_denied(self):
        view, _web = self.offcloud((400, {'error': 'expired_token'}))
        self.assertEqual((view['state'], get(POV, 'oc.token')), ('expired', ''))
        view, _web = self.offcloud((400, {'error': 'access_denied'}))
        self.assertEqual((view['state'], view['error']), ('denied', 'denied'))

    def real_debrid(self, service_id, host):
        return self.login(service_id, {
            'GET %s/oauth/v2/device/code?client_id=X245A4XAIBGVM&new_credentials=yes' % host: [
                (200, dict(DEVICE, direct_verification_url='https://real-debrid.com/authorize?x=1'))],
            'GET %s/oauth/v2/device/credentials' % host: [(403, {'error': 'action_pending'}), (200, {'client_id': 'OWN-ID', 'client_secret': 'OWN-SECRET'})],
            'POST %s/oauth/v2/token' % host: [(200, {'access_token': 'RD-TOKEN', 'refresh_token': 'RD-REFRESH', 'expires_in': 86400}), (400, {'error': 'used'})],
            'GET %s/rest/1.0/user' % host: [(503, {}), (200, {'username': 'dana'})]}, ['OWN-SECRET', 'RD-TOKEN', 'RD-REFRESH'])

    def test_real_debrid_pov(self):
        view, web = self.real_debrid('realdebrid', 'https://app.real-debrid.com')
        self.assertEqual((view['state'], view['account']), ('connected', 'dana'))
        self.assertEqual([get(POV, 'rd.' + k) for k in ('client_id', 'secret', 'token', 'refresh', 'account_id')],
                         ['OWN-ID', 'OWN-SECRET', 'RD-TOKEN', 'RD-REFRESH', 'dana'])
        exchange = [c for c in web.calls if c[0] == 'POST']
        self.assertEqual(len(exchange), 1)          # the code is exchanged once, although the account name needed two tries
        self.assertEqual(exchange[0][3], {'client_id': 'OWN-ID', 'client_secret': 'OWN-SECRET', 'code': 'DEV-SECRET',
                                          'grant_type': 'http://oauth.net/grant_type/device/1.0'})
        self.assertEqual(get(UMBRELLA, 'realdebridtoken'), '')      # never shared: the pair rotates

    def test_real_debrid_umbrella(self):
        view, web = self.real_debrid('realdebrid_umbrella', 'https://api.real-debrid.com')
        self.assertEqual(view['state'], 'connected')
        self.assertEqual([get(UMBRELLA, k) for k in services.BY_ID['realdebrid_umbrella'][UMBRELLA]['credentials']],
                         ['RD-TOKEN', 'RD-REFRESH', 'OWN-SECRET', 'OWN-ID', 'dana'])
        self.assertTrue(all('api.real-debrid.com' in c[1] for c in web.calls))
        self.assertEqual((get(POV, 'rd.token'), WINDOW['umbrella.updateSettings']), ('', 'true'))

    def trakt_routes(self):
        return {'POST https://auth.trakt.tv/oauth/device/code': [(200, dict(DEVICE))],
                'POST https://auth.trakt.tv/oauth/device/token': [(400, {}), (429, {}), (200, {
                    'access_token': 'TR-TOKEN', 'refresh_token': 'TR-REFRESH', 'created_at': 1000, 'expires_in': 86400})],
                'GET https://api.trakt.tv/users/me': [(200, {'username': 'dana'})]}

    def test_trakt(self):
        view, web = self.login('trakt', self.trakt_routes(), ['TR-TOKEN', 'TR-REFRESH', 'app-trakt.client_secret'])
        self.assertEqual((view['state'], view['needs_watched_choice']), ('connected', False))
        self.assertEqual([get(POV, k) for k in ('trakt.token', 'trakt.refresh', 'trakt.expires', 'trakt_user', 'trakt_indicators_active',
                                                'watched_indicators')], ['TR-TOKEN', 'TR-REFRESH', '87400', 'dana', 'true', '1'])
        self.assertEqual(web.calls[0][3], {'client_id': 'app-trakt.client_id', 'client_secret': 'app-trakt.client_secret'})   # POV's defaults
        self.assertEqual(self.waits[:3], [5, 5, 10])

    def test_trakt_next_to_mdblist_asks_for_a_choice(self):
        put(POV, mdblist__token='m', mdblist__refresh='mr', mdbl_indicators_active='true', watched_indicators='2')
        view, _web = self.login('trakt', self.trakt_routes(), ['TR-TOKEN'])
        self.assertTrue(view['needs_watched_choice'])
        self.assertEqual(get(POV, 'watched_indicators'), '2')       # unchanged until the user answers
        self.assertEqual(auth_flows.set_watched_source('trakt'), {'pov': True, 'umbrella': False})      # install a login there first
        self.assertEqual([get(POV, k) for k in ('watched_indicators', 'trakt_indicators_active', 'mdbl_indicators_active')], ['1', 'true', 'true'])

    def test_trakt_code_used_up(self):
        routes = self.trakt_routes()
        routes['POST https://auth.trakt.tv/oauth/device/token'] = [(410, {})]
        self.assertEqual(self.login('trakt', routes)[0]['state'], 'expired')
        routes['POST https://auth.trakt.tv/oauth/device/token'] = [(418, {})]
        self.assertEqual(self.login('trakt', routes)[0]['state'], 'denied')

    def test_mdblist(self):
        view, web = self.login('mdblist', {
            'POST https://api.mdblist.com/oauth/device-authorization/': [(200, dict(DEVICE))],
            'POST https://api.mdblist.com/oauth/token/': [(400, {'error': 'authorization_pending'}),
                                                          (200, {'access_token': 'MD-TOKEN', 'refresh_token': 'MD-REFRESH', 'expires_in': 100})],
            'GET https://api.mdblist.com/user': [(200, {'user_id': 1, 'username': 'dana'})]}, ['MD-TOKEN', 'MD-REFRESH'])
        self.assertEqual((view['state'], get(POV, 'mdblist.refresh'), get(POV, 'watched_indicators')), ('connected', 'MD-REFRESH', '2'))
        self.assertAlmostEqual(int(get(POV, 'mdblist.expires')), time.time() + 100, delta=5)
        self.assertEqual(web.calls[0][3], {'client_id': 'app-mdblist.client_id', 'scope': 'write'})
        self.assertEqual((get(UMBRELLA, 'mdblist.token'), get(UMBRELLA, 'mdblist.refresh.token')), ('MD-TOKEN', ''))

    def test_tmdb(self):
        base = 'https://api.themoviedb.org'
        shown = []
        real_show = auth_flows.Session.show
        self.enter(mock.patch.object(auth_flows.Session, 'show', lambda s, flow: (real_show(s, flow), shown.append(s.public()))))
        view, web = self.login('tmdb', {
            'POST %s/4/auth/request_token' % base: [(200, {'success': True, 'request_token': 'REQ'})],
            'POST %s/4/auth/access_token' % base: [(422, {'success': False}), (200, {'success': True, 'access_token': 'TM-TOKEN', 'account_id': 'acc4'})],
            'POST %s/3/authentication/session/convert/4' % base: [(200, {'success': True, 'session_id': 'TM-SESSION'})],
            'GET %s/3/account?session_id=TM-SESSION' % base: [(200, {'id': 77, 'username': 'dana'})]}, ['TM-TOKEN', 'TM-SESSION', 'app-tmdb_read_token'])
        self.assertEqual((view['state'], view['account']), ('connected', 'dana'))
        self.assertEqual([get(POV, 'tmdb.' + k) for k in ('token', 'account_id', 'session_id', 'session_account_id', 'username')],
                         ['TM-TOKEN', 'acc4', 'TM-SESSION', '77', 'dana'])
        self.assertEqual(shown[0]['verification_url'], 'https://www.themoviedb.org/auth/access?request_token=REQ')
        self.assertTrue(all(c[1].startswith(base) for c in web.calls))
        self.assertNoLeak('REQ', 'themoviedb.org', 'tinyurl')
        with open(auth_flows.__file__, encoding='utf-8') as handle:
            self.assertNotRegex(handle.read(), r'tinyurl\.com|qrserver')

    def test_cancel_and_restart(self):
        def answer(method, url, headers=None, json_body=None, form=None):
            return (200, dict(DEVICE)) if 'response_type' in json_body else (400, {'error': 'authorization_pending'})
        self.enter(mock.patch.object(auth_flows, 'http', answer))
        first = self.engine.start('premiumize')
        second = self.engine.start('premiumize')            # one login per service: the first one ends
        self.assertTrue(self.engine.cancel(second['session']))
        for view in (first, second):
            deadline = time.monotonic() + 5
            while self.engine.status(view['session'])['state'] not in auth_flows.FINAL and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertEqual(self.engine.status(view['session'])['state'], 'cancelled')
        self.assertEqual((get(POV, 'pm.token'), self.engine.status('no-such-id'), self.engine.cancel('no-such-id')), ('', None, False))

    def test_an_answer_without_the_expected_fields(self):
        view, _web = self.login('premiumize', {'POST https://www.premiumize.me/token': [(200, {'odd': 'DEV-SECRET'})]})
        self.assertEqual((view['state'], view['error']), ('failed', 'internal'))
        view, _web = self.login('premiumize', {'POST https://www.premiumize.me/token': [(500, {})]})
        self.assertEqual((view['state'], view['error']), ('failed', 'refused'))

    def test_the_wait_has_an_end(self):
        now = [0.0]
        self.enter(mock.patch.object(auth_flows.time, 'monotonic', lambda: now[0]))
        self.enter(mock.patch.object(auth_flows, '_wait', lambda stop, seconds: now.__setitem__(0, now[0] + seconds)))
        self.enter(mock.patch.object(auth_flows, 'http', Web({'POST https://www.premiumize.me/token': [
            (200, dict(DEVICE, expires_in=999999)), (400, {'error': 'authorization_pending'})]})))
        session = auth_flows.Session('premiumize')
        self.engine._run(session, auth_flows.Premiumize('premiumize'))
        self.assertEqual(session.public()['state'], 'expired')
        self.assertLessEqual(now[0], auth_flows.MAX_WAIT + 5)

    def test_missing_addons_and_unsupported(self):
        install(UMBRELLA, False)
        self.assertEqual(self.engine.start('realdebrid_umbrella')['error'], 'umbrella_missing')
        install(POV, False)
        self.assertEqual(self.engine.start('trakt')['error'], 'pov_missing')
        self.assertEqual(self.engine.start('gemini')['error'], 'unsupported')
        self.assertEqual(self.engine.start('easynews')['error'], 'unsupported')

    def test_easynews(self):
        self.assertEqual(auth_flows.save_easynews(' ', 'x')['error'], 'missing_fields')
        out = auth_flows.save_easynews(' dana ', 'hunter2')
        self.assertEqual((out['state'], out['account']), ('connected', 'dana'))
        self.assertNotIn('hunter2', json.dumps(out))
        self.assertEqual([get(POV, k) for k in ('easynews_user', 'easynews_password', 'provider.easynews')], ['dana', 'hunter2', 'true'])
        self.assertEqual([get(UMBRELLA, k) for k in ('easynews.user', 'easynews.password', 'easynews.enable')], ['dana', 'hunter2', 'true'])
        out = auth_flows.disconnect_service('easynews')
        self.assertEqual((out['state'], get(POV, 'easynews_password'), get(POV, 'provider.easynews')), ('disconnected', '', 'false'))
        self.assertEqual([get(UMBRELLA, k) for k in ('easynews.user', 'easynews.password', 'easynews.enable')], ['', '', 'false'])
        self.assertNoLeak('hunter2')

    def test_watched_choice(self):
        self.assertFalse(auth_flows.needs_watched_source_choice('trakt'))
        self.assertFalse(auth_flows.needs_watched_source_choice('torbox'))
        put(POV, trakt__token='t', trakt__refresh='r', mdblist__token='m', mdblist__refresh='mr')
        self.assertTrue(auth_flows.needs_watched_source_choice('trakt'))
        self.assertTrue(auth_flows.needs_watched_source_choice('mdblist'))
        put(UMBRELLA, trakt__user__token='t', mdblist__token='m', indicators__alt='1', scrobble__source='1')
        umbrella_watch_source.settle({'indicators.alt': '1', 'scrobble.source': '1'})
        self.assertEqual(auth_flows.set_watched_source('mdblist'), {'pov': True, 'umbrella': True})
        self.assertEqual([get(POV, 'watched_indicators')] + [get(UMBRELLA, k) for k in ('indicators.alt', 'indicators', 'scrobble.source', 'scrobble')],
                         ['2', '3', 'MDBList', '3', 'MDBList'])
        auth_flows.set_watched_source('trakt')
        mdblist_umbrella_mirror.mirror()
        mdblist_umbrella_mirror.mirror(reclaim=True)
        self.assertEqual((get(POV, 'watched_indicators'), get(UMBRELLA, 'indicators.alt')), ('1', '1'))       # the choice outlives the mirrors
        with self.assertRaises(ValueError):
            auth_flows.set_watched_source('simkl')

    def test_disconnect_trakt(self):
        put(POV, trakt__token='TR-TOKEN', trakt__refresh='r', trakt__expires='1000', trakt_user='dana', watched_indicators='1', trakt__client_id='c', trakt__client_secret='s')
        trakt_umbrella_mirror.mirror()
        self.assertEqual(get(UMBRELLA, 'trakt.user.token'), 'TR-TOKEN')
        WINDOW['umbrella.trakt.access_token'] = 'TR-TOKEN'
        web = Web({'POST https://auth.trakt.tv/oauth/revoke': [(200, {})]})
        self.enter(mock.patch.object(auth_flows, 'http', web))
        out = auth_flows.disconnect_service('trakt')
        self.assertEqual((out['state'], out['revoked']), ('disconnected', True))
        self.assertEqual(web.calls[0][3], {'token': 'TR-TOKEN', 'client_id': 'c', 'client_secret': 's'})
        self.assertEqual([get(POV, k) for k in ('trakt.token', 'trakt.refresh', 'trakt.expires', 'trakt_user', 'watched_indicators')], ['', '', '', '', '0'])
        self.assertEqual((get(POV, 'trakt.client_id'), get(UMBRELLA, 'trakt.user.token')), ('c', ''))
        self.assertNotIn('umbrella.trakt.access_token', WINDOW)
        self.assertNoLeak('TR-TOKEN')

    def test_disconnect_tmdb_in_two_parts_even_when_the_first_fails(self):
        put(POV, tmdb__token='TM-TOKEN', tmdb__session_id='TM-SESSION', tmdb__account_id='a', tmdb__username='dana', tmdb__session_account_id='7')
        web = Web({'DELETE https://api.themoviedb.org/3/authentication/session': [auth_flows.AuthError('network')],
                   'DELETE https://api.themoviedb.org/4/auth/access_token': [(200, {'success': True})]})
        self.enter(mock.patch.object(auth_flows, 'http', web))
        out = auth_flows.disconnect_service('tmdb')
        self.assertEqual((out['state'], out['revoked'], [c[3] for c in web.calls]),
                         ('disconnected', False, [{'session_id': 'TM-SESSION'}, {'access_token': 'TM-TOKEN'}]))
        self.assertFalse(any(get(POV, k) for k in services.BY_ID['tmdb'][POV]['credentials']))

    def test_disconnect_mdblist_only_empties_our_copy(self):
        for refresh, left in (('', ''), ('own-refresh', 'm')):
            put(POV, mdblist__token='m', mdblist__refresh='mr')
            put(UMBRELLA, mdblist__token='m', mdblist__refresh__token=refresh)
            auth_flows.disconnect_service('mdblist')
            self.assertEqual((get(POV, 'mdblist.token'), get(UMBRELLA, 'mdblist.token')), ('', left))

    def test_disconnect_real_debrid_keeps_the_other_login(self):
        put(POV, rd__token='a', rd__refresh='b', rd__secret='c', rd__client_id='d', rd__account_id='e')
        put(UMBRELLA, realdebridtoken='u', realdebridrefresh='v')
        auth_flows.disconnect_service('realdebrid')
        self.assertFalse(any(get(POV, k) for k in services.BY_ID['realdebrid'][POV]['credentials']))
        self.assertEqual(get(UMBRELLA, 'realdebridtoken'), 'u')
        auth_flows.disconnect_service('realdebrid_umbrella')
        self.assertEqual(get(UMBRELLA, 'realdebridtoken'), '')

    def test_the_silent_cache_route_needs_the_patch(self):
        self.assertFalse(auth_flows.clear_pov_cache('trakt'))       # an unpatched POV would open its own window
        path = os.path.join(HOME, 'addons', POV, 'resources', 'lib', 'modules')
        os.makedirs(path)
        with open(os.path.join(path, 'myservices.py'), 'w', encoding='utf-8') as handle:
            handle.write('authorize = pov_myservices.get_authorize_override(authorize)')
        self.assertTrue(auth_flows.clear_pov_cache('tmdb'))
        self.assertEqual(BUILTINS, ['RunPlugin(plugin://plugin.video.pov/?mode=myservices&clear_cache=tmdblist&silent=1)'])


# ------------------------------------------------------------------------------------------------ FENtastic's ratings
class Fentastic(Case):
    """accounts_auth/fentastic_ratings: the marker in the skin string mdblist_api_key."""
    KEY, MARK = 'mdblist_api_key', 'pov_mdblist'

    def setUp(self):
        super().setUp()
        self.skin, self.string = 'skin.fentastic', ''
        xbmc = sys.modules['xbmc']

        def builtin(command, *_args):
            BUILTINS.append(command)
            if command == 'Skin.Reset(%s)' % self.KEY:
                self.keep('')
            elif command.startswith('Skin.SetString(%s,' % self.KEY):
                self.keep(command.split(',', 1)[1][:-1])
        for name, value in (('getSkinDir', lambda: self.skin), ('executebuiltin', builtin),
                            ('getInfoLabel', lambda label: self.string if label == 'Skin.String(%s)' % self.KEY else '')):
            patcher = mock.patch.object(xbmc, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def keep(self, value):
        self.string = value
        put('skin.fentastic', **{self.KEY: value})

    def test_set_and_clear(self):
        self.assertEqual((fentastic_ratings.sync(), self.string), ('idle', ''))
        put(POV, mdblist__token=SECRET, mdblist__refresh='r')
        self.assertEqual((fentastic_ratings.sync(), self.string), ('set', self.MARK))
        self.assertEqual((fentastic_ratings.sync(), len(BUILTINS)), ('unchanged', 1))
        put(POV, mdblist__token='', mdblist__refresh='')
        self.assertEqual((fentastic_ratings.sync(), self.string), ('cleared', ''))
        self.assertNoLeak(SECRET)
        self.assertNotIn(SECRET, ' '.join(BUILTINS))

    def test_a_manual_key_is_never_touched(self):
        self.keep(SECRET)
        for token in ('t', ''):
            put(POV, mdblist__token=token)
            self.assertEqual((fentastic_ratings.sync(), self.string), ('manual', SECRET))
        self.assertEqual(BUILTINS, [])
        self.assertNoLeak(SECRET)

    def test_only_under_fentastic(self):
        put(POV, mdblist__token='t')
        for skin in ('skin.estuary', 'skin.povil.nox', 'skin.arctic.fuse.3', ''):
            self.skin = skin
            self.assertEqual((fentastic_ratings.sync(), fentastic_ratings.state(True)), ('inactive', ''))
        self.assertEqual(BUILTINS, [])

    def test_a_skin_that_is_still_loading(self):
        put(POV, mdblist__token='t')
        put('skin.fentastic', mdblist_api_key=SECRET)       # Kodi answers '' although the viewer has a key
        self.assertEqual((fentastic_ratings.sync(), BUILTINS), ('unknown', []))

    def test_unreadable_settings_decide_nothing(self):
        self.keep(self.MARK)
        put(POV, mdblist__token='t')
        with open(stored_path(POV), 'w') as handle:
            handle.write('<settings><sett')
        self.assertEqual((fentastic_ratings.sync(), self.string), ('unknown', self.MARK))

    def test_pov_removed(self):
        self.keep(self.MARK)
        install(POV, False)
        self.assertEqual((fentastic_ratings.sync(), self.string), ('cleared', ''))

    def test_no_gui_call_while_updates_are_installed(self):
        put(POV, mdblist__token='t')
        flag = os.path.join(HOME, 'temp', 'addon_update_window.flag')
        open(flag, 'w').close()
        self.addCleanup(lambda: os.path.exists(flag) and os.remove(flag))
        with mock.patch.object(sys.modules['xbmc'], 'getSkinDir', side_effect=AssertionError):
            self.assertEqual((fentastic_ratings.sync(), fentastic_ratings.state(True)), ('unknown', ''))
        os.utime(flag, (1, 1))                              # left by a Kodi that was killed
        self.assertEqual(fentastic_ratings.sync(), 'set')

    def test_login_and_disconnect_without_umbrella(self):
        install(UMBRELLA, False)
        put(POV, mdblist__token='t', mdblist__refresh='r')
        auth_flows._mirror('torbox', connected=True)
        self.assertEqual(self.string, '')
        auth_flows._mirror('mdblist', connected=True)
        self.assertEqual(self.string, self.MARK)
        self.assertEqual(auth_flows.disconnect_service('mdblist')['state'], 'disconnected')
        self.assertEqual(self.string, '')

    def test_sync_now(self):
        install(UMBRELLA, False)
        put(POV, mdblist__token='t')
        self.assertEqual((hub.sync_message(hub.sync_all_now())[0], self.string), (True, self.MARK))
        self.keep('my-key')
        good, text = hub.sync_message(hub.sync_all_now())
        self.assertTrue(good and 'ידני' in text and 'my-key' not in text)
        self.keep('')
        put(POV, mdblist__token='')
        self.assertIn('MDBList', hub.sync_message(hub.sync_all_now())[1])
        self.skin = 'skin.estuary'
        self.assertEqual(hub.sync_message(hub.sync_all_now()), (False, 'Umbrella לא מותקן, אין מה לסנכרן'))

    def test_the_start_up_step_and_the_loop(self):
        from resources.libs.host_repairs.flow import startup_pass, umbrella_steps
        install(UMBRELLA, False)
        put(POV, mdblist__token='t')
        umbrella_steps._maybe_sync_fentastic_ratings()
        self.assertEqual(self.string, self.MARK)
        with mock.patch.object(fentastic_ratings, 'sync', side_effect=RuntimeError):
            umbrella_steps._maybe_sync_fentastic_ratings()          # never ends the pass
        for module_, text in ((startup_pass, '_maybe_sync_fentastic_ratings,\n'), (umbrella_steps, '                _maybe_sync_fentastic_ratings()\n')):
            with open(module_.__file__, encoding='utf-8') as handle:
                self.assertIn(text, handle.read())

    def test_what_the_screens_say(self):
        put(POV, mdblist__token='t', mdblist_user='dana')
        for value, state, text in (('', 'off', 'לא מוגדר'), (self.MARK, 'pov', 'דרך POV'), (SECRET, 'manual', 'מפתח ידני')):
            self.string = value
            row = services.inspect('mdblist')
            self.assertEqual(row['fentastic'], state)
            self.assertIn(text, row['fentastic_label'])
            self.assertNotIn(SECRET, json.dumps(row))
            sent = {key: row[key] for key in phone_server.SERVICE_FIELDS}
            self.assertEqual(sent['fentastic_label'], row['fentastic_label'])
            for installed in (True, False):
                install(UMBRELLA, installed)
                props = hub_window.row_props(services.inspect('mdblist'))
                self.assertIn(text, props['umbrella'] + props['account'])
                self.assertIn('dana', props['account'])
        self.assertEqual({row['fentastic'] for row in services.inspect_all() if row['id'] != 'mdblist'}, {''})
        put(POV, mdblist__token='')
        self.string = self.MARK
        self.assertEqual(services.inspect('mdblist')['fentastic'], 'off')
        self.assertNotIn('FENtastic:', str(hub_window.row_props(services.inspect('mdblist'))))
        self.assertIn('s.fentastic_label', PhonePage.PAGE)

    def test_a_config_update_keeps_the_string(self):
        with open(os.path.join(REPO, 'userdata', 'config_policy.json'), encoding='utf-8') as handle:
            entry = next(f for f in json.load(handle)['files'] if f['dest'].endswith('skin.fentastic/settings.xml'))
        self.assertEqual((entry['update'], entry['exclude_ids']), ('merge_id', [self.KEY]))


# ------------------------------------------------------------------------------------------------ POV's own refresh
class PovRefresh(unittest.TestCase):
    """check_accounts_schema: FENtastic's ratings depend on POV refreshing its MDBList login in the background."""
    API = ("def mdbl_refresh():\n set_setting('mdblist.token', a)\n set_setting('mdblist.refresh', b)\n"
           "def mdbl_expires():\n if late: mdbl_refresh()\n"
           "def mdbl_sync_activities(force_update=False, init_callback=None):\n if init_callback is True: mdbl_expires()\n")
    ENTRY = "class SyncMonitorService:\n def run(self):\n  self.mdbl_sync_activities(init_callback=True)\n"

    @classmethod
    def setUpClass(cls):
        path = os.path.join(REPO, '.github', 'scripts', 'check_accounts_schema.py')
        spec = importlib.util.spec_from_file_location('check_accounts_schema', path)
        cls.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.checker)

    def test_each_link_is_watched(self):
        gaps = self.checker.mdblist_refresh_gaps
        self.assertEqual(gaps(self.API, self.ENTRY), [])
        for old, new in (("'mdblist.refresh'", "'x'"), ('late: mdbl_refresh()', 'late: pass'), ('True: mdbl_expires()', 'True: pass')):
            self.assertEqual(len(gaps(self.API.replace(old, new), self.ENTRY)), 1, old)
        self.assertEqual(len(gaps(self.API, self.ENTRY.replace('init_callback=True', ''))), 1)
        self.assertEqual(len(gaps('', '')), 4)

    def test_the_reference_copy(self):
        root = os.path.join(REPO, '_reference_addons', POV)
        if not os.path.isdir(root):
            self.skipTest('_reference_addons/ is not in this checkout; the daily check reads the live POV')
        addon = self.checker.LocalAddon(POV)
        self.assertEqual(self.checker.mdblist_refresh_gaps(addon.read(self.checker.MDBLIST), addon.read(self.checker.ENTRY)), [])


class RealWait(unittest.TestCase):
    def test_a_cancel_ends_the_wait_within_a_second(self):
        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        started = time.monotonic()
        with self.assertRaises(auth_flows.Cancelled):
            auth_flows._wait(stop, 30)
        self.assertLess(time.monotonic() - started, 1)


class PovHook(Case):
    """patches/pov_myservices: what mode=myservices does with each address."""

    def run_route(self, query):
        from resources.libs.patches import pov_myservices
        cache = types.ModuleType('modules.cache')
        cache.clear_cache = lambda name, silent=False: calls.append((name, silent))
        calls = []
        modules = types.ModuleType('modules')
        modules.cache = cache
        BUILTINS.clear()
        with mock.patch.dict(sys.modules, {'modules': modules, 'modules.cache': cache}), mock.patch.object(sys, 'argv', ['p', '1', query]):
            pov_myservices.get_authorize_override(lambda: calls.append('native'))()
        return calls, list(BUILTINS)

    def test_routes(self):
        hub = ['RunPlugin(plugin://plugin.program.kodipovilwizard/?mode=account_hub)']
        self.assertEqual(self.run_route('?mode=myservices'), ([], hub))
        self.assertEqual(self.run_route('?mode=myservices&pov_native=1'), (['native'], []))
        self.assertEqual(self.run_route('?mode=myservices&clear_cache=trakt&silent=1'), ([('trakt', True)], []))
        self.assertEqual(self.run_route('?mode=myservices&clear_cache=list&silent=1'), ([], []))     # would wipe POV's main cache
        with mock.patch.object(sys.modules['xbmc'], 'getCondVisibility', lambda c: False):
            self.assertEqual(self.run_route('?mode=myservices'), (['native'], []))

    def test_every_cache_name_is_allowed(self):
        from resources.libs.patches import pov_myservices
        self.assertEqual({s[POV]['cache'] for s in services.SERVICES if POV in s}, set(pov_myservices.ACCOUNT_CACHES))


# ------------------------------------------------------------------------------------------------ services
class Status(Case):
    def test_states(self):
        put(POV, tb__token='x', tb__account_id='cus', tb__enabled='false', ad__token='k', easynews_password='p')
        put(UMBRELLA, alldebridtoken='k', torboxtoken='other')
        rows = {r['id']: r for r in services.inspect_all()}
        self.assertEqual((rows['torbox']['state'], rows['torbox']['state_label'], rows['torbox']['account'], rows['torbox']['umbrella']),
                         ('connected_disabled', 'מחובר, כבוי', 'cus', 'other_account'))
        self.assertEqual((rows['alldebrid']['state'], rows['alldebrid']['umbrella']), ('connected', 'synced'))
        self.assertEqual((rows['easynews']['state'], rows['trakt']['state']), ('disconnected', 'disconnected'))
        self.assertEqual(rows['gemini']['state'], 'unavailable')
        WINDOW[services.GEMINI_PROPERTY] = 'true'
        self.assertEqual(services.inspect('gemini')['state'], 'connected')

    def test_no_credential_in_a_status(self):
        for addon_id in (POV, UMBRELLA):
            accounts = {s[addon_id]['account'] for s in services.SERVICES if addon_id in s}
            put(addon_id, **{i.replace('.', '__'): 'name' if i in accounts else SECRET for i in services.credential_ids(addon_id)})
        self.assertNotIn(SECRET, json.dumps(services.inspect_all()))

    def test_umbrella_row_only_with_umbrella(self):
        self.assertIn('realdebrid_umbrella', services.visible_ids())
        install(UMBRELLA, False)
        self.assertNotIn('realdebrid_umbrella', services.visible_ids())


# ------------------------------------------------------------------------------------------------ 6. qr_helper
class Qr(Case):
    MATRIX = [[(x * y + x) % 3 == 0 for x in range(21)] for y in range(21)]

    def test_png(self):
        self.assertNotIn('PIL', sys.modules)
        data = qr_helper.png_from_matrix(self.MATRIX, border=4, target=480)
        self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
        width, height, depth, colour = struct.unpack('>IIBB', data[16:26])
        scale = 480 // 29
        self.assertEqual((width, height, depth, colour), (29 * scale, 29 * scale, 8, 2))        # 8-bit RGB
        chunks, at = {}, 8
        while at < len(data):
            size, tag = struct.unpack('>I4s', data[at:at + 8])
            body = data[at + 8:at + 8 + size]
            self.assertEqual(struct.unpack('>I', data[at + 8 + size:at + 12 + size])[0], zlib.crc32(tag + body) & 0xffffffff)
            chunks[tag], at = body, at + 12 + size
        self.assertEqual(list(chunks), [b'IHDR', b'IDAT', b'IEND'])
        pixels = zlib.decompress(chunks[b'IDAT'])
        self.assertEqual(len(pixels), height * (3 * width + 1))
        for y, row in enumerate(self.MATRIX):
            for x, cell in enumerate(row):
                line = ((y + 4) * scale + scale // 2) * (3 * width + 1)
                at = line + 1 + 3 * ((x + 4) * scale + scale // 2)
                self.assertEqual(pixels[at:at + 3], b'\x00' * 3 if cell else b'\xff' * 3)
        self.assertNotIn('PIL', sys.modules)

    def test_unique_files_and_cleanup(self):
        with mock.patch.object(qr_helper, '_matrix', lambda text: self.MATRIX):
            one = qr_helper.make_qr('https://example/a')
            time.sleep(0.02)
            two = qr_helper.make_qr('https://example/a')
        self.assertTrue(one != two and os.path.isfile(one) and os.path.isfile(two))
        other = os.path.join(HOME, 'temp', 'someone-elses.png')
        open(other, 'w').close()
        qr_helper.cleanup(one)
        self.assertEqual((os.path.exists(one), os.path.exists(two)), (False, True))
        qr_helper.cleanup()
        self.assertEqual((os.path.exists(two), os.path.exists(other)), (False, True))

    def test_written_through_kodi(self):
        opened = []

        class File:
            accept = True

            def __init__(self, path, mode):
                self.handle = open(path, mode)
                opened.append((path, mode, self))

            def write(self, data):
                self.kind = type(data)
                self.handle.write(data)
                return self.accept

            def close(self):
                self.handle.close()

        link = 'http://192.168.1.20:8775/' + SECRET + '/'
        with mock.patch.object(sys.modules['xbmcvfs'], 'File', File, create=True), \
                mock.patch.object(qr_helper, '_matrix', lambda text: self.MATRIX):
            path = qr_helper.make_qr(link)
            self.assertEqual([(p, m) for p, m, _f in opened], [(path, 'wb')])
            self.assertEqual((opened[0][2].kind, opened[0][2].handle.closed), (bytearray, True))
            size = os.path.getsize(path)
            self.assertGreater(size, 0)
            self.assertIn('qr_helper: wrote %s (%d bytes)' % (os.path.basename(path), size), LOG)
            File.accept = False
            self.assertEqual(qr_helper.make_qr(link), '')
        self.assertNoLeak(link, SECRET, '192.168.1.20')
        qr_helper.cleanup()

    def test_without_the_qrcode_module(self):
        with mock.patch.dict(sys.modules, {'qrcode': None}):
            self.assertEqual(qr_helper.make_qr('https://example/private-link'), '')
        self.assertNoLeak('private-link')


# ------------------------------------------------------------------------------------------------ 7. profile_connections
class Profiles(Case):
    def setUp(self):
        super().setUp()
        self.target = {'id': 1}
        self.dest = os.path.join(PROFILE, 'profiles', 'kid')
        patcher = mock.patch.object(profile_connections.profile_store, 'profile_path', lambda master, target: self.dest)
        patcher.start()
        self.addCleanup(patcher.stop)

    def copied(self, addon_id):
        path = os.path.join(self.dest, 'addon_data', addon_id, 'settings.xml')
        return {n.get('id'): n.text or '' for n in ET.parse(path).getroot()} if os.path.isfile(path) else {}

    def fill(self):
        for addon_id in (POV, UMBRELLA):
            put(addon_id, **{i.replace('.', '__'): 'v-' + i for i in services.credential_ids(addon_id)})
        put(POV, provider__easynews='true', tb__enabled='false', quality='4K')
        put(UMBRELLA, easynews__enable='true')

    def test_static_services_only(self):
        self.fill()
        keys = [key for key, _label in profile_connections.available(PROFILE)]
        self.assertEqual(sorted(keys), ['alldebrid', 'easynews', 'offcloud', 'premiumize', 'torbox'])
        profile_connections.copy_selected(PROFILE, self.target, keys)
        self.assertEqual(set(self.copied(POV)), {'tb.token', 'tb.account_id', 'ad.token', 'ad.account_id', 'pm.token', 'pm.account_id', 'oc.token',
                                                 'oc.account_id', 'easynews_user', 'easynews_password', 'provider.easynews'})
        self.assertEqual(set(self.copied(UMBRELLA)), {'torboxtoken', 'torbox.username', 'alldebridtoken', 'alldebridusername', 'premiumizetoken',
                                                      'premiumizeusername', 'offcloudtoken', 'offcloud.username', 'easynews.user', 'easynews.password', 'easynews.enable'})
        self.assertFalse([i for i in list(self.copied(POV)) + list(self.copied(UMBRELLA)) if re.match(r'rd\.|realdebrid|trakt|mdblist|tmdb', i)])

    def test_rolling_logins_are_refused(self):
        self.fill()
        for key in ('realdebrid', 'realdebrid_umbrella', 'trakt', 'mdblist', 'tmdb', 'nonsense'):
            with self.assertRaises(ValueError):
                profile_connections.copy_selected(PROFILE, self.target, [key])
        with self.assertRaises(ValueError):
            profile_connections.copy_selected(PROFILE, {'id': 0}, ['torbox'])

    def test_without_umbrella(self):
        self.fill()
        install(UMBRELLA, False)
        profile_connections.copy_selected(PROFILE, self.target, ['torbox'])
        self.assertEqual((set(self.copied(POV)), self.copied(UMBRELLA)), ({'tb.token', 'tb.account_id'}, {}))

    def test_the_note_names_the_separate_services(self):
        for name in ('Real-Debrid', 'Trakt', 'MDBList', 'TMDb'):
            self.assertIn(name, profile_connections.SEPARATE_NOTE)

    def test_the_parental_copy_uses_known_groups(self):
        with open(os.path.join(REPO, WIZARD, 'resources', 'libs', 'profiles', 'parental_profiles.py'), encoding='utf-8') as handle:
            groups = re.search(r'copy_selected\(master, target, \[(.*?)\]\)', handle.read()).group(1)
        self.assertTrue(set(re.findall(r"'(\w+)'", groups)) <= set(services.STATIC_IDS))


# ------------------------------------------------------------------------------------------------ 8. the master's logins
def values_for(addon_id, mark):
    """A value for every credential of the registry: '<mark>-<setting id>'."""
    return {i: '%s-%s' % (mark, i) for i in services.credential_ids(addon_id)}


class SecondaryProfile(Case):
    """The active profile is profiles/kid; the master's files lie in PROFILE."""

    def setUp(self):
        super().setUp()
        self.kid = os.path.join(PROFILE, 'profiles', 'kid')
        os.makedirs(self.kid)
        self.master(POV, dict(values_for(POV, 'master'), **{'provider.easynews': 'true', 'tb.enabled': 'false'}))
        self.master(UMBRELLA, dict(values_for(UMBRELLA, 'master'), **{'easynews.enable': 'true'}))
        self.profiles_xml()
        FOLDERS['special://profile/'] = self.kid
        self.addCleanup(FOLDERS.update, {'special://profile/': PROFILE})

    def profiles_xml(self, mode='1', digest=None, directory='profiles/kid/'):
        digest = hashlib.md5(b'2468').hexdigest().upper() if digest is None else digest
        with open(os.path.join(PROFILE, 'profiles.xml'), 'w', encoding='utf-8') as handle:
            handle.write('<profiles><profile><id>0</id><name>Master</name><directory/><lockmode>%s</lockmode><lockcode>%s</lockcode></profile>'
                         '<profile><id>1</id><name>Kid</name><directory>%s</directory></profile></profiles>' % (mode, digest, directory))

    @staticmethod
    def master(addon_id, values):
        path = os.path.join(PROFILE, 'addon_data', addon_id, 'settings.xml')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        root = ET.Element('settings', {'version': '2'})
        for key, value in values.items():
            ET.SubElement(root, 'setting', {'id': key}).text = value
        ET.ElementTree(root).write(path)


class MasterSync(SecondaryProfile):
    def written(self, addon_id):
        return {key for key, value in STORE.get(addon_id, {}).items() if value}

    def test_the_flags_hold_no_value(self):
        flags = profile_connections.master_has_syncable_debrid()
        self.assertEqual(flags, {'is_secondary_profile': True, 'has_static': True, 'has_rd_pov': True, 'has_rd_umbrella': True,
                                 'replaces_static': False})
        put(POV, tb__token='my-own')
        self.assertTrue(profile_connections.master_has_syncable_debrid()['replaces_static'])

    def test_static_services_only(self):
        with open(os.path.join(PROFILE, 'addon_data', POV, 'settings.xml'), 'rb') as handle:
            before = handle.read()
        WINDOW['pov_settings'] = 'cached'
        out = profile_connections.sync_static_debrid_from_master()
        self.assertEqual((sorted(out['copied']), out['failed']), (sorted(services.STATIC_IDS), []))
        self.assertEqual(self.written(POV), {'tb.token', 'tb.account_id', 'ad.token', 'ad.account_id', 'pm.token', 'pm.account_id', 'oc.token',
                                             'oc.account_id', 'easynews_user', 'easynews_password', 'provider.easynews'})
        self.assertFalse([k for k in self.written(UMBRELLA) if re.match('realdebrid|trakt|mdblist|tmdb', k)])
        self.assertEqual(get(POV, 'tb.token'), 'master-tb.token')
        self.assertNotIn('pov_settings', WINDOW)
        self.assertEqual(WINDOW[services.UMBRELLA_GUARD_PROPERTY], 'true')
        with open(os.path.join(PROFILE, 'addon_data', POV, 'settings.xml'), 'rb') as handle:
            self.assertEqual(handle.read(), before)
        self.assertNoLeak('master-')

    def test_real_debrid_is_a_separate_step(self):
        out = profile_connections.copy_realdebrid_from_master()
        self.assertEqual(out, {'copied': ['realdebrid', 'realdebrid_umbrella'], 'failed': []})
        self.assertEqual(self.written(POV), set(services.BY_ID['realdebrid'][POV]['credentials']))
        self.assertEqual(self.written(UMBRELLA), set(services.BY_ID['realdebrid_umbrella'][UMBRELLA]['credentials']))
        self.assertEqual([k for a, k in WRITES if a == POV][-1], 'rd.token')       # the token last: never a token without its refresh
        self.assertNoLeak('master-')

    def test_an_own_real_debrid_login_stays(self):
        put(POV, rd__token='mine', rd__refresh='mine-too')
        self.assertEqual(profile_connections.copy_realdebrid_from_master()['copied'], ['realdebrid_umbrella'])
        self.assertEqual((get(POV, 'rd.token'), get(POV, 'rd.refresh')), ('mine', 'mine-too'))

    def test_half_a_real_debrid_login_is_not_offered(self):
        self.master(POV, {'rd.token': 'x', 'rd.account_id': 'dana'})
        self.assertFalse(profile_connections.master_has_syncable_debrid()['has_rd_pov'])
        self.assertEqual(profile_connections.copy_realdebrid_from_master()['copied'], ['realdebrid_umbrella'])

    def test_without_umbrella(self):
        install(UMBRELLA, False)
        profile_connections.sync_static_debrid_from_master()
        self.assertFalse([1 for addon_id, _key in WRITES if addon_id == UMBRELLA])
        self.assertFalse(profile_connections.master_has_syncable_debrid()['has_rd_umbrella'])

    def test_the_master_and_an_unlisted_profile_take_nothing(self):
        FOLDERS['special://profile/'] = PROFILE
        self.assertFalse(any(profile_connections.master_has_syncable_debrid().values()))
        self.assertEqual(profile_connections.sync_static_debrid_from_master(), {'copied': [], 'failed': []})
        FOLDERS['special://profile/'] = self.kid
        self.profiles_xml(directory='profiles/someone-else/')
        self.assertFalse(any(profile_connections.master_has_syncable_debrid().values()))
        self.assertEqual(profile_connections.copy_realdebrid_from_master(), {'copied': [], 'failed': []})
        self.assertEqual(WRITES, [])

    def test_a_failed_write_is_reported(self):
        with mock.patch.object(Addon, 'setSetting', lambda self, k, v: None):
            out = profile_connections.sync_static_debrid_from_master()
        self.assertEqual((out['copied'], sorted(out['failed'])), ([], sorted(services.STATIC_IDS)))

    def test_the_action_copies_real_debrid_only_when_asked(self):
        for include, expected in ((False, False), ('true', False), (1, False), (True, True)):
            STORE.clear()
            shutil.rmtree(os.path.join(self.kid, 'addon_data'), ignore_errors=True)
            finish(actions := hub_actions.Actions(engine=auth_flows.Engine()), actions.sync_master(include_rd=include))
            self.assertEqual(bool(get(POV, 'rd.token')), expected, include)
            self.assertEqual(get(POV, 'tb.token'), 'master-tb.token')
            self.assertFalse([k for k in self.written(POV) | self.written(UMBRELLA) if re.search('trakt|mdblist|tmdb', k)])


# ------------------------------------------------------------------------------------------------ 9. the parent's code
class ParentCode(SecondaryProfile):
    def setUp(self):
        super().setUp()
        self.dialog = mock.MagicMock()
        patcher = mock.patch.object(sys.modules['xbmcgui'], 'Dialog', lambda: self.dialog)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, policy, typed='', text=''):
        self.dialog.reset_mock()
        self.dialog.numeric.return_value, self.dialog.input.return_value = typed, text
        from resources.libs.profiles import profile_age_guard
        with mock.patch.object(profile_age_guard, 'active_policy', lambda: policy):
            return hooks.deny_accounts()

    def test_no_question_outside_a_child_profile(self):
        self.assertFalse(self.ask(None))
        self.assertEqual(self.dialog.mock_calls, [])

    def test_the_right_code_opens(self):
        for policy in ({'age': 7}, {'blocked': True}):
            self.assertFalse(self.ask(policy, typed='2468'))
            self.dialog.ok.assert_not_called()
        self.assertTrue(self.dialog.numeric.call_args[0][3])           # typed digits are hidden
        self.assertNoLeak('2468', hashlib.md5(b'2468').hexdigest())

    def test_a_wrong_or_missing_code_is_refused(self):
        for typed in ('1111', '', hashlib.md5(b'2468').hexdigest(), '2468 '):
            self.assertTrue(self.ask({'age': 7}, typed=typed), typed)
            self.dialog.ok.assert_called_once()

    def test_a_text_code(self):
        self.profiles_xml(mode='3', digest=hashlib.md5('סוד'.encode('utf-8')).hexdigest())
        self.assertFalse(self.ask({'age': 7}, text='סוד'))
        self.assertTrue(self.ask({'age': 7}, text='לא'))
        self.dialog.numeric.assert_not_called()

    def test_a_code_that_cannot_be_checked_keeps_it_shut(self):
        for mode, digest in (('0', '-'), ('1', '-'), ('1', ''), ('2', hashlib.md5(b'2468').hexdigest()), ('1', 'not-a-digest')):
            self.profiles_xml(mode=mode, digest=digest)
            self.assertTrue(self.ask({'age': 7}, typed='2468', text='2468'), (mode, digest))
            self.dialog.numeric.assert_not_called()
        os.remove(os.path.join(PROFILE, 'profiles.xml'))
        self.assertTrue(self.ask({'age': 7}, typed='2468'))

    def test_the_routes(self):
        for mode, action in (('account_hub', None), ('acctmgr', None), ('run_acctmgr', None), ('accounts_sync', None), ('install', 'install_acctmgr')):
            self.assertTrue(hooks.is_account_route(mode, action))
        for mode, action in (('install', 'build'), ('install', None), ('maint', None), (None, None), (None, 'install_acctmgr')):
            self.assertFalse(hooks.is_account_route(mode, action))

    def test_the_router_asks_before_it_opens(self):
        with open(os.path.join(REPO, WIZARD, 'resources', 'libs', 'common', 'router.py'), encoding='utf-8') as handle:
            source = handle.read()
        gate, use, general = (source.index(s) for s in ('if profile_hooks.deny_accounts():', 'accounts_auth import hub', 'deny_in_child_profile(mode, handle)'))
        self.assertTrue(gate < use < general)
        self.assertEqual(source.count('accounts_auth'), 2)             # that import and the comment above it: no other way in


# ------------------------------------------------------------------------------------------------ 10. hub_actions
def finish(actions, job=None):
    """Wait for the writes; the finished job."""
    deadline = time.monotonic() + 10
    while actions.busy() and time.monotonic() < deadline:
        time.sleep(0.01)
    return next((j for j in actions.jobs() if job and j['job'] == job['job']), None)


class FakeEngine:
    """auth_flows.Engine without a network: a login waits until the test decides."""

    def __init__(self):
        self.views = []

    def start(self, service_id):
        view = dict(auth_flows.Session(service_id).public(), state='waiting', user_code='WXYZ', verification_url='https://example/device',
                    verification_url_complete='https://example/device?c=WXYZ', expires_in=600)
        self.views.append(view)
        return dict(view)

    def sessions(self):
        return [dict(view) for view in self.views]

    def set(self, session, **values):
        next(v for v in self.views if v['session'] == session).update(values)

    def cancel(self, session):
        self.set(session, state='cancelled')

    def cancel_all(self):
        for view in self.views:
            if view['state'] in hub_actions.LIVE:
                view['state'] = 'cancelled'


class HubActions(Case):
    def setUp(self):
        super().setUp()
        self.engine = FakeEngine()
        self.actions = hub_actions.Actions(engine=self.engine)

    def test_one_login_for_both_screens(self):
        first = self.actions.start('torbox', phone=True)
        self.assertEqual(self.actions.start('torbox')['session'], first['session'])
        self.assertTrue(self.actions.from_phone(first['session']))
        self.actions.cancel(first['session'])
        self.assertNotEqual(self.actions.start('torbox')['session'], first['session'])
        self.assertFalse(self.actions.cancel('nonsense'))

    def test_logins_of_an_earlier_window_are_not_shown(self):
        self.actions.start('torbox')
        self.assertEqual(hub_actions.Actions(engine=self.engine).sessions(), [])

    def test_writes_never_overlap_and_a_double_click_is_one(self):
        running, most = [], []

        def slow(service_id):
            running.append(service_id)
            most.append(len(running))
            time.sleep(0.05)
            running.remove(service_id)
            return {'state': services.DISCONNECTED, 'revoked': None, 'error_text': ''}
        with mock.patch.object(auth_flows, 'disconnect_service', slow):
            jobs = [self.actions.disconnect(i) for i in ('torbox', 'trakt', 'torbox', 'alldebrid')]
            finish(self.actions)
        self.assertEqual(jobs[0]['job'], jobs[2]['job'])
        self.assertEqual((len(most), max(most)), (3, 1))

    def test_a_crash_ends_the_job_without_its_text(self):
        with mock.patch.object(auth_flows, 'disconnect_service', side_effect=RuntimeError('leaks ' + SECRET)):
            job = finish(self.actions, self.actions.disconnect('torbox'))
        self.assertEqual(job['state'], 'failed')
        self.assertNotIn(SECRET, json.dumps(job))
        self.assertNoLeak(SECRET)

    def test_closed(self):
        view = self.actions.start('torbox')
        self.actions.close()
        self.assertEqual(self.engine.views[0]['state'], 'cancelled')
        for call in (lambda: self.actions.start('torbox'), lambda: self.actions.disconnect('trakt'), self.actions.sync_umbrella):
            with self.assertRaises(hub_actions.Closed):
                call()
        self.assertFalse(self.actions.busy(), view)

    def test_the_watched_question(self):
        put(POV, trakt__token='t', watched_indicators='1')
        view = self.actions.start('mdblist')
        self.engine.set(view['session'], state='connected', needs_watched_choice=True)
        self.assertIsNone(self.actions.watched_pending())           # only one of the two is connected
        put(POV, mdblist__token='m')
        self.actions.invalidate()
        self.assertEqual(self.actions.watched_pending()['session'], view['session'])
        self.assertEqual(self.actions.snapshot()['watched_source'], 'trakt')
        with mock.patch.object(auth_flows, 'set_watched_source', return_value={'pov': False, 'umbrella': False}):
            finish(self.actions, self.actions.watched_source('mdblist'))
        self.assertIsNotNone(self.actions.watched_pending())        # it failed: ask again
        finish(self.actions, self.actions.watched_source('mdblist'))
        self.assertIsNone(self.actions.watched_pending())
        self.assertEqual((get(POV, 'watched_indicators'), self.actions.snapshot()['watched_source']), ('2', 'mdblist'))

    def test_the_engine_lists_its_sessions(self):
        engine = auth_flows.Engine()
        with mock.patch.object(auth_flows, 'http', side_effect=auth_flows.AuthError('network')):
            ids = [engine.start(i)['session'] for i in ('torbox', 'premiumize')]
        self.assertEqual([view['session'] for view in engine.sessions()], ids)

    def test_umbrella_sync_message(self):
        put(POV, tb__token='x', tb__account_id='c')
        job = finish(self.actions, self.actions.sync_umbrella())
        self.assertEqual((job['state'], get(UMBRELLA, 'torboxtoken')), ('done', 'x'))
        install(UMBRELLA, False)
        self.assertEqual(finish(self.actions, self.actions.sync_umbrella())['state'], 'failed')


# ------------------------------------------------------------------------------------------------ 11. phone_server
class Wire:
    """A socket in memory. Security software on a test machine can rewrite or reset loopback connections; nothing sits in here."""

    def __init__(self, data):
        self.data, self.sent = data, b''

    def makefile(self, *args, **kwargs):
        return io.BytesIO(self.data)

    def sendall(self, data):
        self.sent += data

    def settimeout(self, seconds):
        pass


class PhoneServer(Case):
    def setUp(self):
        super().setUp()
        for name, value in (('_interfaces', lambda: []), ('_probe_ip', lambda target: '')):     # not the test machine's own network
            patcher = mock.patch.object(phone_server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.engine = FakeEngine()
        self.actions = hub_actions.Actions(engine=self.engine)
        self.server = phone_server.PhoneServer(self.actions)
        self.assertTrue(self.server.start())
        self.addCleanup(self.server.stop)
        self.bodies = []

    def ask(self, method, path, body=None, headers=None):
        """(status, headers, body) of one request; `path` is what follows the secret segment."""
        return self.raw(method, '/%s/%s' % (self.server.token, path), body, headers)

    def raw(self, method, path, body=None, headers=None):
        body = b'' if body is None else body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        lines = dict({'Host': 'kodi', 'Content-Length': str(len(body))}, **(headers or {}))
        head = '%s %s HTTP/1.1\r\n%s\r\n' % (method, path, ''.join('%s: %s\r\n' % pair for pair in lines.items()))
        wire = Wire(head.encode('ascii') + body)
        phone_server._Handler(wire, ('192.168.1.30', 50000), self.server._server)
        answer = http.client.HTTPResponse(Wire(wire.sent), method=method)
        answer.begin()
        data = answer.read().decode('utf-8')
        self.bodies.append(data)
        return answer.status, dict(answer.getheaders()), data

    def post(self, name, body):
        status, _headers, data = self.ask('POST', 'api/' + name, body)
        return status, json.loads(data)

    def test_the_secret_segment(self):
        import base64
        self.assertGreaterEqual(len(base64.urlsafe_b64decode(self.server.token + '==')), 16)        # 128 bits
        self.assertEqual(self.server.url, 'http://192.168.1.20:%d/%s/' % (self.server.port, self.server.token))
        token = self.server.token
        for path in ('/', '', '/favicon.ico', '/api/status', '/%s/api/status' % ('x' * len(token)), '/%s/' % token[:-1],
                     '/%sx/' % token, '/x/%s/' % token, '/%D7%90/', '/?' + token, '/' + token + '/api/nonsense', '/' + token + '/../'):
            for method in ('GET', 'POST'):
                status, _headers, body = self.raw(method, path or '/x', b'{}' if method == 'POST' else None)
                self.assertEqual((status, body), (404, ''), (method, path))
        self.assertEqual(self.raw('DELETE', '/')[0], 404)
        self.assertEqual((self.ask('GET', '')[0], self.ask('GET', 'api/status')[0]), (200, 200))
        self.assertEqual(self.ask('GET', 'api/start')[0], 404)      # a write is never a GET
        self.assertNoLeak(token)

    def test_the_headers(self):
        for method, path in (('GET', '/nothing'), ('PUT', '/nothing'), ('GET', '/%s/' % self.server.token), ('GET', '/%s/api/status' % self.server.token)):
            _status, headers, _body = self.raw(method, path)
            self.assertEqual([headers.get(k) for k in ('Cache-Control', 'Referrer-Policy', 'X-Content-Type-Options')],
                             ['no-store', 'no-referrer', 'nosniff'], path)
            self.assertNotIn('Python', headers.get('Server', ''))
        self.assertIn("frame-ancestors 'none'", self.ask('GET', '')[1]['Content-Security-Policy'])
        self.assertTrue(phone_ui.policy('n').startswith("default-src 'none'; script-src 'nonce-n';"))

    def test_bodies(self):
        self.assertEqual(self.ask('POST', 'api/start', b'x' * (phone_server.MAX_BODY + 1))[0], 413)
        self.assertEqual(self.ask('POST', 'api/start', headers={'Content-Length': str(10 ** 12)})[0], 413)
        for body in (b'not json', b'[1]', b'"x"', b'\xff\xfe'):
            self.assertEqual(self.ask('POST', 'api/start', body)[0], 400, body)
        self.assertEqual(self.ask('POST', 'api/start', b'{}', {'Content-Length': 'many'})[0], 400)
        for body in ({}, {'service_id': 7}, {'service_id': 'nonsense'}, {'service_id': 'easynews'}):
            self.assertEqual(self.post('start', body)[0], 400, body)
        self.assertEqual(self.post('watched_source', {'source': 'local'})[0], 400)
        self.assertEqual(self.engine.views, [])

    def test_no_credential_in_any_answer(self):
        for addon_id in (POV, UMBRELLA):
            accounts = {s[addon_id]['account'] for s in services.SERVICES if addon_id in s}
            put(addon_id, **{i.replace('.', '__'): 'dana' if i in accounts else SECRET for i in services.credential_ids(addon_id)})
        self.ask('GET', 'api/status')
        for ident in ('torbox', 'realdebrid', 'trakt', 'tmdb', 'realdebrid_umbrella'):
            status, answer = self.post('start', {'service_id': ident})
            self.assertEqual((status, answer['session']['service_id'], answer['session']['code']), (200, ident, 'WXYZ'))
        self.post('easynews', {'username': 'dana', 'password': 'Typed-' + SECRET})
        with mock.patch.object(auth_flows, 'http', side_effect=auth_flows.AuthError('network')):
            self.post('disconnect', {'service_id': 'trakt'})
            finish(self.actions)
        status = json.loads(self.ask('GET', 'api/status')[2])
        self.assertEqual({row['id'] for row in status['services']}, set(services.visible_ids()))
        self.assertEqual(set(status), {'services', 'active_sessions', 'umbrella_installed', 'secondary_profile', 'watched_choice_pending',
                                       'watched_source', 'jobs'})
        self.assertNotIn(SECRET, '\n'.join(self.bodies))
        self.assertNoLeak(SECRET, self.server.token, 'WXYZ', 'example/device')

    def test_a_real_login_shows_the_code_and_never_the_token(self):
        self.server.actions = actions = hub_actions.Actions(engine=auth_flows.Engine())
        web = {'/device/code': (200, {'device_code': SECRET, 'user_code': 'AB12', 'verification_uri': 'https://offcloud.com/device', 'interval': 1}),
               '/oauth/token': (200, {'access_token': SECRET}), '/account/info': (200, {'user_id': 'dana'})}
        with mock.patch.object(auth_flows, 'http', lambda method, url, *a, **k: next(v for key, v in web.items() if key in url)):
            session = self.post('start', {'service_id': 'offcloud'})[1]['session']['session']
            states = set()
            deadline = time.monotonic() + 15
            while 'connected' not in states and time.monotonic() < deadline:
                view = next(v for v in json.loads(self.ask('GET', 'api/status')[2])['active_sessions'] if v['session'] == session)
                states.add(view['state'])
                if view['state'] == 'waiting':
                    self.assertEqual((view['code'], view['verification_url']), ('AB12', 'https://offcloud.com/device'))
                time.sleep(0.1)
        self.assertEqual((get(POV, 'oc.token'), view['account'], view['code']), (SECRET, 'dana', ''))
        self.assertTrue({'waiting', 'connected'} <= states)
        self.assertNotIn(SECRET, '\n'.join(self.bodies))
        self.assertNoLeak(SECRET)
        finish(actions)

    def test_gemini_has_its_own_form(self):
        install('service.subtitles.kodipovilai')
        for route in ('start', 'disconnect'):
            status, answer = self.post(route, {'service_id': 'gemini'})
            self.assertEqual((status, answer), (200, phone_server.GEMINI_FORM), route)
        self.assertEqual((self.engine.views, self.actions.jobs(), BUILTINS), ([], [], []))

    def test_gemini_save_and_clear(self):
        key, got = 'AIza' + 'Fake-Key_' * 4, []
        done = lambda *a: got.append(a) or {'ok': True, 'message': 'בוצע'}
        with mock.patch.object(gemini_bridge, 'save_gemini_key', done), mock.patch.object(gemini_bridge, 'clear_gemini_key', done):
            for body in ({'action': 'save', 'api_key': ' \u201c%s\u201d ' % key}, {'action': 'clear'}):
                status, answer = self.post('gemini', body)
                self.assertEqual((status, answer['status'], set(answer)), (200, 'accepted', {'status', 'job'}))
                job = finish(self.actions, answer)
                self.assertEqual((job['service_id'], job['state'], job['message']), ('gemini', 'done', 'בוצע'))
        self.assertEqual(got, [(key,), ()])
        for body in ({}, {'action': 'save'}, {'action': 'save', 'api_key': '  '}, {'action': 'save', 'api_key': 7}, {'action': 'x'}):
            self.assertEqual(self.post('gemini', body)[0], 400, body)
        self.ask('GET', 'api/status')
        self.assertNotIn(key, '\n'.join(self.bodies))
        self.assertNoLeak(key)

    def test_two_keys_in_a_row_are_both_saved_one_at_a_time(self):
        running, most, got, gate = [], [], [], threading.Event()

        def slow(key):
            running.append(key)
            most.append(len(running))
            gate.wait(5)
            got.append(running.pop())
            return {'ok': True, 'message': ''}
        with mock.patch.object(gemini_bridge, 'save_gemini_key', slow):
            answers = [self.post('gemini', {'action': 'save', 'api_key': key})[1] for key in ('first', 'second')]
            gate.set()
            for answer in answers:
                finish(self.actions, answer)
        self.assertEqual((sorted(got), max(most)), (['first', 'second'], 1))

    def test_easynews_is_cleaned_and_saved(self):
        self.assertEqual(self.post('easynews', {'username': 'dana', 'password': ' \u200e '})[0], 400)
        self.assertEqual(self.post('easynews', {'username': 'dana\nx', 'password': 'p'})[0], 400)
        status, answer = self.post('easynews', {'username': '\u200fdana\u00a0', 'password': ' it\u2019s \u201cok\u201d '})
        self.assertEqual((status, answer['status']), (200, 'accepted'))
        self.assertEqual(finish(self.actions, answer)['state'], 'done')
        self.assertEqual((get(POV, 'easynews_user'), get(POV, 'easynews_password'), get(UMBRELLA, 'easynews.password')), ('dana', 'it\'s "ok"', 'it\'s "ok"'))

    def test_cancel(self):
        session = self.post('start', {'service_id': 'torbox'})[1]['session']['session']
        self.assertEqual(self.post('cancel', {'session': 'nonsense'})[0], 400)
        self.assertEqual(self.post('cancel', {'session': session}), (200, {'status': 'ok'}))
        self.assertEqual(self.engine.views[0]['state'], 'cancelled')
        self.assertEqual(self.post('cancel', {})[0], 200)

    def test_a_change_only_sets_the_flag_of_the_window(self):
        calls = []
        self.server.actions = hub_actions.Actions(engine=self.engine, on_change=lambda: calls.append(threading.current_thread().name))
        self.post('start', {'service_id': 'torbox'})
        self.assertEqual(len(calls), 1)

    def test_after_the_window_closed(self):
        self.actions.close()
        self.assertEqual(self.post('disconnect', {'service_id': 'torbox'})[0], 503)

    def test_ports(self):
        self.assertFalse(set(phone_server.PORTS) & set(phone_server.GEMINI_PORTS))
        self.assertEqual((phone_server.PORTS[0], phone_server.PORTS[-1]), (8775, 8795))
        self.assertNotIn(self.server.port, phone_server.GEMINI_PORTS)
        second = phone_server.PhoneServer(self.actions)
        self.assertTrue(second.start())
        self.addCleanup(second.stop)
        self.assertNotEqual(second.port, self.server.port)
        # every port of the range is taken: any free one, but never Gemini's
        tried = []

        class Port:
            def __init__(self, port, owner):
                tried.append(port)
                if port in phone_server.PORTS:
                    raise OSError
                self.server_port = 8767 if len(tried) == 22 else 50123

            def server_close(self):
                tried.append('closed')
        with mock.patch.object(phone_server, '_Server', Port):
            self.assertEqual(phone_server.PhoneServer(self.actions)._bind().server_port, 50123)
        self.assertEqual(tried[21:], [0, 'closed', 0])

    def test_a_real_connection(self):
        for attempt in range(8):            # see Wire: a filter on the way may reset a connection
            link = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
            try:
                link.request('GET', '/%s/' % self.server.token)
                answer = link.getresponse()
                self.assertEqual((answer.status, b'<html lang="he" dir="rtl"' in answer.read()), (200, True))
                return
            except ConnectionError:
                time.sleep(0.05 * attempt)
            finally:
                link.close()
        self.fail('no answer over TCP')

    def test_stop_frees_the_port(self):
        started = time.monotonic()
        self.server.stop()
        self.server.stop()
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(self.server.alive)
        self.assertEqual(self.server._server.socket.fileno(), -1)      # closed. Asking the port itself could reach another program's server

    def test_it_stops_when_nobody_calls(self):
        quiet = phone_server.PhoneServer(self.actions, idle_seconds=0.2)
        quiet.start()
        quiet._thread.join(5)
        self.assertFalse(quiet.alive)
        before = self.server._deadline
        time.sleep(0.02)
        self.ask('GET', 'api/status')
        self.assertGreater(self.server._deadline, before)
        self.assertEqual(phone_server.IDLE_SECONDS, 900)

    def test_the_address(self):
        for value in ('127.0.0.1', '169.254.3.4', '0.0.0.0', '8.8.8.8', '', 'Busy', '::1'):
            self.assertFalse(phone_server.is_lan_address(value), value)
        for value in ('192.168.1.2', '10.0.0.7', '172.20.1.1', '100.64.0.9'):
            self.assertTrue(phone_server.is_lan_address(value), value)
        with mock.patch.object(phone_server, 'lan_addresses', lambda: []):
            self.assertFalse(phone_server.PhoneServer(self.actions).start())


# ------------------------------------------------------------------------------------------------ 12. phone_ui
class PhonePage(unittest.TestCase):
    PAGE = phone_ui.page('NONCE123')

    def test_what_the_page_needs(self):
        for text in ('dir="rtl"', 'lang="he"', '<bdi dir="ltr">', "document.execCommand('copy')", 'navigator.clipboard', 'noopener noreferrer',
                     '#0E131A', '#161E29', '#E2BD6F', '#ECF1F6', '#A5B4C5', 'העתק קוד', 'פתח עמוד אישור', 'ממתין לאישור...', 'POLL_MS = 1500',
                     'מאמת ושומר מפתח...', 'החלף מפתח', 'type="password"', 'סנכרן שירותי דבריד מהפרופיל הראשי', 'ללא הצפנה'):
            self.assertIn(text, self.PAGE)
        self.assertRegex(self.PAGE, r'<bdi dir="ltr">HTTP</bdi>')

    def test_nothing_comes_from_elsewhere(self):
        self.assertNotRegex(self.PAGE, r'(?:src|href)="|@import|url\(|innerHTML|insertAdjacentHTML|outerHTML|document\.write|eval\(')
        self.assertEqual(self.PAGE.count('<script'), 1)
        self.assertIn('<script nonce="NONCE123">', self.PAGE)
        self.assertNotIn('__NONCE__', self.PAGE)
        self.assertIn("'nonce-NONCE123'", phone_ui.policy('NONCE123'))

    def test_no_secret_in_the_page(self):
        for value in (auth_flows.PREMIUMIZE_CLIENT_ID, auth_flows.REAL_DEBRID_CLIENT_ID):
            self.assertNotIn(value, self.PAGE)
        self.assertNotRegex(self.PAGE, r'client_secret|access_token|AIza[\w-]{10,}')

    def test_the_script_calls_only_routes_that_exist(self):
        called = set(re.findall(r"act\('(\w+)'", self.PAGE))
        self.assertEqual({'api/' + name for name in called}, set(phone_server.POST_ROUTES))

    def test_every_id_the_script_uses_exists(self):
        ids = set(re.findall(r' id="([\w-]+)"', self.PAGE)) | set(re.findall(r"\.id = '(\w+)'", self.PAGE))
        self.assertEqual(set(re.findall(r"\$\('([\w-]+)'\)", self.PAGE)) - ids, set())


# ------------------------------------------------------------------------------------------------ 13. the TV window
def tv_window(engine):
    """AccountHubWindow without Kodi: controls are mocks, properties a dict, the phone server is not started."""
    window = hub_window.AccountHubWindow('AccountHub.xml', '', 'Default', '1080i')
    window.actions = hub_actions.Actions(engine=engine, on_change=window.changed.set)
    window.props, window.list, window.focus = {}, mock.MagicMock(), []
    window.list.getSelectedPosition.return_value = 0
    window.setProperty = window.props.__setitem__
    window.controls = collections.defaultdict(mock.MagicMock)
    window.controls[hub_window.LIST] = window.list
    window.getControl = window.controls.__getitem__
    window.setFocusId, window.getFocusId = window.focus.append, lambda: hub_window.PANEL_BUTTON
    window.phone = types.SimpleNamespace(url='http://192.168.1.20:8775/abc/', alive=True, others=[], stop=mock.MagicMock(),
                                         start=mock.MagicMock())
    window.onInit()
    return window


class TvWindow(Case):
    def setUp(self):
        super().setUp()
        self.dialog = mock.MagicMock()
        self.dialog.select.return_value = -1
        for patcher in (mock.patch.object(sys.modules['xbmcgui'], 'Dialog', lambda: self.dialog),
                        mock.patch.object(hub_window.xbmcgui.WindowXMLDialog, 'close', lambda window: None, create=True),
                        mock.patch.object(qr_helper, 'make_qr', lambda text: 'qr:' + text)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.engine = FakeEngine()
        self.window = tv_window(self.engine)

    def click(self, service_id):
        rows = [row['id'] for row in self.window._rows]
        self.window.list.getSelectedPosition.return_value = rows.index(service_id)
        self.window.onClick(hub_window.LIST)
        self.window.pump()

    def settle(self):
        for thread in self.window._qr_threads:
            thread.join(5)
        finish(self.window.actions)
        self.window.pump()

    def test_idle(self):
        self.window.pump()
        self.settle()
        props = self.window.props
        self.assertEqual((props['panel_mode'], props['panel_url'], props['panel_qr']), ('idle', self.window.phone.url, 'qr:' + self.window.phone.url))
        self.assertEqual([row['id'] for row in self.window._rows], list(services.visible_ids()))
        self.window.list.reset.reset_mock()
        self.window.pump()
        self.window.list.reset.assert_not_called()          # nothing changed: the list is left alone

    def test_the_qr_pictures_skip_the_texture_cache(self):
        self.window.pump()
        self.settle()
        for ident in hub_window.QR_IMAGES:
            self.assertEqual(self.window.controls[ident].setImage.call_args, mock.call('qr:' + self.window.phone.url, False))

    def test_the_list_takes_the_focus_once_it_is_filled(self):
        self.assertEqual(self.window.focus, [])
        self.window.pump()
        self.assertEqual(self.window.focus, [hub_window.LIST])

    def test_other_addresses_are_shown(self):
        self.window.pump()
        self.assertEqual(self.window.props['panel_alt'], '')
        self.window.phone.others = ['10.0.0.5', '100.64.0.9']
        self.window.pump()
        self.assertEqual(self.window.props['panel_alt'], 'IP: 10.0.0.5  |  100.64.0.9')

    def test_without_a_network_the_remote_still_works(self):
        self.window.phone.url, self.window.phone.alive = '', False
        self.window.pump()
        self.assertEqual((self.window.props['panel_url'], self.window.props['panel_qr']), ('', ''))
        self.assertTrue(self.window.props['panel_text'])
        self.click('torbox')
        self.window.pump()
        self.assertEqual(self.window.props['panel_code'], 'WXYZ')

    def test_a_login_with_the_remote(self):
        self.window.pump()
        self.click('torbox')
        self.settle()
        props = self.window.props
        self.assertEqual([props['panel_' + k] for k in ('mode', 'service', 'code', 'url', 'time', 'button', 'qr')],
                         ['login', 'TorBox', 'WXYZ', 'example/device', '10:00', 'ביטול', 'qr:https://example/device?c=WXYZ'])
        self.assertEqual(props['phone'], self.window.phone.url)
        self.window.onClick(hub_window.PANEL_BUTTON)
        self.window.pump()
        self.window.pump()
        self.assertEqual((self.engine.views[0]['state'], props['panel_mode']), ('cancelled', 'idle'))
        self.assertEqual(self.window.focus[-1], hub_window.LIST)      # the focused button disappeared

    def test_a_login_from_the_phone_shows_here(self):
        self.window.pump()
        session = self.window.actions.start('alldebrid', phone=True)['session']
        self.assertTrue(self.window.changed.is_set())
        self.window.pump()
        self.assertEqual(self.window.props['panel_service'], 'AllDebrid')
        self.engine.set(session, state='failed', error_text='שגיאה')
        self.window.pump()
        self.assertEqual((self.window.props['panel_button'], self.window.props['panel_code']), ('חזרה', ''))
        self.assertIn('שגיאה', self.window.props['panel_text'])

    def test_tmdb_shows_no_code_and_no_request(self):
        panel = hub_window.login_panel(dict(FakeEngine().start('tmdb'), user_code='',
                                            verification_url='https://www.themoviedb.org/auth/access?request_token=' + SECRET), 'qr')
        self.assertEqual((panel['code'], panel['url']), ('', 'www.themoviedb.org/auth/access'))

    def test_easynews_with_the_remote(self):
        self.window.pump()
        self.dialog.input.side_effect = ['dana', 'hunter2']
        self.click('easynews')
        self.settle()
        self.assertEqual((get(POV, 'easynews_user'), get(POV, 'easynews_password')), ('dana', 'hunter2'))
        self.assertEqual(self.dialog.input.call_args[1], {'option': 2})             # the password is hidden
        self.assertEqual(NOTICES, ['פרטי Easynews נשמרו'])
        self.assertNoLeak('hunter2')

    def test_disconnect_asks_first(self):
        put(POV, tb__token='x', tb__account_id='c')
        self.window.pump()
        self.dialog.select.return_value, self.dialog.yesno.return_value = 1, False
        self.click('torbox')
        self.settle()
        self.assertEqual(get(POV, 'tb.token'), 'x')
        self.dialog.yesno.return_value = True
        self.click('torbox')
        self.settle()
        self.assertEqual(get(POV, 'tb.token'), '')

    def test_gemini_pairing_runs_after_the_window(self):
        install('service.subtitles.kodipovilai')
        self.window.pump()
        self.dialog.select.return_value = 1
        self.click('gemini')
        self.assertTrue(self.window.closed)
        self.assertEqual((self.window.after, BUILTINS), ('RunScript(service.subtitles.kodipovilai,action=connect_gemini)', []))

    def test_a_gemini_key_typed_with_the_remote(self):
        install('service.subtitles.kodipovilai')
        got = []
        self.window.pump()
        self.dialog.select.return_value, self.dialog.input.return_value = 0, ' AIzaTyped '
        with mock.patch.object(gemini_bridge, 'save_gemini_key', lambda key: got.append(key) or {'ok': True, 'message': 'נשמר'}):
            self.click('gemini')
            self.settle()
        self.assertEqual((got, self.window.closed, self.window.after), (['AIzaTyped'], False, ''))
        self.assertEqual(NOTICES, ['מאמת ושומר מפתח...', 'נשמר'])
        self.assertEqual(len(self.dialog.select.call_args[0][1]), 2)         # not connected: nothing to disconnect
        self.assertNoLeak('AIzaTyped')

    def test_gemini_disconnect_asks_first(self):
        install('service.subtitles.kodipovilai')
        WINDOW[services.GEMINI_PROPERTY] = 'true'
        got = []
        self.window.pump()
        self.dialog.select.return_value, self.dialog.yesno.return_value = 2, False
        with mock.patch.object(gemini_bridge, 'clear_gemini_key', lambda: got.append(1) or {'ok': True, 'message': ''}):
            self.click('gemini')
            self.settle()
            self.assertEqual(got, [])
            self.dialog.yesno.return_value = True
            self.click('gemini')
            self.settle()
        self.assertEqual(got, [1])

    def test_the_watched_question_once_and_the_phone_first(self):
        put(POV, trakt__token='t', mdblist__token='m')
        self.window.pump()
        session = self.window.actions.start('mdblist', phone=True)['session']
        self.engine.set(session, state='connected', needs_watched_choice=True)
        self.window.pump()
        self.dialog.select.assert_not_called()                          # the phone has the question on its screen
        self.window._pending_since[session] -= hub_window.PHONE_ANSWER_TIME
        self.dialog.select.return_value = 1
        self.window.pump()
        self.settle()
        self.dialog.select.assert_called_once()
        self.assertEqual(get(POV, 'watched_indicators'), '2')

    def test_no_control_is_touched_off_the_owner_thread(self):
        with open(os.path.join(REPO, WIZARD, 'resources', 'libs', 'accounts_auth', 'hub_window.py'), encoding='utf-8') as handle:
            source = handle.read()
        self.assertEqual(re.findall(r'Thread\(target=(\w+)', source), ['make'])       # the only thread it makes: the QR image
        self.assertNotIn('doModal', source.split('"""', 2)[2])
        for name in ('hub_actions', 'phone_server'):
            with open(os.path.join(REPO, WIZARD, 'resources', 'libs', 'accounts_auth', name + '.py'), encoding='utf-8') as handle:
                self.assertNotRegex(handle.read(), r'xbmcgui|getControl|setProperty|ListItem')

    def test_a_closed_window_leaves_nothing(self):
        self.window.pump()
        self.click('torbox')
        self.window.release(Monitor())
        self.window.phone.stop.assert_called_once()
        self.assertEqual(self.engine.views[0]['state'], 'cancelled')

    def test_open_and_fallback(self):
        with mock.patch.object(hub_window, 'open_account_hub', return_value=True):
            hub.open_hub()
        self.assertEqual(BUILTINS, [])
        for broken in ({'return_value': False}, {'side_effect': RuntimeError(SECRET)}):
            BUILTINS.clear()
            with mock.patch.object(hub_window, 'open_account_hub', **broken):
                hub.open_hub()
            self.assertEqual(BUILTINS, ['RunPlugin(plugin://plugin.video.pov/?mode=myservices&pov_native=1)'])
        self.assertNoLeak(SECRET)

    def test_a_window_that_never_loads_is_given_up(self):
        self.window.ready, self.window.show = False, lambda: None
        with mock.patch.object(hub_window, 'LOAD_SECONDS', -1), mock.patch.object(hub_window, 'AccountHubWindow', return_value=self.window):
            self.assertFalse(hub_window.open_account_hub())
        self.assertTrue(self.window.closed)
        self.assertNotIn(hub_window.OPEN_PROPERTY, WINDOW)

    def test_a_second_press(self):
        WINDOW[hub_window.OPEN_PROPERTY] = 'opening:%f' % time.time()
        with mock.patch.object(hub_window, 'AccountHubWindow', side_effect=AssertionError('opened twice')):
            self.assertTrue(hub_window.open_account_hub())
        for stale in ('opening:1', 'opening:x', '13000'):
            WINDOW[hub_window.OPEN_PROPERTY] = stale                # getCondVisibility of the stub: not visible
            self.assertFalse(hub_window._already_open(Window()), stale)


class TvXml(unittest.TestCase):
    PATH = os.path.join(REPO, WIZARD, 'resources', 'skins', 'Default', '1080i', 'AccountHub.xml')
    NAV = ('onup', 'ondown', 'onleft', 'onright')

    @classmethod
    def setUpClass(cls):
        cls.root = ET.parse(cls.PATH).getroot()
        cls.controls = {int(c.get('id')): c for c in cls.root.iter('control') if c.get('id')}
        with open(cls.PATH, encoding='utf-8') as handle:
            cls.source = handle.read()

    def test_ids(self):
        ids = [c.get('id') for c in self.root.iter('control') if c.get('id')]
        self.assertEqual(len(ids), len(set(ids)))
        used = {hub_window.LIST: 'list', hub_window.REFRESH: 'button', hub_window.CLOSE: 'button', hub_window.SYNC_UMBRELLA: 'button',
                hub_window.SYNC_MASTER: 'button', hub_window.PANEL_BUTTON: 'button'}
        used.update({ident: 'image' for ident in hub_window.QR_IMAGES})
        self.assertEqual({i: self.controls[i].get('type') for i in used}, used)
        self.assertEqual(self.root.findtext('defaultcontrol'), str(hub_window.CLOSE))        # the list is still empty then

    def test_navigation(self):
        for ident, control in self.controls.items():
            if control.get('type') == 'image':
                continue
            for tag in self.NAV:
                targets = control.findall(tag)
                self.assertTrue(targets, (ident, tag))
                for target in targets:
                    self.assertIn(int(target.text), self.controls, (ident, tag))
        self.assertEqual([c.get('type') for c in self.root.iter('control') if c.get('type') in ('button', 'list') and not c.get('id')], [])

    def test_every_way_leads_to_a_visible_control(self):
        """In each combination of the optional buttons, exactly one target per direction, and that control is on screen."""
        for umbrella in (True, False):
            for master in (True, False):
                for button in (True, False):
                    state = {'umbrella': umbrella, 'master': master, 'panel_button': button}

                    def holds(condition):
                        return all(state[re.search(r'Property\((\w+)\)', part).group(1)] == part.startswith('!') for part in condition.split(' + '))
                    shown = {100, 101, 201, 202} | ({203} if umbrella else set()) | ({204} if master else set()) | ({300} if button else set())
                    for ident in shown:
                        for tag in self.NAV:
                            live = [int(t.text) for t in self.controls[ident].findall(tag) if holds_or_plain(t, holds)]
                            self.assertEqual(len(live), 1, (ident, tag, state))
                            self.assertIn(live[0], shown, (ident, tag, state))

    def test_the_window_sets_every_property_the_file_reads(self):
        panel = set(hub_window.phone_panel('', '', False)) | set(hub_window.login_panel(FakeEngine().start('torbox'), ''))
        self.assertEqual(set(hub_window.phone_panel('', '', False)), set(hub_window.phone_panel('x', '', False)))
        self.assertEqual(set(hub_window.phone_panel('', '', False)), set(hub_window.login_panel(FakeEngine().start('torbox'), '')))
        known = {'panel_' + key for key in panel} | {'title', 'profile', 'umbrella', 'umbrella_text', 'master', 'busy', 'phone'}
        self.assertEqual(set(re.findall(r'Window\.Property\((\w+)\)', self.source)) - known, set())
        row = {'id': 'x', 'name': 'x', 'icon': '', 'state': 'connected', 'state_label': '', 'description': '', 'account': '', 'umbrella': '',
               'umbrella_label': '', 'fentastic': '', 'fentastic_label': ''}
        self.assertEqual(set(re.findall(r'ListItem\.Property\((\w+)\)', self.source)) - set(hub_window.row_props(row)), set())

    def test_images_exist(self):
        prefix = 'special://home/addons/%s/' % WIZARD
        for path in set(re.findall(re.escape(prefix) + r'([^<]+)', self.source)):
            self.assertTrue(os.path.isfile(os.path.join(REPO, WIZARD, *path.split('/'))), path)


# ------------------------------------------------------------------------------------------------ 14. the address of the phone page
def load(name, *parts):
    """A module by its file: the subtitle add-on's package is also called `resources`, so it cannot be imported by name here."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, *parts))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


gemini_pair = load('povil_gemini_pair', 'service.subtitles.kodipovilai', 'resources', 'lib', 'ai_translation', 'providers', 'gemini_pair.py')

WSL, VIRTUALBOX = '172.31.64.1', '192.168.56.1'


def fake_fcntl(interfaces, refuse_list=False):
    """fcntl of a Linux with these interfaces: fills the caller's buffer the way the kernel does."""
    size = 40 if struct.calcsize('P') == 8 else 32

    def entry(name, ip):
        return (name.encode().ljust(16, b'\0') + struct.pack('HH', socket.AF_INET, 0) + socket.inet_aton(ip)).ljust(size, b'\0')

    def ioctl(_fd, request, arg):
        if request == 0x8912:                                       # SIOCGIFCONF
            if refuse_list:
                raise PermissionError('refused')
            _length, address = struct.unpack('iP', arg)
            data = b''.join(entry(*pair) for pair in interfaces)
            ctypes.memmove(address, data, len(data))
            return struct.pack('iP', len(data), address)
        name = arg.split(b'\0', 1)[0].decode()                     # SIOCGIFADDR
        ip = dict(interfaces).get(name)
        if not ip:
            raise OSError('no such device')
        return entry(name, ip).ljust(256, b'\0')
    return types.SimpleNamespace(ioctl=ioctl)


class LanAddresses(Case):
    """The Wizard's phone page and the subtitle add-on's Gemini page each have their own copy of the rules: both are asked."""
    COPIES = ((phone_server, '_probe_ip', lambda: [ip for _source, ip in phone_server.lan_addresses()]),
              (gemini_pair, '_probe_outbound_ip', lambda: gemini_pair.get_lan_ips()))

    def ask(self, interfaces=(), windows=False, kodi='', probes=None):
        """[(module name, addresses best first)] of both copies."""
        answers = []
        for module_, probe, ask in self.COPIES:
            listed = mock.MagicMock(return_value=list(interfaces))
            with mock.patch.object(module_, '_is_windows', lambda: windows), mock.patch.object(module_, '_interfaces', listed), \
                    mock.patch.object(module_, probe, lambda target: (probes or {}).get(target, '')), \
                    mock.patch.object(sys.modules['xbmc'], 'getIPAddress', lambda: kodi):
                answers.append((module_.__name__.rsplit('.', 1)[-1], ask()))
            self.assertEqual(listed.called, not windows)
        return answers

    def expect(self, addresses, **case):
        for name, got in self.ask(**case):
            self.assertEqual(got, addresses, name)

    def test_a_vpn_is_not_the_home_network(self):
        self.expect(['192.168.10.9'], interfaces=[('lo', '127.0.0.1'), ('tun0', '172.18.11.218'), ('wlan0', '192.168.10.9')],
                    kodi='172.18.11.218')

    def test_wired_and_wifi(self):
        self.expect(['192.168.1.5', '192.168.1.6'], interfaces=[('wlan0', '192.168.1.6'), ('eth0', '192.168.1.5')])
        self.expect(['192.168.1.6', '10.0.0.5'], interfaces=[('eth0', '10.0.0.5'), ('wlan0', '192.168.1.6')])   # the subnet counts first
        self.expect(['172.20.0.5', '192.168.49.1'], interfaces=[('p2p0', '192.168.49.1'), ('wlan0', '172.20.0.5')])
        self.expect(['192.168.1.7', '192.168.122.1'], interfaces=[('virbr0', '192.168.122.1'), ('enp3s0', '192.168.1.7')])

    def test_subnet_order_and_every_address_once(self):
        self.expect(['192.168.1.2', '10.0.0.2', '172.20.0.2', '100.64.0.2'],
                    interfaces=[('wlan0', '100.64.0.2'), ('wlan1', '172.20.0.2'), ('eth1', '10.0.0.2'), ('eth0', '192.168.1.2'),
                                ('eth0:1', '192.168.1.2'), ('rmnet0', '8.8.8.8'), ('eth2', '169.254.1.1')])

    def test_virtual_names(self):
        names = ('lo', 'tun0', 'tap0', 'ppp0', 'wg0', 'ipsec0', 'docker0', 'veth1a', 'tailscale0', 'utun3', 'br-0a1b')
        interfaces = [(name, '10.9.0.%d' % n) for n, name in enumerate(names, 1)]
        self.expect(['192.168.1.2'], interfaces=interfaces + [('wlan0', '192.168.1.2')])
        # nothing but tunnels: their addresses are not offered through Kodi's answer either
        self.expect([], interfaces=interfaces, kodi='10.9.0.2', probes={'8.8.8.8': '10.9.0.2'})

    def test_when_the_interfaces_cannot_be_listed(self):
        self.expect(['192.168.1.20'], kodi='192.168.1.20')
        self.expect(['10.1.2.3'], kodi='Busy', probes={'8.8.8.8': '10.1.2.3'})
        self.expect([], kodi='', probes={})

    def test_windows_keeps_kodis_answer_first(self):
        answers = dict(self.ask(windows=True, kodi='192.168.1.20', probes={'8.8.8.8': '192.168.1.20', '172.16.0.1': WSL,
                                                                           '192.168.1.1': VIRTUALBOX}))
        self.assertEqual(answers['phone_server'], ['192.168.1.20', VIRTUALBOX, WSL])     # the others as secondary addresses
        self.assertEqual(answers['povil_gemini_pair'], ['192.168.1.20'])

    def test_the_interfaces_of_linux(self):
        found = [('lo', '127.0.0.1'), ('tun0', '172.18.11.218'), ('wlan0', '192.168.10.9')]
        for module_ in (phone_server, gemini_pair):
            with mock.patch.object(module_.sys, 'platform', 'linux'):
                with mock.patch.dict(sys.modules, {'fcntl': fake_fcntl(found)}):
                    self.assertEqual(module_._interfaces(), found)
                with mock.patch.dict(sys.modules, {'fcntl': fake_fcntl(found, refuse_list=True)}):
                    self.assertEqual(module_._interfaces(), [('wlan0', '192.168.10.9')])     # asked by name
                with mock.patch.dict(sys.modules, {'fcntl': fake_fcntl(found[:2])}):
                    self.assertEqual(module_._interfaces(), found[:2])
                with mock.patch.dict(sys.modules, {'fcntl': None}):
                    self.assertEqual(module_._interfaces(), [])
            with mock.patch.object(module_.sys, 'platform', 'win32'):
                self.assertEqual(module_._interfaces(), [])

    def test_the_server_takes_the_best_one(self):
        with mock.patch.object(phone_server, '_is_windows', lambda: False), \
                mock.patch.object(phone_server, '_interfaces', lambda: [('tun0', '172.18.11.218'), ('wlan0', '192.168.10.9'),
                                                                        ('eth0', '10.0.0.4')]):
            server = phone_server.PhoneServer(hub_actions.Actions(engine=FakeEngine()))
            self.assertTrue(server.start())
            self.addCleanup(server.stop)
        self.assertEqual(server.url, 'http://192.168.10.9:%d/%s/' % (server.port, server.token))
        self.assertEqual(server.others, ['10.0.0.4'])
        self.assertIn('phone_server: listening on port %d, address 192.168.10.9 (wlan0), 1 other(s)' % server.port, LOG)
        self.assertNoLeak(server.token)


# ------------------------------------------------------------------------------------------------ 15. the welcome screen
class Welcome(Case):
    def shown(self, event):
        """show_contact() with `event` happening to the window: (its answer, the window)."""
        made = []

        class Base:
            def doModal(self):
                made.append(self)
                self.controls, self.focus, self.open = collections.defaultdict(mock.MagicMock), None, True
                self.getControl = self.controls.__getitem__
                self.onInit()
                event(self)

            def setFocusId(self, ident):
                self.focus = ident

            def close(self):
                self.open = False

        config = mock.MagicMock(THEME2='{0}', THEME3='{0}')      # window.py reads more of it while it is imported
        with mock.patch.dict(sys.modules, {'resources.libs.common.tools': types.ModuleType('tools')}), \
                mock.patch.object(sys.modules['resources.libs.common.config'], 'CONFIG', config):
            window = load('povil_gui_window', WIZARD, 'resources', 'libs', 'gui', 'window.py')
        with mock.patch.object(sys.modules['xbmcgui'], 'WindowXMLDialog', Base):
            answer = window.show_contact('hello')
        return answer, made[0]

    def test_only_the_button_says_yes(self):
        answer, window = self.shown(lambda w: w.onClick(106))
        self.assertEqual((answer, window.focus, window.open), (True, 106, False))
        for action in (10, 92, 110):
            answer, window = self.shown(lambda w: w.onAction(types.SimpleNamespace(getId=lambda: action)))
            self.assertEqual((answer, window.open), (False, False), action)
        self.assertEqual(self.shown(lambda w: w.onClick(105))[0], False)

    def test_first_launch(self):
        """The skin notice, then the welcome screen, and nothing between its button and the Hub."""
        for connect in (True, False):
            BUILTINS.clear()
            done = []
            screens = types.SimpleNamespace(show_notification_with_extra_image=lambda *a: done.append('skin notice'),
                                            show_contact=lambda *a: done.append('welcome') or connect)
            config = types.SimpleNamespace(ADDON_ID=WIZARD, CONTACT='', BUILD_SKIN_SWITCH_IMAGE='',
                                           get_setting={'buildname': 'b', 'build_skin_switch_notifcation_dismiss': 'false'}.get,
                                           set_setting=lambda key, value: done.append('dismissed'))
            gui = types.ModuleType('resources.libs.gui')
            gui.window = screens
            with mock.patch.dict(sys.modules, {'resources.libs.gui': gui}):
                notifications = load('povil_notifications', WIZARD, 'resources', 'libs', 'boot', 'notifications.py')
            with mock.patch.object(notifications, 'CONFIG', config):
                notifications.first_launch_skin_notice()
            self.assertEqual(done, ['skin notice', 'welcome', 'dismissed'])
            self.assertEqual(BUILTINS, ['RunPlugin(plugin://%s/?mode=account_hub)' % WIZARD] if connect else [])

    def test_no_start_up_step_comes_after_the_welcome_screen(self):
        """Its button opens the Hub: a question asked later would cover it."""
        with open(os.path.join(REPO, WIZARD, 'startup.py'), encoding='utf-8') as handle:
            source = handle.read()
        self.assertEqual(source.count('first_launch_skin_notice()'), 1)
        self.assertTrue(source.rstrip().endswith('\nnotifications.first_launch_skin_notice()'))

    def test_the_file(self):
        root = ET.parse(os.path.join(REPO, WIZARD, 'resources', 'skins', 'Default', '1080i', 'Contact.xml')).getroot()
        controls = {c.get('id'): c for c in root.iter('control') if c.get('id')}

        def box(ident):
            values = [int(controls[ident].findtext(tag)) for tag in ('left', 'top', 'width', 'height')]
            return values[0], values[1], values[0] + values[2], values[1] + values[3]

        self.assertEqual(root.findtext('defaultcontrol'), '106')
        self.assertEqual(controls['106'].findtext('label'), 'חיבור חשבונות')
        left, top, right, bottom = box('106')
        self.assertGreater(right - left, 250)
        self.assertGreaterEqual(top, box('104')[3])                     # under the text
        self.assertLessEqual(right, box('105')[0])                      # beside the scrollbar
        self.assertEqual((box('105')[1], box('105')[3]), (box('104')[1], box('104')[3]))     # as tall as the text
        self.assertTrue(right <= 950 and bottom <= 590, 'outside the panel')
        for tag in ('onup', 'onleft', 'onright'):
            self.assertEqual(controls['106'].findtext(tag), '105', tag)
        for tag in ('onleft', 'onright'):                               # up and down scroll the text
            self.assertEqual(controls['105'].findtext(tag), '106', tag)


# ------------------------------------------------------------------------------------------------ 16. the Gemini key handoff
KEY = 'AIza' + 'Fake-Key_' * 4
SUBS = 'service.subtitles.kodipovilai'


class Bridge(Case):
    """gemini_bridge against a scripted subtitle add-on: self.reply is what it answers ('ok', 'error:<code>', None = nothing)."""

    def setUp(self):
        super().setUp()
        self.reply, self.commands, self.files = 'ok', [], []
        for patcher in (mock.patch.object(sys.modules['xbmc'], 'getCondVisibility', lambda condition: SUBS in condition),
                        mock.patch.object(sys.modules['xbmc'], 'executebuiltin', self.run_script),
                        mock.patch.object(gemini_bridge, 'TIMEOUT', 0.05)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_script(self, command, *args):
        self.commands.append(command)
        token = command.rstrip(')').split('token=')[1]
        path = os.path.join(FOLDERS['special://temp/'], 'gemini_handoff_%s.json' % token)
        if os.path.isfile(path):
            with open(path, encoding='utf-8') as handle:
                self.files.append(json.load(handle))
        if self.reply is not None:
            WINDOW[gemini_bridge.RESULT_PROPERTY] = '%s:%s' % (token, self.reply)

    def assertNothingLeft(self):
        self.assertEqual([n for n in os.listdir(FOLDERS['special://temp/']) if n.startswith('gemini_handoff_')], [])
        self.assertNotIn(KEY, '\n'.join(self.commands + list(WINDOW.values())))
        self.assertNoLeak(KEY)

    def test_save(self):
        answer = gemini_bridge.save_gemini_key(' \u201c%s\u201d\u200f\n' % KEY)
        self.assertEqual(answer, {'ok': True, 'message': gemini_bridge.SAVED})
        self.assertRegex(self.commands[0], r'^RunScript\(%s,action=import_gemini_key,token=[0-9a-f]{32}\)$' % SUBS)
        self.assertEqual((self.files[0]['key'], set(self.files[0])), (KEY, {'key', 'ts'}))
        self.assertLess(abs(time.time() - self.files[0]['ts']), 5)
        self.assertNotIn(gemini_bridge.RESULT_PROPERTY, WINDOW)        # consumed
        self.assertNothingLeft()
        gemini_bridge.save_gemini_key(KEY)
        self.assertNotEqual(self.commands[0], self.commands[1])        # a new token every time

    def test_clear(self):
        self.assertEqual(gemini_bridge.clear_gemini_key(), {'ok': True, 'message': gemini_bridge.CLEARED})
        self.assertIn('action=clear_gemini_key,token=', self.commands[0])
        self.assertEqual(self.files, [])
        self.assertNothingLeft()

    def test_refusals(self):
        for code in ('invalid', 'network', 'expired', 'empty', 'save_failed', 'missing_file', 'something_new'):
            self.reply = 'error:' + code
            answer = gemini_bridge.save_gemini_key(KEY)
            self.assertEqual((answer['ok'], answer['message']), (False, gemini_bridge.ERRORS.get(code, gemini_bridge._FAILED)), code)
            self.assertNothingLeft()

    def test_no_answer(self):
        self.reply = None
        WINDOW[gemini_bridge.RESULT_PROPERTY] = '%s:ok' % ('f' * 32)      # someone else's
        answer = gemini_bridge.save_gemini_key(KEY)
        self.assertEqual(answer, {'ok': False, 'message': gemini_bridge.ERRORS['timeout']})
        self.assertEqual(WINDOW.pop(gemini_bridge.RESULT_PROPERTY), '%s:ok' % ('f' * 32))
        self.assertNothingLeft()

    def test_without_the_subtitle_addon(self):
        with mock.patch.object(sys.modules['xbmc'], 'getCondVisibility', lambda condition: False):
            for answer in (gemini_bridge.save_gemini_key(KEY), gemini_bridge.clear_gemini_key()):
                self.assertEqual(answer, {'ok': False, 'message': gemini_bridge.NO_ADDON})
        self.assertEqual(self.commands, [])
        self.assertNothingLeft()

    def test_nothing_to_save(self):
        for value in ('', '  \u200f "" ', None, 'x' * (gemini_bridge.MAX_KEY + 1)):
            self.assertFalse(gemini_bridge.save_gemini_key(value)['ok'], value)
        self.assertEqual(self.commands, [])

    def test_with_the_real_subtitle_handler(self):
        """Both ends of the contract together: the file the bridge writes, the command it runs, the answer it waits for."""
        saved, published = {}, []
        core = types.ModuleType('resources.lib.core')
        core.settings = types.SimpleNamespace(set_setting=lambda key, value: saved.__setitem__(key, value) or True)
        core.gemini_state = types.SimpleNamespace(publish=published.append)
        core.kodi = types.SimpleNamespace(log=lambda msg, level='INFO': LOG.append(msg), home_window=Window)
        validator = types.SimpleNamespace(test_key=lambda key, timeout: 'model', InvalidKey=type('InvalidKey', (Exception,), {}),
                                          GeminiError=type('GeminiError', (Exception,), {}))
        providers = types.ModuleType('resources.lib.ai_translation.providers')
        providers.gemini, providers.gemini_pair = validator, gemini_pair
        stubs = {'resources.lib': types.ModuleType('resources.lib'), 'resources.lib.core': core,
                 'resources.lib.ai_translation': types.ModuleType('resources.lib.ai_translation'),
                 'resources.lib.ai_translation.providers': providers}
        with mock.patch.dict(sys.modules, stubs):
            handoff = load('povil_gemini_handoff', SUBS, 'resources', 'lib', 'ui', 'settings_actions', 'gemini_handoff.py')

            def run_script(command, *args):
                params = dict(part.split('=') for part in command.rstrip(')').split(',')[1:])
                {'import_gemini_key': handoff.handle_import_gemini_key,
                 'clear_gemini_key': handoff.handle_clear_gemini_key}[params['action']](params)
            with mock.patch.object(sys.modules['xbmc'], 'executebuiltin', run_script):
                self.assertEqual(gemini_bridge.save_gemini_key(KEY), {'ok': True, 'message': gemini_bridge.SAVED})
                self.assertEqual((saved, published), ({'api_key': KEY}, [True]))
                self.assertEqual(gemini_bridge.clear_gemini_key(), {'ok': True, 'message': gemini_bridge.CLEARED})
                self.assertEqual((saved, published), ({'api_key': ''}, [True, False]))
        self.assertEqual(handoff.RESULT_PROPERTY, gemini_bridge.RESULT_PROPERTY)
        self.assertNothingLeft()


# ------------------------------------------------------------------------------------------------ 17. FENtastic's Quick Settings
class QuickSettings(unittest.TestCase):
    @staticmethod
    def parse(name):
        return ET.parse(os.path.join(REPO, 'skin.fentastic', 'xml', name)).getroot()

    @staticmethod
    def include(root, name):
        return next(e for e in root.iter('include') if e.get('name') == name)

    def test_all_eight_rows_fit(self):
        root = self.parse('Custom_1136_QuickSettings.xml')
        panel = next(c for c in root.iter('control') if c.get('id') == '9000')
        menu = self.include(self.parse('Includes_Buttons.xml'), 'ButtonMenuList')
        items = self.include(self.parse('Includes_Items.xml'), 'changeplayer_osd').findall('item')
        content = panel.find('content')
        rows = len(content.findall('item')) + sum(len(items) for e in content.findall('include') if e.text == 'changeplayer_osd')
        self.assertEqual(rows, 8)

        layout = menu.find('itemlayout')
        row, offset = int(layout.get('height')), int(layout.find('control').findtext('top'))
        children = list(panel)                              # Kodi takes the first <height>: the panel's own must precede the include's
        own = next(e for e in children if e.tag == 'height')
        self.assertLess(children.index(own), children.index(next(e for e in children if e.text == 'ButtonMenuList')))
        height, top = int(own.text), int(menu.findtext('top'))
        self.assertEqual(height // row, rows)                               # one page, so nothing scrolls
        self.assertGreaterEqual(height, rows * row + offset)                # and the last row is not cut

        group = root.find('controls/control')
        background = next(e for e in group.findall('include') if e.get('content') == 'DialogBackgroundCommons')
        tall = int(next(p.get('value') for p in background.findall('param') if p.get('name') == 'height'))
        self.assertGreaterEqual(tall, top + rows * row + offset)
        self.assertEqual((group.findtext('centertop'), int(group.findtext('height'))), ('50%', tall))      # centred
        self.assertLessEqual(tall, 1080)
        self.assertEqual([e for e in root.iter('include') if e.get('content') == 'UpDownArrows'], [])
        self.assertIn('RunPlugin(plugin://plugin.program.kodipovilwizard/?mode=account_hub)', [e.text for e in root.iter('onclick')])


def holds_or_plain(target, holds):
    return not target.get('condition') or holds(target.get('condition'))


def tearDownModule():
    logging.shutdown()
    shutil.rmtree(HOME, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
