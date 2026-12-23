"""Explicit account inheritance into an inactive, registered profile.

Only the services whose key never rotates (accounts_auth/services.STATIC_IDS) can live in two profiles. Real-Debrid, Trakt, MDBList
and TMDb hand out rolling OAuth tokens: the first refresh in one profile would log the other one out, so they are connected in each
profile on their own, and SEPARATE_NOTE says so before the choice.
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
