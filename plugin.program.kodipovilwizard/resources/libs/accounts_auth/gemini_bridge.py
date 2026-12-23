# -*- coding: utf-8 -*-
"""Gives a Gemini key to the subtitle add-on, or asks it to forget it, without either add-on touching the other's code or settings.

The contract is the subtitle add-on's RunScript actions import_gemini_key / clear_gemini_key: the key goes into a short-lived file
in special://temp, only a random token goes into the command, and the answer comes back as the home-window property
kodipovilai.gemini.handoff_result = "<token>:ok" or "<token>:error:<code>".

save_gemini_key(key) and clear_gemini_key() return {'ok': bool, 'message': a Hebrew sentence}; nothing here returns or logs the
key. They wait for the answer, so never call them on the thread that owns a window. They touch no control: any other thread will do.
"""
import json
import os
import re
import secrets
import time

import xbmc
import xbmcgui
import xbmcvfs

from resources.libs.accounts_auth import services

RESULT_PROPERTY = 'kodipovilai.gemini.handoff_result'
HANDOFF = 'special://temp/gemini_handoff_%s.json'
TIMEOUT = 25.0          # the subtitle add-on gives Google 15 s to answer
STEP = 0.2
MAX_KEY = 512

# What a paste adds around or inside a key: white space, straight and curly quotes, invisible direction marks
_JUNK = re.compile('[\\s"\'`\u2018\u2019\u201a\u201c\u201d\u201e\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]+')

SAVED = 'מפתח Gemini אומת ונשמר'
CLEARED = 'Gemini נותק'
NO_ADDON = 'תוסף הכתוביות לא מותקן, ולכן אי אפשר לנהל כאן את מפתח Gemini'
_FAILED = 'ההעברה לתוסף הכתוביות נכשלה. נסה שוב'
ERRORS = {
    'empty': 'צריך להדביק מפתח Gemini',
    'invalid': 'Google דחה את המפתח. העתק אותו שוב במלואו ונסה שוב',
    'network': 'לא ניתן לאמת כרגע מול Google. בדוק את החיבור לרשת ונסה שוב',
    'expired': 'עבר יותר מדי זמן עד שהמפתח הגיע לתוסף הכתוביות. נסה שוב',
    'save_failed': 'Kodi לא שמר את השינוי. הפעל את Kodi מחדש ונסה שוב',
    'timeout': 'תוסף הכתוביות לא ענה בזמן. בדוק שהוא מופעל, ואחר כך בדוק את מצב Gemini כאן',
}


def clean_key(value):
    """The key as typed or pasted, without what a keyboard or a clipboard adds. '' = nothing usable."""
    if not isinstance(value, str):
        return ''
    value = _JUNK.sub('', value)
    return value if len(value) <= MAX_KEY else ''


def save_gemini_key(api_key):
    key = clean_key(api_key)
    if not key:
        return _result(False, ERRORS['empty'])
    return _hand_over('import_gemini_key', SAVED, key)


def clear_gemini_key():
    return _hand_over('clear_gemini_key', CLEARED)


def _result(ok, message):
    return {'ok': ok, 'message': message}


def _log(message, level='INFO'):
    try:
        from resources.libs.host_repairs import kodi_utils
        kodi_utils.log('gemini bridge: ' + message, level=level)
    except Exception:
        pass


def _write(path, text):
    """The handoff file, readable by Kodi's own user only where the system knows that."""
    real = xbmcvfs.translatePath(path)
    if os.name == 'posix':
        try:
            os.close(os.open(real, os.O_CREAT | os.O_WRONLY, 0o600))     # Kodi's write below keeps the mode
        except OSError:
            pass
    opener = getattr(xbmcvfs, 'File', None)
    if opener is None:                      # offline tests
        with open(real, 'w', encoding='utf-8') as handle:
            handle.write(text)
        return
    handle = opener(path, 'w')
    try:
        if not handle.write(text):
            raise OSError('not written')
    finally:
        handle.close()


def _delete(path):
    try:
        os.remove(xbmcvfs.translatePath(path))
    except OSError:
        pass                                # the subtitle add-on deletes it as soon as it has read it


def _wait(token):
    """The answer to this token ('ok' or 'error:<code>'), consumed; 'error:timeout' when none came, or Kodi is stopping."""
    window, monitor = xbmcgui.Window(10000), xbmc.Monitor()
    deadline, prefix = time.monotonic() + TIMEOUT, token + ':'
    while True:
        value = window.getProperty(RESULT_PROPERTY)
        if value.startswith(prefix):
            window.clearProperty(RESULT_PROPERTY)
            return value[len(prefix):]
        if time.monotonic() >= deadline or monitor.waitForAbort(STEP):
            return 'error:timeout'


def _hand_over(action, done, key=None):
    if not xbmc.getCondVisibility('System.HasAddon(%s)' % services.SUBTITLES):
        return _result(False, NO_ADDON)
    token = secrets.token_hex(16)
    path = HANDOFF % token
    try:
        if key is not None:
            _write(path, json.dumps({'key': key, 'ts': time.time()}))
        xbmc.executebuiltin('RunScript(%s,action=%s,token=%s)' % (services.SUBTITLES, action, token))
        answer = _wait(token)
    except OSError as exc:
        _log('%s not sent (%s)' % (action, type(exc).__name__), 'WARNING')
        return _result(False, _FAILED)
    finally:
        if key is not None:
            _delete(path)
    _log('%s -> %s' % (action, answer))
    if answer == 'ok':
        return _result(True, done)
    return _result(False, ERRORS.get(answer.partition(':')[2], _FAILED))
