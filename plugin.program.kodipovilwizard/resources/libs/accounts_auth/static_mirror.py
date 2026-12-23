# -*- coding: utf-8 -*-
"""POV -> Umbrella for the logins that never rotate: TorBox, AllDebrid, Premiumize, Offcloud, Easynews.

One key works in any number of add-ons, so the user connects in POV and this copies it. The rules, per service:

  * Umbrella is empty                      -> fill it;
  * Umbrella holds the copy we wrote       -> keep it equal to POV's, and empty it when the user disconnects POV;
  * Umbrella holds anything else           -> it is the user's own account: never touched.

"The copy we wrote" is a fingerprint in mirror_state (for Easynews: of the user name, never of the password). The same key on
both sides counts as our copy too, so a lost state file does not strand an old key in Umbrella.

Umbrella's enable switches are the user's: they are never written, except easynews.enable, which Umbrella ships OFF, when an
empty Umbrella gets its Easynews login (and back to off when that login is taken away again).

"POV is disconnected" needs POV's settings file to say so: the id is there and empty. A missing or unreadable file is no answer.
"""
from resources.libs.accounts_auth import mirror_state, services

FILLED, UPDATED, CLEARED = 'filled', 'updated', 'cleared'
SYNCED, FOREIGN, IDLE, FAILED = 'synced', 'foreign', 'idle', 'write_failed'


def _log(message, level='INFO'):
    try:
        from resources.libs.host_repairs import kodi_utils
        kodi_utils.log('static_mirror: ' + message, level=level)
    except Exception:
        pass


def _mark(service, token, account):
    return mirror_state.fingerprint(account if service['id'] == 'easynews' else token)


def _plan(service, pov, umbrella, owned):
    """(status, pairs to write to Umbrella, the fingerprint to record: None = leave the record, '' = drop it)."""
    here, there = service[services.POV], service[services.UMBRELLA]
    token, account = pov.get(here['token'], ''), pov.get(here['account'], '')
    umb_token, umb_account = umbrella.get(there['token'], ''), umbrella.get(there['account'], '')
    easynews = service['id'] == 'easynews'
    empty = not umb_token and not (easynews and umb_account)
    ours = bool(owned) and not empty and _mark(service, umb_token, umb_account) == owned
    pairs = [(there['account'], account), (there['token'], token)]

    if services.is_connected(service, services.POV, pov):
        mark = _mark(service, token, account)
        if umb_token == token and (not easynews or umb_account == account):
            return SYNCED, [], mark
        if empty:
            if easynews and services.is_enabled(here, pov):
                pairs.append((there['enable'], 'true'))
            return FILLED, pairs, mark
        if ours:
            return UPDATED, pairs, mark
        return FOREIGN, [], ''
    if pov.get(here['token']) != '':
        return IDLE, [], None       # never stored (no answer), or half of a login
    if ours:
        pairs = [(there['token'], ''), (there['account'], '')]
        if easynews:
            pairs.append((there['enable'], 'false'))
        return CLEARED, pairs, ''
    return IDLE, [], '' if owned else None


def sync(only=None):
    """Bring Umbrella in line with POV for the static services (all, or the ids in `only`). {service id: status}; {} when one of
    the two add-ons is missing or its settings cannot be read. Never raises, never logs a value."""
    try:
        return _sync(services.STATIC_IDS if only is None else [i for i in services.STATIC_IDS if i in only])
    except Exception as exc:
        _log('failed: ' + type(exc).__name__, 'WARNING')
        return {}


def _sync(ids):
    if not ids or not services.installed(services.POV) or not services.installed(services.UMBRELLA):
        return {}
    pov = services.read_values(services.POV)
    if not pov:
        return {}
    umbrella = services.read_values(services.UMBRELLA)
    if umbrella is None:
        return {}
    state = mirror_state.load(mirror_state.STATIC)
    plans = {i: _plan(services.BY_ID[i], pov, umbrella, state.get(i, '')) for i in ids}
    wanted = [pair for _status, pairs, _mark_ in plans.values() for pair in pairs]
    failed = []
    if wanted:
        from resources.libs.host_repairs import addon_settings_safe
        _changed, _restored, failed = addon_settings_safe.apply(
            services.UMBRELLA, tuple(wanted), guard_property=services.UMBRELLA_GUARD_PROPERTY)
    out = {}
    for ident, (status, pairs, mark) in plans.items():
        if any(key in failed for key, _value in pairs):
            out[ident] = FAILED         # the record stays as it was; the next pass tries again
            continue
        out[ident] = status
        if mark:
            state[ident] = mark
        elif mark == '':
            state.pop(ident, None)
    mirror_state.save(mirror_state.STATIC, state)
    written = ['%s=%s' % (i, s) for i, s in out.items() if s in (FILLED, UPDATED, CLEARED, FAILED)]
    if written:
        _log('Umbrella: ' + ', '.join(written), 'WARNING' if FAILED in out.values() else 'INFO')
    return out
