# -*- coding: utf-8 -*-
"""Which Umbrella logins are OUR copies of POV's: a small JSON per mirror in the Wizard's data folder of the current profile.

It holds only short SHA-256 fingerprints, never a credential, and never anything derived from an Easynews password (a password
is guessable, so even its hash is one; static_mirror passes the user name). A missing or broken file means "nothing is ours":
the mirrors then leave what stands in Umbrella alone. provisioning/clean_reinstall.py deletes the files with the rest of the state.
"""
import hashlib
import json
import os

STATIC = 'static'
TRAKT = 'trakt'


def _path(name):
    import xbmcvfs
    return os.path.join(xbmcvfs.translatePath('special://profile/addon_data/plugin.program.kodipovilwizard/'),
                        'accounts_mirror_%s.json' % name)


def fingerprint(*parts):
    """16 hex digits that recognise a value without revealing it."""
    return hashlib.sha256('\n'.join(parts).encode('utf-8')).hexdigest()[:16]


def load(name):
    """{key: fingerprint} of one mirror. Never raises."""
    try:
        with open(_path(name), encoding='utf-8') as handle:
            data = json.load(handle)
    except Exception:
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def save(name, data):
    """Write one mirror's fingerprints, only when they changed. False when that failed (the next pass tries again)."""
    if load(name) == data:
        return True
    try:
        path = _path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = '%s.%d.tmp' % (path, os.getpid())
        with open(temp, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, sort_keys=True)
        os.replace(temp, path)
        return True
    except Exception:
        return False


def forget_all():
    """POV's settings were rebuilt from a damaged file: an empty token there is no longer "the user disconnected"."""
    save(STATIC, {})
    save(TRAKT, {})
