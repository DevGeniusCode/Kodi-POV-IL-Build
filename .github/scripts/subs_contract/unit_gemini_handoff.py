#!/usr/bin/env python3
"""The Gemini key handoff actions (import_gemini_key / clear_gemini_key) and the pairing QR picture of the subtitle add-on.

Stdlib unittest, no Kodi, no network, and nothing but the add-on on sys.path. Run by check_subs_contract.py, or alone:
    python .github/scripts/subs_contract/unit_gemini_handoff.py
All keys below are invented.
"""
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import types
import unittest
import zlib
from unittest import mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
ADDON = os.path.join(REPO, 'service.subtitles.kodipovilai')
sys.path.insert(0, ADDON)
sys.dont_write_bytecode = True

HOME = tempfile.mkdtemp(prefix='povil-handoff-')
TEMP = os.path.join(HOME, 'temp')
STORE, WINDOW, LOG, OPENED = {}, {}, [], []
TOKEN = '0123456789abcdef' * 2
OLD, NEW = 'AIza' + 'Old0' * 9, 'AIza' + 'New-1_' * 6


def translate(path):
    for prefix, real in (('special://temp/', TEMP), ('special://home/', HOME), ('special://profile/', HOME)):
        if path.startswith(prefix):
            return os.path.join(real, *path[len(prefix):].split('/'))
    return path


class Addon:
    refuses = False             # Kodi keeps the old value and says nothing

    def __init__(self, ident='service.subtitles.kodipovilai'):
        pass

    def getSetting(self, key):
        return STORE.get(key, '')

    def setSetting(self, key, value):
        if not Addon.refuses:
            STORE[key] = value

    def getAddonInfo(self, key):
        return HOME

    def getLocalizedString(self, ident):
        return ''


class Window:
    def __init__(self, _id=10000):
        pass

    def getProperty(self, key):
        return WINDOW.get(key, '')

    def setProperty(self, key, value):
        WINDOW[key] = value


class File:
    """xbmcvfs.File over a real file."""
    used = []

    def __init__(self, path, mode='r'):
        File.used.append((path, mode))
        try:
            self._handle = open(translate(path), 'wb' if mode.startswith('w') else 'rb')
        except OSError:
            self._handle = None             # Kodi's File does not raise: it reads nothing

    def readBytes(self, count=0):
        return bytearray(self._handle.read(count or -1)) if self._handle else bytearray()

    def write(self, data):
        self._handle.write(data)
        return True

    def close(self):
        if self._handle:
            self._handle.close()


def module(name, **attrs):
    sys.modules[name] = types.ModuleType(name)
    sys.modules[name].__dict__.update(attrs)


def opened(*args, **kwargs):
    OPENED.append(args)
    return mock.MagicMock()


module('xbmc', log=lambda msg, level=0: LOG.append(str(msg)), LOGDEBUG=0, LOGINFO=1, LOGWARNING=2, LOGERROR=3,
       Monitor=mock.MagicMock, sleep=lambda ms: None, executebuiltin=lambda *a: None, getInfoLabel=lambda label: '')
module('xbmcaddon', Addon=Addon)
module('xbmcgui', Window=Window, Dialog=opened, WindowXMLDialog=type('WindowXMLDialog', (), {}), ListItem=mock.MagicMock)
module('xbmcvfs', translatePath=translate, File=File)
module('xbmcplugin')

from resources.lib.ai_translation.providers import gemini, gemini_pair  # noqa: E402
from resources.lib.entry import plugin  # noqa: E402
from resources.lib.ui.settings_actions import gemini as gemini_settings, gemini_handoff  # noqa: E402

RESULT = gemini_handoff.RESULT_PROPERTY
CONFIGURED = 'kodipovilai.gemini.configured'


class Handoff(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TEMP, ignore_errors=True)
        os.makedirs(TEMP)
        for box in (STORE, WINDOW, LOG, OPENED, File.used):
            box.clear()
        Addon.refuses = False
        STORE['api_key'] = OLD
        self.asked = []
        patcher = mock.patch.object(gemini, 'test_key', self.validator)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.answer = None                  # an exception the validator raises

    def validator(self, key, **kwargs):
        self.asked.append((key, kwargs))
        if self.answer:
            raise self.answer
        return 'gemini-3.5-flash-lite'

    @staticmethod
    def path(token=TOKEN):
        return os.path.join(TEMP, 'gemini_handoff_%s.json' % token)

    def drop(self, key=NEW, age=0, raw=None):
        with open(self.path(), 'wb') as handle:
            handle.write(raw if raw is not None else json.dumps({'key': key, 'ts': time.time() - age}).encode('utf-8'))

    def run_action(self, action='import_gemini_key', token=TOKEN):
        """Through the add-on's own entry point, the way RunScript calls it."""
        with mock.patch.object(sys, 'argv', ['default.py', 'action=' + action, 'token=' + token]):
            plugin.main()
        return WINDOW.get(RESULT, '')

    def assertRefused(self, answer, code):
        self.assertEqual(answer, '%s:error:%s' % (TOKEN, code))
        self.assertEqual(STORE['api_key'], OLD)
        self.assertNotIn(CONFIGURED, WINDOW)
        self.assertFalse(os.path.exists(self.path()))
        self.assertQuiet()

    def assertQuiet(self):
        """No dialog, and no key or token in the log or in a window property's value."""
        self.assertEqual(OPENED, [])
        for text in LOG + [v.split(':', 1)[-1] for v in WINDOW.values()]:
            for secret in (OLD, NEW, TOKEN):
                self.assertNotIn(secret, text)

    def test_a_fresh_key_is_checked_and_saved(self):
        self.drop(key=' \u201c%s\u201d\n' % NEW.replace('-', '\u2013'))        # an iPhone's quotes and dashes
        self.assertEqual(self.run_action(), TOKEN + ':ok')
        self.assertEqual((STORE['api_key'], WINDOW[CONFIGURED]), (NEW, 'true'))
        self.assertEqual(self.asked, [(NEW, {'timeout': 15})])
        self.assertFalse(os.path.exists(self.path()))
        self.assertIn(('special://temp/gemini_handoff_%s.json' % TOKEN, 'r'), File.used)      # through Kodi's file layer
        self.assertQuiet()

    def test_without_kodis_file_class(self):
        self.drop()
        with mock.patch.object(gemini_handoff, 'xbmcvfs', types.SimpleNamespace(translatePath=translate)):
            self.assertEqual(self.run_action(), TOKEN + ':ok')
        self.assertFalse(os.path.exists(self.path()))

    def test_only_32_hex_characters_make_a_token(self):
        for token in ('', 'x' * 32, TOKEN.upper(), TOKEN[:-1], TOKEN + 'a', '../' + TOKEN[3:], '..\\..\\settings', NEW):
            for action in ('import_gemini_key', 'clear_gemini_key'):
                self.drop()
                WINDOW.clear()
                LOG.clear()
                self.assertEqual(self.run_action(action, token), ':error:bad_token', token)      # and never echoed
                self.assertTrue(os.path.exists(self.path()))
        self.assertEqual((STORE['api_key'], self.asked, File.used, OPENED), (OLD, [], [], []))
        with mock.patch.object(sys, 'argv', ['default.py']):
            gemini_handoff.handle_import_gemini_key({'token': TOKEN + '\n'})
        self.assertEqual(WINDOW[RESULT], ':error:bad_token')

    def test_no_file(self):
        self.assertRefused(self.run_action(), 'missing_file')

    def test_too_large(self):
        self.drop(raw=b'{"key": "%s", "ts": 1}' % (b'a' * 5000))
        self.assertRefused(self.run_action(), 'too_large')

    def test_malformed(self):
        for raw in (b'not json', b'[1]', b'"x"', b'\xff\xfe', b'{"key": "abc"}', b'{"ts": 1}', b'{"key": 7, "ts": 1}',
                    b'{"key": "abc", "ts": "now"}', b'{"key": "abc", "ts": null}', b'{"key": "abc", "ts": 1' + b'0' * 400 + b'}'):
            self.drop(raw=raw)
            WINDOW.clear()
            self.assertRefused(self.run_action(), 'malformed')
        self.assertEqual(self.asked, [])

    def test_only_a_fresh_file_counts(self):
        for case in ({'age': 61}, {'age': -61}, {'raw': b'{"key": "abc", "ts": NaN}'}, {'raw': b'{"key": "abc", "ts": Infinity}'}):
            self.drop(**case)
            WINDOW.clear()
            self.assertRefused(self.run_action(), 'expired')
        self.assertEqual(self.asked, [])

    def test_nothing_left_of_the_key(self):
        self.drop(key='  \u05de\u05e4\u05ea\u05d7  ')
        self.assertRefused(self.run_action(), 'empty')

    def test_a_key_google_does_not_confirm(self):
        for answer, code in ((gemini.InvalidKey('rejected ' + NEW), 'invalid'), (gemini.GeminiError('Network error: ' + NEW), 'network'),
                             (RuntimeError(NEW), 'internal')):
            self.answer = answer
            self.drop()
            WINDOW.clear()
            self.assertRefused(self.run_action(), code)

    def test_kodi_does_not_save(self):
        Addon.refuses = True
        self.drop()
        self.assertRefused(self.run_action(), 'save_failed')
        self.assertEqual(self.run_action('clear_gemini_key'), TOKEN + ':error:save_failed')

    def test_clear(self):
        self.assertEqual(self.run_action('clear_gemini_key'), TOKEN + ':ok')
        self.assertEqual((STORE['api_key'], WINDOW[CONFIGURED], self.asked), ('', 'false', []))
        self.assertQuiet()

    def test_the_pairing_action_is_still_there(self):
        self.assertIs(plugin.PARAMS_ACTIONS['connect_gemini'], gemini_settings.handle_connect_gemini)
        self.assertEqual(gemini_pair.sanitize_key(' AIza\u2014x\u200f.y '), 'AIza-x.y')


class Validator(unittest.TestCase):
    def test_the_time_limit_reaches_the_request(self):
        seen = []

        def get(url, headers, timeout):
            seen.append(timeout)
            return types.SimpleNamespace(status_code=200, json=lambda: {'models': []}, text='')
        fake = types.SimpleNamespace(get=get, RequestException=OSError)
        with mock.patch.object(gemini, 'requests', fake):
            gemini.test_key('k', timeout=15)
            gemini.test_key('k')
        self.assertEqual(seen, [15, gemini.REQUEST_TIMEOUT])


class QrPicture(unittest.TestCase):
    MATRIX = [[True, False], [False, True]]

    @staticmethod
    def chunks(png):
        at = 8
        while at < len(png):
            size = struct.unpack('>I', png[at:at + 4])[0]
            tag, data = png[at + 4:at + 8], png[at + 8:at + 8 + size]
            yield tag, data, struct.unpack('>I', png[at + 8 + size:at + 12 + size])[0] == zlib.crc32(tag + data) & 0xffffffff
            at += 12 + size

    def test_rgb(self):
        png = gemini_settings._png_from_matrix(self.MATRIX, border=1, target=16)
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
        found = list(self.chunks(png))
        self.assertEqual([(tag, good) for tag, _data, good in found], [(b'IHDR', True), (b'IDAT', True), (b'IEND', True)])
        width, height, depth, colour = struct.unpack('>IIBB', found[0][1][:10])
        self.assertEqual((width, height, depth, colour), (16, 16, 8, 2))
        rows = zlib.decompress(found[1][1])
        self.assertEqual(len(rows), height * (1 + 3 * width))

        def pixel(x, y):
            at = y * (1 + 3 * width) + 1 + 3 * x
            return rows[at:at + 3]
        self.assertEqual([pixel(0, 0), pixel(4, 4), pixel(8, 4), pixel(8, 8)], [b'\xff' * 3, b'\0' * 3, b'\xff' * 3, b'\0' * 3])

    def test_written_through_kodi_and_logged_without_the_address(self):
        os.makedirs(TEMP, exist_ok=True)
        LOG.clear()
        File.used.clear()

        class QRCode:
            def __init__(self, **kwargs):
                pass

            def add_data(self, data):
                pass

            def make(self, fit):
                pass

            def get_matrix(self):
                return QrPicture.MATRIX
        address = 'http://192.168.1.2:8765/0123456789'
        constants = types.SimpleNamespace(ERROR_CORRECT_M=0)
        with mock.patch.dict(sys.modules, {'qrcode': types.SimpleNamespace(QRCode=QRCode, constants=constants),
                                           'qrcode.constants': constants}):
            path = gemini_settings._make_qr_png(address)
        self.assertEqual([(os.path.normpath(p), mode) for p, mode in File.used], [(os.path.normpath(path), 'wb')])
        line = 'pair QR written: %s (%d bytes)' % (os.path.basename(path), os.path.getsize(path))
        self.assertEqual([entry.split('] ', 1)[1] for entry in LOG], [line])
        self.assertNotIn('0123456789', ''.join(LOG).replace(os.path.basename(path), ''))


def tearDownModule():
    shutil.rmtree(HOME, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
