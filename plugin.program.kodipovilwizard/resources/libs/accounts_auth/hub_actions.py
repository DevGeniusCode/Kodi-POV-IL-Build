# -*- coding: utf-8 -*-
"""What the buttons of the Account Hub do, shared by the TV window (hub_window) and the phone page (phone_server).

Reads:   snapshot() (services, Umbrella, the master profile), sessions() (the logins), jobs(), watched_pending()
Logins:  start(service_id), cancel(session_id)      the shared auth_flows.ENGINE does the work
Writes:  save_easynews, save_gemini, clear_gemini, disconnect, watched_source, sync_umbrella, sync_master, copy_realdebrid

A write returns a job dict at once and runs on a thread of its own, one at a time, so a click on the TV and a click on the phone
never write together and neither screen waits for the network. Any thread may call any method; nothing here touches a window.
`on_change` is called (from any thread) when something the screens show has changed: it may only set a flag.

A job dict holds an id, an action name, a state and a Hebrew sentence. No credential, no exception text.
"""
import threading
import time
import uuid

from resources.libs.accounts_auth import auth_flows, gemini_bridge, services

RUNNING, DONE, FAILED = 'running', 'done', 'failed'
READ_TTL = 4.0          # seconds a snapshot serves both screens (a read parses POV's and Umbrella's settings files)
KEEP_JOBS = 12
LIVE = frozenset((auth_flows.STARTING, auth_flows.WAITING, auth_flows.SAVING))
WATCHED_NAMES = {'trakt': 'Trakt', 'mdblist': 'MDBList'}


def _log(message, level='INFO'):
    try:
        from resources.libs.host_repairs import kodi_utils
        kodi_utils.log('account hub: ' + message, level=level)
    except Exception:
        pass


def names(idents):
    return ', '.join(services.BY_ID[i]['name'] for i in idents)


class Closed(Exception):
    """The Hub is closing: nothing new is started."""


class Actions:
    def __init__(self, engine=None, on_change=None):
        self.engine = engine or auth_flows.ENGINE
        self._on_change = on_change or (lambda: None)
        self._lock = threading.Lock()           # the fields below
        self._serial = threading.Lock()         # one write at a time
        self._read_lock = threading.Lock()      # one reader of the settings files at a time
        self._jobs = []
        self._answered = set()                  # sessions whose "Trakt or MDBList?" was answered
        self._from_phone = set()
        self._cache = None                      # (when, state of the logins, snapshot)
        self._closed = False
        self._older = {view['session'] for view in self.engine.sessions()}

    # ------------------------------------------------------------ reads
    def sessions(self):
        """The logins started since this Hub opened, the oldest first."""
        return [view for view in self.engine.sessions() if view['session'] not in self._older]

    def live_sessions(self):
        return [view for view in self.sessions() if view['state'] in LIVE]

    def invalidate(self):
        with self._lock:
            self._cache = None

    def snapshot(self):
        """{'services': services.inspect_all(), 'umbrella_installed', 'secondary_profile', 'watched_source'}; safe to show."""
        with self._read_lock:
            logins = tuple((view['session'], view['state']) for view in self.sessions())
            with self._lock:
                cached = self._cache
            if cached and cached[1] == logins and time.monotonic() - cached[0] < READ_TTL:
                return cached[2]
            from resources.libs.profiles import profile_connections
            value = {'services': services.inspect_all(), 'umbrella_installed': services.installed(services.UMBRELLA),
                     'secondary_profile': profile_connections.master_has_syncable_debrid(), 'watched_source': self._watched_source()}
            with self._lock:
                self._cache = (time.monotonic(), logins, value)
            return value

    @staticmethod
    def _watched_source():
        stored = (services.read_values(services.POV) or {}).get(services.POV_WATCHED['provider'], '')
        return next((name for name, row in services.WATCHED_VALUES.items() if row[0] == stored), 'local')

    def jobs(self):
        with self._lock:
            return [dict(job) for job in self._jobs]

    def watched_pending(self):
        """The login that raised the question "which service keeps the watched ticks?" and was not answered yet, or None."""
        with self._lock:
            answered = set(self._answered)
        asking = [view for view in self.sessions() if view['state'] == auth_flows.CONNECTED and view['needs_watched_choice']
                  and view['session'] not in answered]
        if not asking or not both_trackers_connected(self.snapshot()):
            return None
        return asking[-1]

    def from_phone(self, session_id):
        with self._lock:
            return session_id in self._from_phone

    # ------------------------------------------------------------ logins
    def start(self, service_id, phone=False):
        """Start a login, or join the one that already runs for this service. The session dict."""
        with self._lock:
            if self._closed:
                raise Closed
            view = next((v for v in self.live_sessions() if v['service'] == service_id), None)
            if view is None:
                view = self.engine.start(service_id)
                if phone:
                    self._from_phone.add(view['session'])
        self._on_change()
        return view

    def cancel(self, session_id=''):
        """Stop one login, or every one of them. False for an unknown id."""
        known = [view['session'] for view in self.live_sessions() if session_id in ('', view['session'])]
        for ident in known:
            self.engine.cancel(ident)
        self._on_change()
        return bool(known) or not session_id

    # ------------------------------------------------------------ writes
    def save_easynews(self, username, password):
        def work():
            result = auth_flows.save_easynews(username, password)
            good = result['state'] == auth_flows.CONNECTED
            return good, 'פרטי Easynews נשמרו' if good else result['error_text']
        return self._submit('easynews', 'easynews', work)

    def save_gemini(self, api_key):
        def work():
            result = gemini_bridge.save_gemini_key(api_key)
            return result['ok'], result['message']
        return self._submit('gemini_save', 'gemini', work)

    def clear_gemini(self):
        def work():
            result = gemini_bridge.clear_gemini_key()
            return result['ok'], result['message']
        return self._submit('gemini_clear', 'gemini', work)

    def disconnect(self, service_id):
        name = services.BY_ID[service_id]['name']

        def work():
            for view in self.live_sessions():
                if view['service'] == service_id:
                    self.engine.cancel(view['session'])     # a login that finishes now would undo this
            result = auth_flows.disconnect_service(service_id)
            if result['state'] != services.DISCONNECTED:
                return False, result['error_text']
            if result['revoked'] is False:
                return True, '%s נותק כאן, אבל האתר לא אישר את הביטול. אפשר להסיר את ההרשאה גם באתר' % name
            return True, '%s נותק' % name
        return self._submit('disconnect', service_id, work)

    def watched_source(self, source):
        if source not in WATCHED_NAMES:
            raise ValueError(source)
        asked = {view['session'] for view in self.sessions() if view['needs_watched_choice']}
        with self._lock:
            new = asked - self._answered
            self._answered |= new

        def work():
            good = auth_flows.set_watched_source(source)['pov']
            if not good:
                with self._lock:
                    self._answered -= new       # ask again
            return good, ('סימוני הצפייה נשמרים מעכשיו ב-%s' if good else 'לא ניתן לבחור עכשיו ב-%s') % WATCHED_NAMES[source]
        return self._submit('watched_source', source, work)

    def sync_umbrella(self):
        def work():
            from resources.libs.accounts_auth import hub
            return hub.sync_message(hub.sync_all_now())
        return self._submit('sync_umbrella', '', work)

    def sync_master(self, include_rd=False):
        """The static services of the master profile; its Real-Debrid login too only when include_rd is exactly True."""
        def work():
            from resources.libs.profiles import profile_connections
            result = profile_connections.sync_static_debrid_from_master()
            if include_rd is True:
                more = profile_connections.copy_realdebrid_from_master()
                result = {key: result[key] + more[key] for key in result}
            return _copied(result)
        return self._submit('sync_master', '', work)

    def copy_realdebrid(self):
        def work():
            from resources.libs.profiles import profile_connections
            return _copied(profile_connections.copy_realdebrid_from_master())
        return self._submit('copy_realdebrid', 'realdebrid', work)

    def _submit(self, action, service_id, work):
        with self._lock:
            if self._closed:
                raise Closed
            for job in self._jobs:
                if job['state'] == RUNNING and (job['action'], job['service_id']) == (action, service_id) and action not in ('easynews', 'gemini_save'):
                    return dict(job)            # the same button on the other screen, or a double click
            job = {'job': uuid.uuid4().hex, 'action': action, 'service_id': service_id, 'state': RUNNING, 'message': ''}
            self._jobs = self._jobs[-KEEP_JOBS:] + [job]
            view = dict(job)
        threading.Thread(target=self._run, args=(job, work), name='povil-hub-' + action, daemon=True).start()
        self._on_change()
        return view

    def _run(self, job, work):
        with self._serial:
            try:
                good, message = work()
            except Exception as exc:
                _log('%s failed (%s)' % (job['action'], type(exc).__name__), 'WARNING')
                good, message = False, auth_flows.ERRORS['internal']
            with self._lock:
                self._cache = None
                job.update(state=DONE if good else FAILED, message=message)
        self._on_change()

    # ------------------------------------------------------------ the end
    def close(self):
        """Refuse new work and stop the logins. What already runs goes on: see busy()."""
        with self._lock:
            self._closed = True
        self.engine.cancel_all()

    def busy(self):
        """A write is still under way (a cancelled login that is already saving counts)."""
        return any(job['state'] == RUNNING for job in self.jobs()) or any(v['state'] == auth_flows.SAVING for v in self.sessions())


def both_trackers_connected(snapshot):
    connected = {row['id'] for row in snapshot['services'] if row['state'] in (services.CONNECTED, services.CONNECTED_DISABLED)}
    return {'trakt', 'mdblist'} <= connected


def real_debrid_missing(snapshot):
    """The master profile has a Real-Debrid login where this profile has none."""
    states = {row['id']: row['state'] for row in snapshot['services']}
    flags = snapshot['secondary_profile']
    return any(flags[flag] and states.get(ident) == services.DISCONNECTED
               for flag, ident in (('has_rd_pov', 'realdebrid'), ('has_rd_umbrella', 'realdebrid_umbrella')))


def _copied(result):
    if result['failed']:
        return False, 'לא הכול הועתק. לא נשמרו: %s' % names(result['failed'])
    if result['copied']:
        return True, 'הועתקו מהפרופיל הראשי: %s' % names(result['copied'])
    return True, 'אין בפרופיל הראשי חיבורים שחסרים כאן'
