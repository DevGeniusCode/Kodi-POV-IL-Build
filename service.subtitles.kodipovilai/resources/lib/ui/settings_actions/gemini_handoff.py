# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
"""RunScript actions for a Gemini key that another script hands over, without the key ever being in a command line.

The caller writes special://temp/gemini_handoff_<token>.json = {"key": "...", "ts": <unix time>}, runs
RunScript(service.subtitles.kodipovilai,action=import_gemini_key,token=<token>) and waits for the home-window property
kodipovilai.gemini.handoff_result: "<token>:ok" or "<token>:error:<code>". action=clear_gemini_key,token=<token> needs no file.
<token> is 32 lowercase hex characters of the caller's own. No dialog and no toast: the caller tells the user. The file is
deleted as soon as it is read; the key is never logged or published.

Codes: bad_token, missing_file, too_large, malformed, expired, empty, invalid, network, save_failed, internal."""
import json
import os
import re
import time
try:
    import xbmcvfs
except ImportError:
    xbmcvfs = None
from resources.lib.core import gemini_state, kodi, settings


RESULT_PROPERTY = 'kodipovilai.gemini.handoff_result'
_TOKEN = re.compile(r'[0-9a-f]{32}')
_HANDOFF = 'special://temp/gemini_handoff_{0}.json'
_MAX_BYTES = 4096
_MAX_AGE = 60.0         # seconds a handoff stays usable, either way of the clock
_TEST_TIMEOUT = 15      # seconds for Google's answer: a caller is waiting


class _Refused(Exception):
    """args[0] is the code the caller gets."""


def handle_import_gemini_key(params):
    _run('import', params, _import)


def handle_clear_gemini_key(params):
    _run('clear', params, _clear)


def _run(name, params, work):
    token = params.get('token') or ''
    if not _TOKEN.fullmatch(token):
        _answer(name, '', 'bad_token')      # never echoed: whatever it is, it is not a token
        return
    code = ''
    try:
        work(token)
    except _Refused as refused:
        code = refused.args[0]
    except Exception as e:
        kodi.log('gemini handoff: {0} failed ({1})'.format(name, type(e).__name__), level='WARNING')
        code = 'internal'
    _answer(name, token, code)


def _answer(name, token, code):
    kodi.log('gemini handoff: {0} -> {1}'.format(name, code or 'ok'))
    window = kodi.home_window()
    if window is not None:
        window.setProperty(RESULT_PROPERTY, '{0}:{1}'.format(token, 'error:' + code if code else 'ok'))


def _take(path):
    """The first bytes of the handoff file (b'' when there is none). The file is deleted here, whatever it holds."""
    real = xbmcvfs.translatePath(path) if xbmcvfs is not None else path
    try:
        opener = getattr(xbmcvfs, 'File', None)
        if opener is None:                  # offline tests
            with open(real, 'rb') as handle:
                return handle.read(_MAX_BYTES + 1)
        handle = opener(path)
        try:
            return bytes(handle.readBytes(_MAX_BYTES + 1))
        finally:
            handle.close()
    except OSError:
        return b''
    finally:
        try:
            os.remove(real)
        except OSError:
            pass


def _key_of(data):
    if not data:
        raise _Refused('missing_file')
    if len(data) > _MAX_BYTES:
        raise _Refused('too_large')
    try:
        box = json.loads(data.decode('utf-8'))
        key, stamp = box['key'], float(box['ts'])
    except (ValueError, TypeError, KeyError, OverflowError):
        raise _Refused('malformed')
    if not isinstance(key, str):
        raise _Refused('malformed')
    if not abs(time.time() - stamp) <= _MAX_AGE:      # "not <=" also refuses NaN
        raise _Refused('expired')
    return key


def _import(token):
    data = _take(_HANDOFF.format(token))    # first: nothing below may leave the file behind
    from resources.lib.ai_translation.providers import gemini, gemini_pair
    key = gemini_pair.sanitize_key(_key_of(data))
    if not key:
        raise _Refused('empty')
    try:
        gemini.test_key(key, timeout=_TEST_TIMEOUT)
    except gemini.InvalidKey:
        raise _Refused('invalid')
    except gemini.GeminiError:
        raise _Refused('network')
    if not settings.set_setting('api_key', key):
        raise _Refused('save_failed')
    gemini_state.publish(True)


def _clear(_token):
    if not settings.set_setting('api_key', ''):
        raise _Refused('save_failed')
    gemini_state.publish(False)
