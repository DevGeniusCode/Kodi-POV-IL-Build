# File: plugin.program.kodipovilwizard/resources/libs/patches/pov_myservices.py
"""
POV My Services -> the Wizard's Account Hub
-------------------------------------------
Wraps modules/myservices.authorize (the target of POV's mode=myservices). The route passes no parameters on, so they are read
from the plugin's own address, sys.argv[2]:

  mode=myservices                              opens the Account Hub;
  mode=myservices&pov_native=1                 POV's own screen (also when the Wizard is not installed);
  mode=myservices&clear_cache=<name>&silent=1  drops one account's cached lists, without POV's confirmation dialog.
"""
import sys
from urllib.parse import parse_qsl

import xbmc

WIZARD_ID = 'plugin.program.kodipovilwizard'
HUB_ACTION = 'RunPlugin(plugin://%s/?mode=account_hub)' % WIZARD_ID

# modules/cache.clear_cache wipes POV's MAIN list cache for a name it does not know, so only these are passed on.
ACCOUNT_CACHES = frozenset(('trakt', 'mdblist', 'tmdblist', 'pm_cloud', 'oc_cloud', 'tb_cloud', 'rd_cloud', 'ad_cloud', 'easynews'))


def _params():
    try:
        return dict(parse_qsl(sys.argv[2].lstrip('?')))
    except Exception:
        return {}


def get_authorize_override(orig_authorize):
    """The replacement of authorize(); `orig_authorize` is POV's own."""

    def authorize_wrapper():
        params = _params()
        cache_name = params.get('clear_cache')
        if cache_name:
            if cache_name not in ACCOUNT_CACHES or params.get('silent') != '1':
                return None
            from modules import cache
            return cache.clear_cache(cache_name, silent=True)
        if params.get('pov_native') == '1' or not xbmc.getCondVisibility('System.AddonIsEnabled(%s)' % WIZARD_ID):
            return orig_authorize()
        xbmc.executebuiltin(HUB_ACTION)
        return None

    return authorize_wrapper
