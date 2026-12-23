"""Explicit account inheritance: into an inactive, registered profile (copy_selected), or from the master into the active one (the
last part of this file, called by the Account Hub).

Only the services whose key never rotates (accounts_auth/services.STATIC_IDS) can live in two profiles. Real-Debrid, Trakt, MDBList
and TMDb hand out rolling OAuth tokens: the first refresh in one profile would log the other one out, so they are connected in each
profile on their own, and SEPARATE_NOTE says so before the choice. The one exception is copy_realdebrid_from_master: only on the
user's explicit request, after a warning.
"""
import os
import xml.etree.ElementTree as ET

from resources.libs.accounts_auth import services
from resources.libs.profiles import profile_store

SEPARATE_NOTE = ('אפשר להעתיק לפרופיל החדש את TorBox, AllDebrid, Premiumize, Offcloud ו-Easynews.\n'
                 'את Real-Debrid, Trakt, MDBList ו-TMDb צריך לחבר בנפרד בכל פרופיל.')


def _addons():
    """POV, and Umbrella when it is installed."""
    return (services.POV, services.UMBRELLA) if services.installed(services.UMBRELLA) else (services.POV,)


def _copied_ids(service, addon):
    """The login itself and, for Easynews, the switch that ships off. A debrid service's own switch is a preference: not copied."""
    row = service[addon]
    return row['credentials'] + ((row['enable'],) if service['id'] == 'easynews' else ())


def fields(master, key):
    """{add-on: the <setting> nodes to copy} for each add-on in which the master profile holds a complete login of this service."""
    service = services.BY_ID[key]
    result = {}
    for addon in _addons():
        path = os.path.join(master, 'addon_data', addon, 'settings.xml')
        if not os.path.isfile(path):
            continue
        nodes = {node.get('id'): node for node in ET.parse(path).getroot().findall('setting')}
        values = {ident: (node.text or '').strip() for ident, node in nodes.items()}
        if services.is_connected(service, addon, values):
            result[addon] = [nodes[ident] for ident in _copied_ids(service, addon) if ident in nodes]
    return result


def available(master):
    return [(key, services.BY_ID[key]['name']) for key in services.STATIC_IDS if fields(master, key)]


def copy_selected(master, target, selected):
    from resources.libs.profiles.parental_profiles import atomic_write
    dest = profile_store.profile_path(master, target)
    if target['id'] == 0:
        raise ValueError('Accounts can only be copied to a secondary profile')
    if not set(selected).issubset(services.STATIC_IDS):
        raise ValueError('Unknown connection group')
    for key in selected:
        for addon, rows in fields(master, key).items():
            path = os.path.join(dest, 'addon_data', addon, 'settings.xml')
            settings = ET.parse(path).getroot() if os.path.isfile(path) else ET.Element('settings', {'version': '2'})
            for row in rows:
                ident = row.get('id')
                old = settings.find("setting[@id='{}']".format(ident))
                if old is not None:
                    settings.remove(old)
                settings.append(ET.fromstring(ET.tostring(row)))
            atomic_write(path, ET.tostring(settings, encoding='utf-8', xml_declaration=True))


def choose(master):
    import xbmcgui
    xbmcgui.Dialog().ok('חיבורי שירותים', SEPARATE_NOTE)
    rows = available(master)
    if not rows:
        return []
    choice = xbmcgui.Dialog().multiselect('אילו חיבורים להעתיק?', [label for _key, label in rows], preselect=list(range(len(rows))))
    return None if choice is None else [rows[i][0] for i in choice]


# ---------------------------------------------------------------- the active profile takes the master's logins (Account Hub)
REAL_DEBRID_IDS = ('realdebrid', 'realdebrid_umbrella')


def _secondary_master():
    """The master profile's folder when the ACTIVE profile is a secondary one that profiles.xml lists, else ''."""
    import xbmcvfs

    def same(path):
        return os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(active))
    try:
        master, active = xbmcvfs.translatePath('special://masterprofile/'), xbmcvfs.translatePath('special://profile/')
        if same(master):
            return ''
        profiles = [p for p in profile_store.registered_profiles(master) if p['id'] != 0]
    except (OSError, ValueError, ET.ParseError):
        return ''
    for profile in profiles:
        try:
            if same(profile_store.profile_path(master, profile)):
                return master
        except ValueError:
            continue            # a folder outside userdata
    return ''


def _stored(master, addon):
    """{setting id: value} of one add-on in the master profile; {} when there is no readable file."""
    try:
        root = ET.parse(os.path.join(master, 'addon_data', addon, 'settings.xml')).getroot()
    except (OSError, ET.ParseError):
        return {}
    return {node.get('id'): (node.text or '').strip() for node in root.iter('setting') if node.get('id')}


def _login(service, addon, values):
    """The pairs that carry one complete login, the token last ([] = the master has none)."""
    row = service.get(addon)
    if not row or not services.is_connected(service, addon, values):
        return []
    if service['id'] in REAL_DEBRID_IDS and not all(values.get(i) for i in row['credentials'] if i != row['account']):
        return []               # half a rotating login works until its first refresh, and then breaks
    pairs = [(i, values.get(i, '')) for i in _copied_ids(service, addon) if i in row['credentials'] or i in values]
    return sorted(pairs, key=lambda pair: pair[0] == row['token'])


def _take(idents, keep_existing):
    """Copy the master's logins of `idents` into the active profile's POV and Umbrella. {'copied': [ids], 'failed': [ids]}."""
    from resources.libs.accounts_auth import auth_flows
    out = {'copied': [], 'failed': []}
    master = _secondary_master()
    if not master:
        return out
    for addon in (a for a in _addons() if services.installed(a)):
        theirs, mine = _stored(master, addon), services.read_values(addon) or {}
        for ident in idents:
            service = services.BY_ID[ident]
            pairs = _login(service, addon, theirs)
            if not pairs or (keep_existing and services.is_connected(service, addon, mine)):
                continue
            try:
                auth_flows.write_settings(addon, pairs)
                done = 'copied'
            except auth_flows.AuthError:
                done = 'failed'
            if ident not in out[done]:
                out[done].append(ident)
    return out


def sync_static_debrid_from_master():
    """The master's TorBox, AllDebrid, Premiumize, Offcloud and Easynews logins, in POV and in Umbrella when it is installed. They
    replace what this profile had for the same service. {'copied': [ids], 'failed': [ids]}; nothing happens in the master itself."""
    out = _take(services.STATIC_IDS, keep_existing=False)
    if out['copied']:
        from resources.libs.accounts_auth import static_mirror
        static_mirror.sync(out['copied'])       # fills an Umbrella the master had not connected, and records whose copy it is
    return out


def copy_realdebrid_from_master():
    """The master's Real-Debrid login, tokens included: only when the user asked for exactly that. Both profiles then refresh one
    login, so one of them may be logged out later. A Real-Debrid login this profile already has is left alone."""
    return _take(REAL_DEBRID_IDS, keep_existing=True)


def master_has_syncable_debrid():
    """What the active profile could take from the master. Flags only, never a value."""
    out = {'is_secondary_profile': False, 'has_static': False, 'has_rd_pov': False, 'has_rd_umbrella': False, 'replaces_static': False}
    master = _secondary_master()
    if not master:
        return out
    out['is_secondary_profile'] = True
    for addon in (a for a in _addons() if services.installed(a)):
        theirs, mine = _stored(master, addon), services.read_values(addon) or {}
        for ident in services.STATIC_IDS:
            service = services.BY_ID[ident]
            if _login(service, addon, theirs):
                out['has_static'] = True
                token = service[addon]['token']
                if services.is_connected(service, addon, mine) and mine.get(token) != theirs.get(token):
                    out['replaces_static'] = True       # another account is connected here: ask before replacing it
        for ident, flag in zip(REAL_DEBRID_IDS, ('has_rd_pov', 'has_rd_umbrella')):
            if _login(services.BY_ID[ident], addon, theirs):
                out[flag] = True
    return out
