# -*- coding: utf-8 -*-
"""The Account Hub's entry points (router modes account_hub and accounts_sync; the older mode names open the Hub too).

services.py = what can be connected and its live state; auth_flows.py = connect / disconnect; static_mirror.py and the two OAuth
mirrors in host_repairs/ = Umbrella's copies; fentastic_ratings.py = FENtastic's ratings; qr_helper.py = the QR image. On top of them, for the two screens of the Hub:
hub_actions.py = what a button does (one queue for both screens); hub_window.py = the TV window; phone_server.py + phone_ui.py =
the page a phone on the same network opens. The router asks for the parent's code before it calls anything here in a child profile.
"""
import xbmc
import xbmcgui

from resources.libs.accounts_auth import services
from resources.libs.common import logging
from resources.libs.common.config import CONFIG

TITLE = 'חיבור חשבונות'


def open_hub():
    """Open the accounts window and stay until it is closed."""
    if not services.installed(services.POV):
        xbmcgui.Dialog().ok(TITLE, 'התוסף POV לא מותקן, ולכן אין עדיין לאן לחבר חשבונות.\nהפעל את Kodi מחדש כדי שהבילד יתקין אותו, ונסה שוב.')
        return
    try:
        from resources.libs.accounts_auth import hub_window
        opened = hub_window.open_account_hub()
    except Exception as exc:
        logging.log('[Account Hub] the window failed: {0}'.format(type(exc).__name__), level=xbmc.LOGERROR)
        opened = False
    if not opened:
        open_pov_native()


def open_pov_native():
    """The fallback when our window cannot open: POV's own My Services. pov_native=1 keeps patches/pov_myservices from sending the
    call back here, so the two can never call each other in a circle."""
    xbmc.executebuiltin('RunPlugin(plugin://%s/?mode=myservices&pov_native=1)' % services.POV)


def sync_all_now(notify=False):
    """Bring every Umbrella copy and FENtastic's ratings in line with POV now.
    {'static': {id: status}, 'mdblist': status, 'trakt': status, 'fentastic': status}.

    MDBList before Trakt, as in host_repairs/flow/umbrella_steps: both claim Umbrella's watched source, and the first one wins.
    reclaim=True because a person asked for it. May take a few seconds (the Trakt mirror waits out a write of Umbrella's)."""
    from resources.libs.accounts_auth import fentastic_ratings, static_mirror
    from resources.libs.host_repairs import mdblist_umbrella_mirror, trakt_umbrella_mirror
    results = {}
    for name, step in (('static', static_mirror.sync), ('mdblist', lambda: mdblist_umbrella_mirror.mirror(reclaim=True)),
                       ('trakt', trakt_umbrella_mirror.mirror), ('fentastic', fentastic_ratings.sync)):
        try:
            results[name] = step()
        except Exception as exc:
            results[name] = 'write_failed'
            logging.log('[Account Hub] {0} sync failed: {1}'.format(name, type(exc).__name__), level=xbmc.LOGWARNING)
    logging.log('[Account Hub] sync: {0}'.format(results), level=xbmc.LOGINFO)
    if notify:
        logging.log_notify(CONFIG.ADDONTITLE, sync_message(results)[1])
    return results


def sync_message(results):
    """(went well, the Hebrew line that says so) for a result of sync_all_now()."""
    if not services.installed(services.UMBRELLA):
        from resources.libs.accounts_auth import fentastic_ratings
        ratings = results.get('fentastic')
        if ratings in (fentastic_ratings.SET, fentastic_ratings.UNCHANGED):
            return True, 'הדירוגים ב-FENtastic מחוברים דרך POV'
        if ratings == fentastic_ratings.MANUAL:
            return True, 'הדירוגים ב-FENtastic משתמשים במפתח ידני'
        if ratings in (fentastic_ratings.IDLE, fentastic_ratings.CLEARED):
            return False, 'MDBList לא מחובר ב-POV, ולכן אין דירוגים ב-FENtastic'
        if ratings == fentastic_ratings.UNKNOWN:
            return False, 'לא ניתן לסנכרן כרגע, נסה שוב בעוד רגע'
        return False, 'Umbrella לא מותקן, אין מה לסנכרן'
    if 'write_failed' in [results['mdblist'], results['trakt']] + list((results['static'] or {}).values()):
        return False, 'חלק מהחשבונות לא סונכרנו, נסה שוב'
    return True, 'החשבונות סונכרנו ל-Umbrella'
