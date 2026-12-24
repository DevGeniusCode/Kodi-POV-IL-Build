# -*- coding: utf-8 -*-
"""FENtastic's ratings use the MDBList login of POV: this module keeps the note that says so.

FENtastic and its helper look at one skin string, mdblist_api_key: empty = no ratings. When MDBList is connected in POV and the
string is empty, we write MARKER there; script.fentastic.helper sees it and reads POV's login itself whenever it needs a rating.
No token and no key is ever copied: POV's token changes every month, and a skin string is shown on screens and in logs.

Any other text in the string is the viewer's own API key: it is never replaced and never cleared.

Only the ACTIVE skin's strings can be read and written, so nothing happens under another skin. Kodi answers '' for a string while a
skin is still loading, so an empty string counts only when the skin's settings file says the same.
"""
from resources.libs.accounts_auth import services

MARKER = 'pov_mdblist'          # the same text in script.fentastic.helper (ratings_fetcher.MARKER) and in SkinSettings.xml
SKIN_STRING = 'mdblist_api_key'

# What sync() did
SET, CLEARED, UNCHANGED, MANUAL, IDLE, INACTIVE, UNKNOWN = 'set', 'cleared', 'unchanged', 'manual', 'idle', 'inactive', 'unknown'


def _log(message, level='INFO'):
    try:
        from resources.libs.host_repairs import kodi_utils
        kodi_utils.log('fentastic_ratings: ' + message, level=level)
    except Exception:
        pass


def _active():
    import xbmc
    return xbmc.getSkinDir() == services.FENTASTIC


def _stored():
    """The skin string as Kodi holds it now. Never logged, never returned to a screen."""
    import xbmc
    return xbmc.getInfoLabel('Skin.String(%s)' % SKIN_STRING)


def _pov_connected():
    """True / False, or None when POV's settings cannot be read right now."""
    if not services.installed(services.POV):
        return False
    values = services.read_values(services.POV)
    return None if values is None else services.is_connected(services.BY_ID['mdblist'], services.POV, values)


def sync():
    """Bring the marker in line with POV's MDBList login. Never raises."""
    try:
        return _sync()
    except Exception as exc:
        _log('failed: ' + type(exc).__name__, 'WARNING')
        return UNKNOWN


def _sync():
    import xbmc
    from resources.libs.provisioning import update_mode
    if update_mode.services_parked():         # Kodi may be replacing the skin: no GUI call
        return UNKNOWN
    if not _active():
        return INACTIVE
    connected, stored = _pov_connected(), _stored()
    if stored and stored != MARKER:
        return MANUAL
    if connected is None:
        return UNKNOWN
    if stored == MARKER:
        if connected:
            return UNCHANGED
        xbmc.executebuiltin('Skin.Reset(%s)' % SKIN_STRING)
        _log('MDBList is not connected in POV any more: FENtastic\'s ratings are off')
        return CLEARED
    if not connected:
        return IDLE
    on_disk = services.read_values(services.FENTASTIC)
    if on_disk is None or on_disk.get(SKIN_STRING):
        return UNKNOWN                  # the skin is still loading, or its file is being written: the next pass decides
    xbmc.executebuiltin('Skin.SetString(%s,%s)' % (SKIN_STRING, MARKER))
    _log('FENtastic\'s ratings use the MDBList login of POV')
    return SET


def state(pov_connected):
    """services.RATINGS_* for the Hub's MDBList row, '' under another skin. Never the string itself."""
    try:
        from resources.libs.provisioning import update_mode
        if update_mode.services_parked() or not _active():
            return ''
        stored = _stored()
    except Exception:
        return ''
    if stored and stored != MARKER:
        return services.RATINGS_MANUAL
    return services.RATINGS_POV if stored and pov_connected else services.RATINGS_OFF
