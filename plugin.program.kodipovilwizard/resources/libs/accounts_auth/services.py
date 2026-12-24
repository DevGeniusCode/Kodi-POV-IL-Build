# -*- coding: utf-8 -*-
"""Account Hub: the one registry of the services the Hub connects, and a reader of their live state.

Everything that needs a credential's setting id takes it from here: auth_flows, static_mirror, profiles/profile_connections,
host_repairs/addon_settings_safe and .github/scripts/check_accounts_schema.py (which checks every id below against the current
POV and Umbrella). Checked by hand against POV 6.12.12 and Umbrella 6.8.04.

The registry half is stdlib-only and imports nothing of Kodi, so the CI and the offline tests can import this file as it is.
The reader half (inspect, inspect_all) reads the two add-ons' stored settings.xml, the single source of truth: no copy of a
login's state is kept anywhere. Nothing here returns or logs a credential.

TRAP: POV's {pm,oc,tb,rd,ad}.expires are sliders ("warn me N days before my subscription ends"), not token expiries. Only
trakt.expires and mdblist.expires are.
"""
import re

POV = 'plugin.video.pov'
UMBRELLA = 'plugin.video.umbrella'
SUBTITLES = 'service.subtitles.kodipovilai'
FENTASTIC = 'skin.fentastic'
GEMINI_PROPERTY = 'kodipovilai.gemini.configured'   # Window(10000), published by the subtitle add-on; its settings are never read
UMBRELLA_GUARD_PROPERTY = 'umbrella.updateSettings'

# How a service gets from POV to Umbrella
STATIC = 'static'          # one key that never rotates: copied POV -> Umbrella by static_mirror
SEPARATE = 'separate'      # rotating OAuth pair, one login per add-on (a shared pair would log one of them out)
MIRRORED = 'mirrored'      # OAuth with a mirror of its own (host_repairs/trakt_umbrella_mirror, mdblist_umbrella_mirror)
POV_ONLY = 'pov_only'
EXTERNAL = 'external'      # another add-on owns it; the Hub only shows its state and starts its own flow

# States of inspect()
DISCONNECTED = 'disconnected'
CONNECTED = 'connected'
CONNECTED_DISABLED = 'connected_disabled'
UNAVAILABLE = 'unavailable'     # the add-on that holds the login is not installed
STATE_LABELS = {
    DISCONNECTED: 'לא מחובר',
    CONNECTED: 'מחובר',
    CONNECTED_DISABLED: 'מחובר, כבוי',
    UNAVAILABLE: 'התוסף לא מותקן',
}

# States of the Umbrella copy
SYNCED = 'synced'
NOT_SYNCED = 'not_synced'
OTHER_ACCOUNT = 'other_account'
UMBRELLA_LABELS = {
    SYNCED: 'מסונכרן ל-Umbrella',
    NOT_SYNCED: 'עדיין לא מסונכרן ל-Umbrella',
    OTHER_ACCOUNT: 'ב-Umbrella מחובר חשבון אחר',
}

# Where FENtastic's ratings come from (accounts_auth/fentastic_ratings); '' while another skin is active
RATINGS_POV = 'pov'
RATINGS_MANUAL = 'manual'
RATINGS_OFF = 'off'
RATINGS_LABELS = {
    RATINGS_POV: 'דירוגים ב-FENtastic: דרך POV',
    RATINGS_MANUAL: 'דירוגים ב-FENtastic: מפתח ידני',
    RATINGS_OFF: 'דירוגים ב-FENtastic: לא מוגדר',
}


def _debrid(ident, name, prefix, umb_token, umb_account, icon):
    """The five debrid services POV holds as <prefix>.token + <prefix>.account_id."""
    return {
        'id': ident, 'name': name, 'kind': STATIC, 'group': 'debrid', 'icon': icon, 'auth': 'device',
        'description': 'שירות Debrid. מתחברים פעם אחת, והחיבור עובר גם ל-Umbrella',
        POV: {'token': prefix + '.token', 'account': prefix + '.account_id',
              'credentials': (prefix + '.token', prefix + '.account_id'),
              'enable': prefix + '.enabled', 'torrent_enable': prefix + '.torrent.enabled', 'cache': prefix + '_cloud'},
        UMBRELLA: {'token': umb_token, 'account': umb_account, 'credentials': (umb_token, umb_account),
                   'enable': ident + '.enable'},
    }


# Per add-on: 'token' decides "connected"; 'credentials' = every id a disconnect empties; 'account' = the name shown.
SERVICES = (
    {
        'id': 'realdebrid', 'name': 'Real-Debrid', 'kind': SEPARATE, 'group': 'debrid', 'icon': 'realdebrid.png', 'auth': 'device',
        'description': 'שירות Debrid. החיבור הזה הוא ל-POV בלבד',
        POV: {'token': 'rd.token', 'account': 'rd.account_id',
              'credentials': ('rd.token', 'rd.refresh', 'rd.secret', 'rd.client_id', 'rd.account_id'),
              'enable': 'rd.enabled', 'torrent_enable': 'rd.torrent.enabled', 'cache': 'rd_cloud'},
    },
    {
        'id': 'realdebrid_umbrella', 'name': 'Real-Debrid (Umbrella)', 'kind': SEPARATE, 'group': 'debrid', 'icon': 'realdebrid.png',
        'auth': 'device', 'description': 'חיבור נפרד של אותו חשבון Real-Debrid, עבור Umbrella',
        UMBRELLA: {'token': 'realdebridtoken', 'account': 'realdebridusername',
                   'credentials': ('realdebridtoken', 'realdebridrefresh', 'realdebridsecret', 'realdebrid.clientid',
                                   'realdebridusername'),
                   'enable': 'realdebrid.enable'},
    },
    _debrid('torbox', 'TorBox', 'tb', 'torboxtoken', 'torbox.username', 'torbox.png'),
    _debrid('alldebrid', 'AllDebrid', 'ad', 'alldebridtoken', 'alldebridusername', 'alldebrid.png'),
    _debrid('premiumize', 'Premiumize', 'pm', 'premiumizetoken', 'premiumizeusername', 'premiumize.png'),
    _debrid('offcloud', 'Offcloud', 'oc', 'offcloudtoken', 'offcloud.username', 'offcloud.png'),
    {
        'id': 'easynews', 'name': 'Easynews', 'kind': STATIC, 'group': 'debrid', 'icon': 'easynews.png', 'auth': 'password',
        'description': 'שם משתמש וסיסמה. החיבור עובר גם ל-Umbrella',
        POV: {'token': 'easynews_password', 'account': 'easynews_user', 'credentials': ('easynews_user', 'easynews_password'),
              'enable': 'provider.easynews', 'cache': 'easynews'},
        UMBRELLA: {'token': 'easynews.password', 'account': 'easynews.user',
                   'credentials': ('easynews.user', 'easynews.password'), 'enable': 'easynews.enable'},
    },
    {
        'id': 'trakt', 'name': 'Trakt', 'kind': MIRRORED, 'group': 'lists', 'icon': 'trakt.png', 'auth': 'device',
        'description': 'היסטוריית צפייה, רשימות והמשך צפייה. החיבור עובר גם ל-Umbrella',
        POV: {'token': 'trakt.token', 'account': 'trakt_user',
              'credentials': ('trakt.token', 'trakt.refresh', 'trakt.expires', 'trakt_user'), 'cache': 'trakt'},
        UMBRELLA: {'token': 'trakt.user.token', 'account': 'trakt.user.name',
                   'credentials': ('trakt.user.token', 'trakt.refreshtoken', 'trakt.token.expires', 'trakt.user.name',
                                   'trakt.authed.clientid', 'trakt.isauthed')},
    },
    {
        'id': 'mdblist', 'name': 'MDBList', 'kind': MIRRORED, 'group': 'lists', 'icon': 'mdblist.png', 'auth': 'device',
        'description': 'רשימות, היסטוריית צפייה ודירוגים ב-FENtastic. עובר גם ל-Umbrella',
        POV: {'token': 'mdblist.token', 'account': 'mdblist_user',
              'credentials': ('mdblist.token', 'mdblist.refresh', 'mdblist.expires', 'mdblist_user'), 'cache': 'mdblist'},
        UMBRELLA: {'token': 'mdblist.token', 'account': '', 'credentials': ('mdblist.token', 'mdblist.refresh.token')},
    },
    {
        'id': 'tmdb', 'name': 'TMDb', 'kind': POV_ONLY, 'group': 'lists', 'icon': 'tmdb.png', 'auth': 'device',
        'description': 'הרשימות והמועדפים שלך ב-TMDb, עבור POV בלבד',
        POV: {'token': 'tmdb.token', 'account': 'tmdb.username',
              'credentials': ('tmdb.token', 'tmdb.account_id', 'tmdb.session_id', 'tmdb.session_account_id', 'tmdb.username'),
              'cache': 'tmdblist'},
    },
    {
        'id': 'gemini', 'name': 'Gemini', 'kind': EXTERNAL, 'group': 'ai', 'icon': 'gemini.png', 'auth': 'external',
        'description': 'מפתח לתרגום כתוביות ב-AI, מנוהל בתוסף הכתוביות',
        'action': 'RunScript(%s,action=connect_gemini)' % SUBTITLES,
    },
)
BY_ID = {service['id']: service for service in SERVICES}
STATIC_IDS = tuple(s['id'] for s in SERVICES if s['kind'] == STATIC)

# What a missing value means: the add-ons' own defaults of the switches above.
SWITCH_DEFAULTS = {'provider.easynews': 'false', 'easynews.enable': 'false'}    # every other switch ships on

# The application ids and secrets the flows present (declared, with a working default, in POV's settings.xml).
POV_APP_IDS = ('trakt.client_id', 'trakt.client_secret', 'mdblist.client_id', 'tmdb_read_token')
# Umbrella run as POV's Trakt application (trakt_umbrella_mirror).
UMBRELLA_APP_IDS = ('trakt.clientid', 'trakt.clientsecret', 'traktuserkey.customenabled')
# Umbrella's own TMDb login: the Hub does not connect it (v1), but it is a credential all the same.
UMBRELLA_TMDB_IDS = ('tmdb.v4.accesstoken', 'tmdb.v4.accountid', 'tmdb.v4.readtoken', 'tmdb.sessionid', 'tmdb.apikey',
                     'tmdbusername', 'tmdbpassword')

# Which service watched ticks and resume points come from. POV: *_indicators_active = "that service is connected".
POV_WATCHED = {'trakt_active': 'trakt_indicators_active', 'mdblist_active': 'mdbl_indicators_active', 'provider': 'watched_indicators'}
UMBRELLA_WATCHED = {'indicators': 'indicators.alt', 'scrobble': 'scrobble.source',
                    'indicators_label': 'indicators', 'scrobble_label': 'scrobble'}
WATCHED_VALUES = {      # source: (POV watched_indicators, Umbrella's number, Umbrella's label)
    'local': ('0', '0', 'Local'),
    'trakt': ('1', '1', 'Trakt'),
    'mdblist': ('2', '3', 'MDBList'),
}


def credential_ids(addon_id):
    """Every credential / account id of one add-on, from the table above."""
    out = [i for s in SERVICES for i in s.get(addon_id, {}).get('credentials', ())]
    if addon_id == POV:
        out += POV_APP_IDS
    elif addon_id == UMBRELLA:
        out += [i for i in UMBRELLA_APP_IDS if i != 'traktuserkey.customenabled'] + list(UMBRELLA_TMDB_IDS)
    return tuple(dict.fromkeys(out))


def switch_ids(addon_id):
    """Every switch and watched-state id of one add-on."""
    out = [s[addon_id][k] for s in SERVICES if addon_id in s for k in ('enable', 'torrent_enable') if s[addon_id].get(k)]
    out += (POV_WATCHED if addon_id == POV else UMBRELLA_WATCHED).values()
    if addon_id == UMBRELLA:
        out.append('traktuserkey.customenabled')
    return tuple(dict.fromkeys(out))


ALL_CREDENTIAL_IDS = frozenset(credential_ids(POV) + credential_ids(UMBRELLA))

# Umbrella also holds logins the Hub knows nothing about (Simkl, Scrob, PunchPlay, a custom Trakt ...). Their tokens rotate too.
_CREDENTIAL_NAME = re.compile(r'token|secret|password|apikey|api_key|refresh_?token|session_?id|\bauthed\b|isauthed|'
                              r'(?:^|[._])user(?:$|[._]?name$)|username$', re.I)


def is_credential_id(setting_id):
    """True for a setting that holds a login: a token, its expiry, a password or an account name."""
    return setting_id in ALL_CREDENTIAL_IDS or bool(_CREDENTIAL_NAME.search(setting_id or ''))


# ---------------------------------------------------------------- live state (Kodi is imported inside the functions)
def read_values(addon_id):
    """{setting id: value} as stored on disk by `addon_id` in the current profile. {} = nothing stored yet, None = unreadable."""
    import os
    import xml.etree.ElementTree as ET
    try:
        import xbmcvfs
        path = xbmcvfs.translatePath('special://profile/addon_data/%s/settings.xml' % addon_id)
    except Exception:
        return None
    if not os.path.isfile(path):
        return {}
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    return {node.get('id'): (node.text or '').strip() for node in root.iter('setting') if node.get('id')}


def installed(addon_id):
    from resources.libs.host_repairs import addon_presence
    return addon_presence.installed(addon_id)


def _gemini_configured():
    try:
        import xbmcgui
        return xbmcgui.Window(10000).getProperty(GEMINI_PROPERTY) == 'true'
    except Exception:
        return False


def is_connected(service, addon_id, values):
    """The login is complete enough to work (Easynews needs both the name and the password)."""
    fields = service.get(addon_id)
    if not fields or not values or not values.get(fields['token']):
        return False
    return service['id'] != 'easynews' or bool(values.get(fields['account']))


def is_enabled(fields, values):
    switch = fields.get('enable')
    return not switch or (values.get(switch) or SWITCH_DEFAULTS.get(switch, 'true')).lower() == 'true'


def _umbrella_state(service, pov, umbrella):
    """How Umbrella's copy of a static / mirrored service compares with POV's, or '' when there is nothing to compare."""
    if service['kind'] not in (STATIC, MIRRORED) or not is_connected(service, POV, pov):
        return ''
    if not is_connected(service, UMBRELLA, umbrella):
        return NOT_SYNCED
    keys = ('token', 'account') if service['id'] == 'easynews' else ('token',)
    same = all(pov.get(service[POV][k]) == umbrella.get(service[UMBRELLA][k]) for k in keys)
    return SYNCED if same else OTHER_ACCOUNT


def inspect(service_id, pov=None, umbrella=None, has_pov=None, has_umbrella=None):
    """The live state of one service, safe to show on a screen or a web page: never a token, a password or a client id.

    The optional arguments are read_values() / installed() results a caller already has (inspect_all reads each file once)."""
    service = BY_ID[service_id]
    out = {'id': service_id, 'name': service['name'], 'group': service['group'], 'kind': service['kind'], 'auth': service['auth'],
           'icon': service['icon'], 'description': service['description'], 'account': '', 'torrents_enabled': True,
           'umbrella': '', 'umbrella_label': '', 'fentastic': '', 'fentastic_label': ''}
    if service['kind'] == EXTERNAL:
        state = CONNECTED if _gemini_configured() else DISCONNECTED if installed(SUBTITLES) else UNAVAILABLE
    else:
        host = POV if POV in service else UMBRELLA
        has_pov = installed(POV) if has_pov is None else has_pov
        has_umbrella = installed(UMBRELLA) if has_umbrella is None else has_umbrella
        pov = (read_values(POV) if pov is None else pov) or {}
        umbrella = (read_values(UMBRELLA) if umbrella is None else umbrella) or {}
        values, present = (pov, has_pov) if host == POV else (umbrella, has_umbrella)
        fields = service[host]
        if not present:
            state = UNAVAILABLE
        elif not is_connected(service, host, values):
            state = DISCONNECTED
        else:
            state = CONNECTED if is_enabled(fields, values) else CONNECTED_DISABLED
            out['account'] = values.get(fields['account'], '') if fields['account'] else ''
            torrents = fields.get('torrent_enable')
            out['torrents_enabled'] = not torrents or (values.get(torrents) or 'true').lower() == 'true'
            if has_umbrella and host == POV:
                out['umbrella'] = _umbrella_state(service, pov, umbrella)
                out['umbrella_label'] = UMBRELLA_LABELS.get(out['umbrella'], '')
    if service_id == 'mdblist':
        from resources.libs.accounts_auth import fentastic_ratings
        out['fentastic'] = fentastic_ratings.state(state in (CONNECTED, CONNECTED_DISABLED))
        out['fentastic_label'] = RATINGS_LABELS.get(out['fentastic'], '')
    out['state'] = state
    out['state_label'] = STATE_LABELS[state]
    return out


def visible_ids(has_umbrella=None):
    """The services the Hub lists: Umbrella's own Real-Debrid login only when Umbrella is installed."""
    has_umbrella = installed(UMBRELLA) if has_umbrella is None else has_umbrella
    return tuple(s['id'] for s in SERVICES if POV in s or s['kind'] == EXTERNAL or has_umbrella)


def inspect_all():
    """inspect() of every visible service, reading each settings.xml once."""
    has_pov, has_umbrella = installed(POV), installed(UMBRELLA)
    pov = (read_values(POV) if has_pov else None) or {}
    umbrella = (read_values(UMBRELLA) if has_umbrella else None) or {}
    return [inspect(i, pov, umbrella, has_pov, has_umbrella) for i in visible_ids(has_umbrella)]
