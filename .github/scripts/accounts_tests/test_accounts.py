#!/usr/bin/env python3
"""Offline tests of the Account Hub backend and the fixes around it. Stdlib only, no Kodi, no network.

    python .github/scripts/accounts_tests/test_accounts.py

Kodi is replaced by small stubs: an add-on's settings are one dict per add-on, saved to a real settings.xml in a temp folder the way
Kodi does it (the whole file on every write). HTTP is a scripted list of answers. All credentials below are invented.
"""
import json
import logging
import os
import re
import shutil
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


def stored_path(addon_id):
    return os.path.join(PROFILE, 'addon_data', addon_id, 'settings.xml')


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
    for prefix, real in (('special://home/', HOME), ('special://profile/', PROFILE), ('special://temp/', os.path.join(HOME, 'temp')),
                         ('special://xbmc/', os.path.join(HOME, 'xbmc'))):
        if path.startswith(prefix):
            return os.path.join(real, *path[len(prefix):].split('/'))
    return path


def module(name, **attrs):
    sys.modules[name] = types.ModuleType(name)
    sys.modules[name].__dict__.update(attrs)


module('xbmc', log=lambda msg, level=0: LOG.append(str(msg)), LOGDEBUG=0, LOGINFO=1, LOGWARNING=2, LOGERROR=3, Monitor=Monitor,
       executebuiltin=lambda command, *a: BUILTINS.append(command), getCondVisibility=lambda c: 'plugin.' in c, sleep=lambda ms: None,
       getSkinDir=lambda: '')
module('xbmcaddon', Addon=Addon)
module('xbmcgui', Window=Window, Dialog=mock.MagicMock())
module('xbmcvfs', translatePath=translate)
module('xbmcplugin')

from resources.libs.host_repairs import kodi_utils  # noqa: E402

kodi_utils.log = lambda msg, level='INFO', *a, **k: LOG.append(str(msg))
kodi_utils.get_setting = lambda key, default='': get(WIZARD, key) or default
kodi_utils.set_setting = lambda key, value: Addon(WIZARD).setSetting(key, value)

from resources.libs.accounts_auth import auth_flows, mirror_state, qr_helper, services, static_mirror  # noqa: E402
from resources.libs.common import log_privacy  # noqa: E402
from resources.libs.host_repairs import (addon_settings_safe, mdblist_umbrella_mirror, trakt_umbrella_mirror,  # noqa: E402
                                         umbrella_watch_source)
from resources.libs.profiles import profile_connections  # noqa: E402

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
        os.makedirs(os.path.join(HOME, 'temp'), exist_ok=True)
        for box in (LOG, BUILTINS, WINDOW, STORE, WRITES, HOOKS):
            box.clear()
        install(POV)
        install(UMBRELLA)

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
        self.assertEqual((width, height, depth, colour), (29 * scale, 29 * scale, 8, 0))
        chunks, at = {}, 8
        while at < len(data):
            size, tag = struct.unpack('>I4s', data[at:at + 8])
            body = data[at + 8:at + 8 + size]
            self.assertEqual(struct.unpack('>I', data[at + 8 + size:at + 12 + size])[0], zlib.crc32(tag + body) & 0xffffffff)
            chunks[tag], at = body, at + 12 + size
        self.assertEqual(list(chunks), [b'IHDR', b'IDAT', b'IEND'])
        pixels = zlib.decompress(chunks[b'IDAT'])
        self.assertEqual(len(pixels), height * (width + 1))
        for y, row in enumerate(self.MATRIX):
            for x, cell in enumerate(row):
                line = ((y + 4) * scale + scale // 2) * (width + 1)
                self.assertEqual(pixels[line + 1 + (x + 4) * scale + scale // 2], 0 if cell else 255)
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


def tearDownModule():
    logging.shutdown()
    shutil.rmtree(HOME, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
