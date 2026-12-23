# -*- coding: utf-8 -*-
"""The Account Hub's entry points (router modes account_hub and accounts_sync; the older mode names open the Hub too).

services.py = what can be connected and its live state; auth_flows.py = connect / disconnect; static_mirror.py and the two OAuth
mirrors in host_repairs/ = Umbrella's copies; qr_helper.py = the QR image.
"""
import xbmc
import xbmcgui

from resources.libs.accounts_auth import services
from resources.libs.common import logging
from resources.libs.common.config import CONFIG

TITLE = 'חיבור חשבונות'


def open_hub():
    """Open the accounts screen. For now it is POV's own My Services: pov_native=1 keeps patches/pov_myservices from sending the
    call straight back here."""
    if not services.installed(services.POV):
        xbmcgui.Dialog().ok(TITLE, 'התוסף POV לא מותקן, ולכן אין עדיין לאן לחבר חשבונות.\nהפעל את Kodi מחדש כדי שהבילד יתקין אותו, ונסה שוב.')
        return
    xbmc.executebuiltin('RunPlugin(plugin://%s/?mode=myservices&pov_native=1)' % services.POV)


def sync_all_now(notify=False):
    """Bring every Umbrella copy in line with POV now. {'static': {id: status}, 'mdblist': status, 'trakt': status}.

    MDBList before Trakt, as in host_repairs/flow/umbrella_steps: both claim Umbrella's watched source, and the first one wins.
    reclaim=True because a person asked for it. May take a few seconds (the Trakt mirror waits out a write of Umbrella's)."""
    from resources.libs.accounts_auth import static_mirror
    from resources.libs.host_repairs import mdblist_umbrella_mirror, trakt_umbrella_mirror
    results = {}
    for name, step in (('static', static_mirror.sync), ('mdblist', lambda: mdblist_umbrella_mirror.mirror(reclaim=True)),
                       ('trakt', trakt_umbrella_mirror.mirror)):
        try:
            results[name] = step()
        except Exception as exc:
            results[name] = 'write_failed'
            logging.log('[Account Hub] {0} sync failed: {1}'.format(name, type(exc).__name__), level=xbmc.LOGWARNING)
    logging.log('[Account Hub] sync: {0}'.format(results), level=xbmc.LOGINFO)
    if notify:
        if not services.installed(services.UMBRELLA):
            message = 'Umbrella לא מותקן, אין מה לסנכרן'
        elif 'write_failed' in [results['mdblist'], results['trakt']] + list((results['static'] or {}).values()):
            message = 'חלק מהחשבונות לא סונכרנו, נסה שוב'
        else:
            message = 'החשבונות סונכרנו ל-Umbrella'
        logging.log_notify(CONFIG.ADDONTITLE, message)
    return results
