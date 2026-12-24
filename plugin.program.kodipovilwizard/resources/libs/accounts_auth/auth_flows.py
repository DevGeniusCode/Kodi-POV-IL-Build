# -*- coding: utf-8 -*-
"""Connect and disconnect the Account Hub's services. No window here: the TV dialog and the phone page drive the same engine.

    ENGINE.start('torbox')      -> a session dict (state 'starting'); the work runs on a thread of its own
    ENGINE.status(session_id)   -> the same dict, updated: show verification_url + user_code, count expires_in down
    ENGINE.sessions()           -> all of them (the phone page and the TV window show the same logins)
    ENGINE.cancel(session_id), ENGINE.cancel_all()      (the window closed, the server stops)
    save_easynews(user, password), disconnect_service('trakt'), set_watched_source('mdblist')      blocking: not on a GUI thread

A session dict holds only what a screen may show: the address to open, the code to type, the seconds left, the state, an error
text and the account name. Tokens, device codes and client secrets stay inside this module and in the add-ons' settings.

The flows are POV 6.12.12's own (resources/lib/modules/myservices.py) and, for realdebrid_umbrella, Umbrella 6.8.04's
(resources/lib/debrid/realdebrid.py), with a time limit on every request and on every wait. TMDb's approval link goes to nobody:
POV shortens it at TinyURL and writes it to the log; here it is only shown.

Logged: service ids, states, HTTP status codes and exception names. Never an address, a body, a code or a value.
"""
import json
import re
import threading
import time
import uuid
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from resources.libs.accounts_auth import services

HTTP_TIMEOUT = 8                # seconds per request
MAX_BODY = 512 * 1024
MAX_WAIT = 1800                 # no device code is waited for longer than this, whatever the service says
ACCOUNT_TRIES = 3               # the account name, right after the login: some services need a moment
KEEP_FINISHED = 20              # finished sessions a late status() can still ask about

DEVICE_GRANT = 'urn:ietf:params:oauth:grant-type:device_code'
PREMIUMIZE_CLIENT_ID = '384733001'          # POV's own
REAL_DEBRID_CLIENT_ID = 'X245A4XAIBGVM'     # Real-Debrid's public "open source app" id, used by POV and Umbrella
REAL_DEBRID_GRANT = 'http://oauth.net/grant_type/device/1.0'

# Session states
STARTING, WAITING, SAVING = 'starting', 'waiting', 'saving'
CONNECTED, FAILED, EXPIRED, DENIED, CANCELLED = 'connected', 'failed', 'expired', 'denied', 'cancelled'
FINAL = frozenset((CONNECTED, FAILED, EXPIRED, DENIED, CANCELLED))

ERRORS = {
    'network': 'אין תשובה מהשירות. בדוק את החיבור לרשת ונסה שוב',
    'refused': 'השירות סירב לבקשה. נסה שוב בעוד כמה דקות',
    'expired': 'הקוד פג תוקף. התחל חיבור חדש',
    'denied': 'החיבור נדחה באתר השירות',
    'save_failed': 'החיבור אושר, אבל Kodi לא שמר אותו. נסה שוב',
    'pov_missing': 'התוסף POV לא מותקן',
    'umbrella_missing': 'התוסף Umbrella לא מותקן',
    'missing_fields': 'צריך למלא שם משתמש וסיסמה',
    'unsupported': 'את השירות הזה לא מחברים מכאן',
    'internal': 'שגיאה פנימית. נסה שוב',
}

_SAVE_LOCK = threading.RLock()      # one writer of settings at a time (two services can finish together)


class AuthError(Exception):
    """A flow ended. `code` is a key of ERRORS; the message never carries data of the service."""

    def __init__(self, code, state=FAILED):
        super().__init__(code)
        self.code, self.state = code, state


class Cancelled(Exception):
    """The user (or Kodi's shutdown) stopped the session."""


def _log(message, level='INFO'):
    try:
        from resources.libs.host_repairs import kodi_utils
        kodi_utils.log('auth_flows: ' + message, level=level)
    except Exception:
        pass


# ---------------------------------------------------------------- HTTP
class _SameHostRedirect(HTTPRedirectHandler):
    """Follow a redirect only inside the same https host: urllib would carry the Authorization header anywhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != 'https' or new.netloc != old.netloc:
            raise HTTPError(req.full_url, code, 'redirect refused', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _user_agent():
    """POV's own form, 'POV/<major version>.0' (TorBox shows it as the application's name)."""
    major = '6'
    try:
        from resources.libs.host_repairs import addon_presence
        major = addon_presence.addon(services.POV).getAddonInfo('version').split('.')[0] or major
    except Exception:
        pass
    return 'POV/%s.0' % major


def http(method, url, headers=None, json_body=None, form=None):
    """(status, body as a dict). A 4xx / 5xx answer is an answer; no answer at all raises AuthError('network')."""
    data = None
    headers = dict({'User-Agent': _user_agent(), 'Accept': 'application/json'}, **(headers or {}))
    if json_body is not None:
        data, headers['Content-Type'] = json.dumps(json_body).encode('utf-8'), 'application/json'
    elif form is not None:
        data, headers['Content-Type'] = urlencode(form).encode('ascii'), 'application/x-www-form-urlencoded'
    elif method == 'POST':
        data = b''
    request = Request(url, data=data, headers=headers, method=method)
    try:
        try:
            response = build_opener(_SameHostRedirect()).open(request, timeout=HTTP_TIMEOUT)
        except HTTPError as exc:
            response = exc
        with response:
            status, body = response.getcode(), response.read(MAX_BODY)
    except Exception:
        raise AuthError('network') from None        # `from None`: the original text can hold the address
    try:
        parsed = json.loads(body.decode('utf-8'))
    except ValueError:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def _ok(answer):
    """The body of a successful answer, or AuthError."""
    status, body = answer
    if status >= 300:
        _log('the service answered %s' % status, 'WARNING')
        raise AuthError('refused')
    return body


def _bearer(token, **more):
    return dict({'Authorization': 'Bearer ' + token}, **more)


# ---------------------------------------------------------------- settings of POV and Umbrella
_POV_DEFAULTS = {}


def _pov_setting(key):
    """POV's value of an application id: the user's own, else the default POV declares."""
    try:
        value = (services.read_values(services.POV) or {}).get(key, '')
    except Exception:
        value = ''
    if value:
        return value
    if not _POV_DEFAULTS:
        import os
        import xml.etree.ElementTree as ET
        from resources.libs.host_repairs import addon_presence
        try:
            path = os.path.join(addon_presence.addon_dir(services.POV), 'resources', 'settings.xml')
            _POV_DEFAULTS.update((n.get('id'), n.get('default') or n.findtext('default') or '')
                                 for n in ET.parse(path).getroot().iter('setting') if n.get('id') in services.POV_APP_IDS)
        except (OSError, ET.ParseError):
            pass
    if not _POV_DEFAULTS.get(key):
        raise AuthError('internal')
    return _POV_DEFAULTS[key]


def _home():
    import xbmcgui
    return xbmcgui.Window(10000)


def write_settings(addon_id, pairs):
    """Write settings of POV / Umbrella and check that they stuck: AuthError('save_failed') when they did not."""
    from resources.libs.host_repairs import addon_settings_safe
    guard = services.UMBRELLA_GUARD_PROPERTY if addon_id == services.UMBRELLA else None
    with _SAVE_LOCK:
        _changed, _restored, failed = addon_settings_safe.apply(addon_id, tuple(pairs), guard_property=guard)
        if addon_id == services.POV:
            try:
                _home().clearProperty('pov_settings')       # POV's own cache of its settings; it rebuilds it on the next read
            except Exception:
                pass
    if failed:
        raise AuthError('save_failed')


def _sync_ratings():
    """FENtastic's ratings follow POV's MDBList login. It needs no Umbrella, never raises and logs its own outcome."""
    from resources.libs.accounts_auth import fentastic_ratings
    fentastic_ratings.sync()


def _mirror(service_id, connected=False):
    """Carry the change to Umbrella now (the keeper would, within a minute). `connected`: a person has just authorised it."""
    if service_id == 'mdblist':
        _sync_ratings()
    try:
        if not services.installed(services.UMBRELLA):
            return
        if service_id in services.STATIC_IDS:
            from resources.libs.accounts_auth import static_mirror
            static_mirror.sync((service_id,))
        elif service_id == 'mdblist':
            from resources.libs.host_repairs import mdblist_umbrella_mirror
            mdblist_umbrella_mirror.mirror(reclaim=connected)
        elif service_id == 'trakt':
            from resources.libs.host_repairs import trakt_umbrella_mirror
            trakt_umbrella_mirror.mirror()
    except Exception as exc:
        _log('%s: Umbrella not updated (%s)' % (service_id, type(exc).__name__), 'WARNING')


# ---------------------------------------------------------------- the flows
class Flow:
    """One service's login. begin() -> what to show; poll() -> True once approved; finish() -> (pairs to save, account name)."""

    addon = services.POV
    interval = 5
    expires_in = 600

    def __init__(self, service_id):
        self.service_id = service_id
        self.url = self.url_complete = self.code = ''

    def _show(self, url, code, url_complete='', expires_in=None, interval=None):
        self.url, self.code, self.url_complete = _web_address(url), str(code), _web_address(url_complete or url)
        self.expires_in = min(MAX_WAIT, max(30, _number(expires_in, self.expires_in)))
        self.interval = min(60, max(1, _number(interval, self.interval)))

    def begin(self):
        raise NotImplementedError

    def poll(self):
        raise NotImplementedError

    def finish(self):
        raise NotImplementedError

    def _judge(self, status, body):
        """What a refusal of an OAuth token request means. Returns False (= ask again) or raises."""
        error = str(body.get('error') or '')
        if error == 'slow_down' or status == 429:
            self.interval = min(60, self.interval + 5)
        elif error == 'expired_token':
            raise AuthError('expired', EXPIRED)
        elif error == 'access_denied':
            raise AuthError('denied', DENIED)
        return False


def _web_address(value):
    """A link the phone page may open: http(s) only. A service may name its page without the scheme."""
    value = str(value or '')
    if '://' not in value:
        value = 'https://' + value
    if not value.lower().startswith(('https://', 'http://')):
        raise AuthError('refused')
    return value


def _number(value, default):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


class TorBox(Flow):
    base = 'https://api.torbox.app/v1/api/user/'

    def begin(self):
        data = _ok(http('GET', self.base + 'auth/device/start?' + urlencode({'app': _user_agent()})))['data']
        self._device = data['device_code']
        self._show(data.get('friendly_verification_url') or data['verification_url'], data['code'], data['verification_url'],
                   data.get('expires_in'), data.get('interval'))

    def poll(self):
        status, body = http('POST', self.base + 'auth/device/token', json_body={'device_code': self._device})
        data = body.get('data')
        if status < 400 and isinstance(data, dict) and data.get('access_token'):
            self._token = str(data['access_token'])
            return True
        error = str(body.get('error') or '').upper()        # DEVICE_CODE_NOT_USED = not approved yet
        if 'EXPIRED' in error:
            raise AuthError('expired', EXPIRED)
        if 'DENIED' in error:
            raise AuthError('denied', DENIED)
        return self._judge(status, {}) if status == 429 else False

    def finish(self):
        account = str(_ok(http('GET', self.base + 'me', _bearer(self._token)))['data']['customer'])
        return (('tb.account_id', account), ('tb.token', self._token)), account


class AllDebrid(Flow):
    base = 'https://api.alldebrid.com/v4/'

    def begin(self):
        data = _ok(http('GET', self.base + 'pin/get'))['data']
        self._check = str(data['check_url'])
        if not self._check.startswith('https://'):
            raise AuthError('refused')
        self._show(data['base_url'], data['pin'], data.get('user_url'), data.get('expires_in'))

    def poll(self):
        status, body = http('GET', self._check)
        data = body.get('data')
        if status < 400 and isinstance(data, dict) and data.get('apikey'):
            self._token = str(data['apikey'])
            return True
        error = body.get('error')
        if isinstance(error, dict) and str(error.get('code')) in ('PIN_EXPIRED', 'PIN_INVALID'):
            raise AuthError('expired', EXPIRED)
        return False

    def finish(self):
        account = str(_ok(http('GET', self.base + 'user', _bearer(self._token)))['data']['user']['username'])
        return (('ad.account_id', account), ('ad.token', self._token)), account


class Premiumize(Flow):
    base = 'https://www.premiumize.me/'

    def begin(self):
        data = _ok(http('POST', self.base + 'token', json_body={'client_id': PREMIUMIZE_CLIENT_ID, 'response_type': 'device_code'}))
        self._device = data['device_code']
        self._show(data['verification_uri'], data['user_code'], '', data.get('expires_in'), data.get('interval'))

    def poll(self):
        status, body = http('POST', self.base + 'token', json_body={
            'client_id': PREMIUMIZE_CLIENT_ID, 'code': self._device, 'grant_type': 'device_code'})
        if status < 400 and body.get('access_token'):
            self._token = str(body['access_token'])
            return True
        return self._judge(status, body)

    def finish(self):
        account = str(_ok(http('GET', self.base + 'api/account/info', _bearer(self._token)))['customer_id'])
        return (('pm.account_id', account), ('pm.token', self._token)), account


class Offcloud(Flow):
    base = 'https://offcloud.com/'

    def begin(self):
        data = _ok(http('POST', self.base + 'oauth/device/code'))
        self._device = data['device_code']
        self._show(data['verification_uri'], data['user_code'], data.get('verification_uri_complete'), data.get('expires_in'),
                   data.get('interval'))

    def poll(self):
        status, body = http('POST', self.base + 'oauth/token', json_body={'device_code': self._device, 'grant_type': DEVICE_GRANT})
        if status < 400 and body.get('access_token'):
            self._token = str(body['access_token'])
            return True
        return self._judge(status, body)

    def finish(self):
        account = str(_ok(http('GET', self.base + 'api/account/info?' + urlencode({'key': self._token})))['user_id'])
        return (('oc.account_id', account), ('oc.token', self._token)), account


class RealDebrid(Flow):
    """Two steps: the approval gives this device a client id and secret of its own, and those are exchanged for the tokens."""
    host = 'https://app.real-debrid.com'
    ids = ('rd.account_id', 'rd.client_id', 'rd.secret', 'rd.refresh', 'rd.token')

    def begin(self):
        data = _ok(http('GET', self.host + '/oauth/v2/device/code?' + urlencode(
            {'client_id': REAL_DEBRID_CLIENT_ID, 'new_credentials': 'yes'})))
        self._device = data['device_code']
        self._show(data['verification_url'], data['user_code'], data.get('direct_verification_url'), data.get('expires_in'),
                   data.get('interval'))

    def poll(self):
        status, body = http('GET', self.host + '/oauth/v2/device/credentials?' + urlencode(
            {'client_id': REAL_DEBRID_CLIENT_ID, 'code': self._device}))
        if status < 400 and body.get('client_secret'):
            self._client, self._secret = str(body['client_id']), str(body['client_secret'])
            return True
        return self._judge(status, {}) if status == 429 else False

    def finish(self):
        if not getattr(self, '_token', ''):         # the device code can be exchanged only once; finish() may run again
            data = _ok(http('POST', self.host + '/oauth/v2/token', form={
                'client_id': self._client, 'client_secret': self._secret, 'code': self._device, 'grant_type': REAL_DEBRID_GRANT}))
            self._refresh, self._token = str(data['refresh_token']), str(data['access_token'])
        account = str(_ok(http('GET', self.host + '/rest/1.0/user', _bearer(self._token)))['username'])
        return tuple(zip(self.ids, (account, self._client, self._secret, self._refresh, self._token))), account


class RealDebridUmbrella(RealDebrid):
    addon = services.UMBRELLA
    host = 'https://api.real-debrid.com'
    ids = ('realdebridusername', 'realdebrid.clientid', 'realdebridsecret', 'realdebridrefresh', 'realdebridtoken')


class Trakt(Flow):
    auth, api = 'https://auth.trakt.tv', 'https://api.trakt.tv'

    def begin(self):
        self._app = {'client_id': _pov_setting('trakt.client_id'), 'client_secret': _pov_setting('trakt.client_secret')}
        data = _ok(http('POST', self.auth + '/oauth/device/code', json_body=self._app))
        self._device = data['device_code']
        self._show(data['verification_url'], data['user_code'], '%s/%s' % (data['verification_url'], data['user_code']),
                   data.get('expires_in'), data.get('interval'))

    def poll(self):
        status, body = http('POST', self.auth + '/oauth/device/token', json_body=dict(self._app, code=self._device))
        if status < 400 and body.get('access_token'):
            self._data = body
            return True
        if status in (404, 409, 410):               # unknown, already used, expired (400 = not approved yet)
            raise AuthError('expired', EXPIRED)
        if status == 418:
            raise AuthError('denied', DENIED)
        return self._judge(status, {}) if status == 429 else False

    def finish(self):
        data = self._data
        token = str(data['access_token'])
        account = str(_ok(http('GET', self.api + '/users/me', _bearer(token, **{
            'Content-Type': 'application/json', 'trakt-api-key': self._app['client_id'], 'trakt-api-version': '2'})))['username'])
        expires = _number(data.get('created_at'), int(time.time())) + int(data['expires_in'])
        # The token last: the mirrors read a token without its refresh token as a broken login
        return (('trakt_user', account), ('trakt.expires', str(expires)), ('trakt.refresh', str(data['refresh_token'])),
                ('trakt.token', token)), account


class MDBList(Flow):
    base = 'https://api.mdblist.com'

    def begin(self):
        self._client = _pov_setting('mdblist.client_id')
        data = _ok(http('POST', self.base + '/oauth/device-authorization/', form={'client_id': self._client, 'scope': 'write'}))
        self._device = data['device_code']
        self._show(data['verification_uri'], data['user_code'], data.get('verification_uri_complete'), data.get('expires_in'),
                   data.get('interval'))

    def poll(self):
        status, body = http('POST', self.base + '/oauth/token/', form={
            'device_code': self._device, 'client_id': self._client, 'grant_type': DEVICE_GRANT})
        if status < 400 and body.get('access_token'):
            self._data, self._at = body, int(time.time())
            return True
        return self._judge(status, body)

    def finish(self):
        token = str(self._data['access_token'])
        account = str(_ok(http('GET', self.base + '/user', _bearer(token)))['username'])
        return (('mdblist_user', account), ('mdblist.expires', str(self._at + int(self._data['expires_in']))),
                ('mdblist.refresh', str(self._data['refresh_token'])), ('mdblist.token', token)), account


class TMDb(Flow):
    """v4 approval in the browser (there is no code to type), then a v3 session for the account's lists."""
    base = 'https://api.themoviedb.org'

    def begin(self):
        self._head = _bearer(_pov_setting('tmdb_read_token'))
        data = _ok(http('POST', self.base + '/4/auth/request_token', self._head))
        if not data.get('success'):
            raise AuthError('refused')
        self._request = str(data['request_token'])
        self._show('https://www.themoviedb.org/auth/access?' + urlencode({'request_token': self._request}), '', '', 600, 5)

    def poll(self):
        status, body = http('POST', self.base + '/4/auth/access_token', self._head, json_body={'request_token': self._request})
        if status < 400 and body.get('access_token'):
            self._token, self._account = str(body['access_token']), str(body['account_id'])
            return True
        return self._judge(status, {}) if status == 429 else False

    def finish(self):
        data = _ok(http('POST', self.base + '/3/authentication/session/convert/4', self._head,
                        json_body={'access_token': self._token}))
        if not data.get('success'):
            raise AuthError('refused')
        session = str(data['session_id'])
        user = _ok(http('GET', self.base + '/3/account?' + urlencode({'session_id': session}), self._head))
        name = str(user['username'])
        return (('tmdb.account_id', self._account), ('tmdb.username', name), ('tmdb.session_id', session),
                ('tmdb.session_account_id', str(user['id'])), ('tmdb.token', self._token)), name


FLOWS = {'torbox': TorBox, 'alldebrid': AllDebrid, 'premiumize': Premiumize, 'offcloud': Offcloud, 'realdebrid': RealDebrid,
         'realdebrid_umbrella': RealDebridUmbrella, 'trakt': Trakt, 'mdblist': MDBList, 'tmdb': TMDb}


# ---------------------------------------------------------------- sessions
class Session:
    def __init__(self, service_id):
        self.id = uuid.uuid4().hex
        self.service_id = service_id
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self._deadline = 0.0
        self._view = {'state': STARTING, 'verification_url': '', 'verification_url_complete': '', 'user_code': '',
                      'error': '', 'error_text': '', 'account': '', 'needs_watched_choice': False}

    def update(self, **values):
        with self._lock:
            if self._view['state'] not in FINAL:
                self._view.update(values)

    def show(self, flow):
        self._deadline = time.monotonic() + flow.expires_in
        self.update(state=WAITING, verification_url=flow.url, verification_url_complete=flow.url_complete, user_code=flow.code)

    @property
    def finished(self):
        return self.public()['state'] in FINAL

    def public(self):
        """The dict for a screen or a web page. Every key is listed here on purpose: nothing else can slip out."""
        with self._lock:
            view = dict(self._view)
        waiting = view['state'] == WAITING
        view.update(session=self.id, service=self.service_id, name=services.BY_ID[self.service_id]['name'],
                    expires_in=max(0, int(self._deadline - time.monotonic())) if waiting else 0)
        if view['state'] in FINAL:      # a used approval link is of no more use to anyone
            view.update(verification_url='', verification_url_complete='', user_code='')
        return view


class Engine:
    """Runs the logins, one thread each; at most one per service. Every method may be called from any thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}

    def start(self, service_id):
        """Start (or restart) a login. Returns the session dict at once."""
        if service_id not in services.BY_ID:
            raise KeyError(service_id)
        session = Session(service_id)
        with self._lock:
            for old in self._sessions.values():
                if old.service_id == service_id:
                    old.stop.set()
            finished = [i for i, s in self._sessions.items() if s.finished]
            for ident in finished[:max(0, len(finished) - KEEP_FINISHED)]:
                del self._sessions[ident]
            self._sessions[session.id] = session
        flow = FLOWS.get(service_id)
        host = flow.addon if flow else ''
        if flow is None:
            session.update(state=FAILED, error='unsupported', error_text=ERRORS['unsupported'])
        elif not services.installed(host):
            code = 'pov_missing' if host == services.POV else 'umbrella_missing'
            session.update(state=FAILED, error=code, error_text=ERRORS[code])
        else:
            threading.Thread(target=self._run, args=(session, flow(service_id)), name='povil-auth-' + service_id, daemon=True).start()
        return session.public()

    def status(self, session_id):
        """The session dict, or None for an unknown id."""
        with self._lock:
            session = self._sessions.get(session_id)
        return session.public() if session else None

    def sessions(self):
        """Every session it still remembers, the oldest first (session dicts, as in status())."""
        with self._lock:
            sessions = list(self._sessions.values())
        return [session.public() for session in sessions]

    def cancel(self, session_id):
        with self._lock:
            session = self._sessions.get(session_id)
        if session:
            session.stop.set()
        return bool(session)

    def cancel_all(self):
        """Stop every login: call it when the Hub closes (Kodi waits for the threads of a script that ends)."""
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            session.stop.set()

    def _run(self, session, flow):
        try:
            self._drive(session, flow)
        except Cancelled:
            session.update(state=CANCELLED)
        except AuthError as exc:
            session.update(state=exc.state, error=exc.code, error_text=ERRORS[exc.code])
        except Exception as exc:        # an answer without a field we need, a bug: the name of the error is all we may say
            _log('%s: %s' % (session.service_id, type(exc).__name__), 'WARNING')
            session.update(state=FAILED, error='internal', error_text=ERRORS['internal'])
        view = session.public()
        _log('%s: %s%s' % (session.service_id, view['state'], ' (%s)' % view['error'] if view['error'] else ''))

    def _drive(self, session, flow):
        flow.begin()
        session.show(flow)
        deadline = time.monotonic() + flow.expires_in
        while True:
            _wait(session.stop, flow.interval)
            if time.monotonic() >= deadline:
                raise AuthError('expired', EXPIRED)
            try:
                if flow.poll():
                    break
            except AuthError as exc:
                if exc.code != 'network':       # a dropped connection while the user types the code is not the end of it
                    raise
        session.update(state=SAVING)
        for attempt in range(ACCOUNT_TRIES):
            _wait(session.stop, 0.5 + attempt)
            try:
                pairs, account = flow.finish()
                break
            except AuthError:
                if attempt == ACCOUNT_TRIES - 1:
                    raise
        _wait(session.stop, 0)          # cancelled meanwhile: save nothing
        choice = _save_login(session.service_id, flow.addon, pairs)
        session.update(state=CONNECTED, account=account, needs_watched_choice=choice)


def _wait(stop, seconds):
    """Sleep, but leave within half a second of a cancel or of Kodi's shutdown."""
    end = time.monotonic() + seconds
    while True:
        if stop.is_set() or _aborting():
            raise Cancelled
        left = end - time.monotonic()
        if left <= 0:
            return
        stop.wait(min(0.5, left))


_MONITOR = []


def _aborting():
    try:
        import xbmc
    except ImportError:
        return False
    if not _MONITOR:
        _MONITOR.append(xbmc.Monitor())
    return bool(_MONITOR[0].abortRequested())


ENGINE = Engine()


def _save_login(service_id, addon_id, pairs):
    """Store a finished login and carry it to Umbrella. Returns needs_watched_choice."""
    pairs, choice = list(pairs), False
    if service_id in ('trakt', 'mdblist'):
        choice = needs_watched_source_choice(service_id)
        pairs.append((services.POV_WATCHED[service_id + '_active'], 'true'))
        if not choice:          # the only tracking service: POV's own login does the same
            pairs.append((services.POV_WATCHED['provider'], services.WATCHED_VALUES[service_id][0]))
    write_settings(addon_id, pairs)
    _mirror(service_id, connected=True)
    if addon_id == services.POV:
        clear_pov_cache(service_id)
    return choice


def save_easynews(username, password):
    """Store an Easynews login. Easynews has no check POV or we could rely on, so a typo shows up as "no results"."""
    username, password = (username or '').strip(), (password or '').strip()
    result = {'service': 'easynews', 'state': FAILED, 'error': '', 'error_text': '', 'account': ''}
    try:
        if not username or not password:
            raise AuthError('missing_fields')
        if not services.installed(services.POV):
            raise AuthError('pov_missing')
        _save_login('easynews', services.POV, (('easynews_user', username), ('easynews_password', password),
                                               ('provider.easynews', 'true')))
        result.update(state=CONNECTED, account=username)
    except AuthError as exc:
        result.update(error=exc.code, error_text=ERRORS[exc.code])
    _log('easynews: %s%s' % (result['state'], ' (%s)' % result['error'] if result['error'] else ''))
    return result


# ---------------------------------------------------------------- watched ticks: Trakt or MDBList
def needs_watched_source_choice(just_connected):
    """True when the other tracking service is connected too, so the user has to say which one keeps the watched ticks."""
    other = {'trakt': 'mdblist', 'mdblist': 'trakt'}.get(just_connected)
    if not other:
        return False
    return services.is_connected(services.BY_ID[other], services.POV, services.read_values(services.POV) or {})


def set_watched_source(source):
    """The user's choice, 'trakt' or 'mdblist', in POV and (when it holds that login) in Umbrella. {'pov': bool, 'umbrella': bool}."""
    if source not in ('trakt', 'mdblist'):
        raise ValueError(source)
    pov_value, number, label = services.WATCHED_VALUES[source]
    pov = services.read_values(services.POV) or {}
    out = {'pov': False, 'umbrella': False}
    if not services.is_connected(services.BY_ID[source], services.POV, pov):
        return out
    active = [(services.POV_WATCHED[i + '_active'],
               'true' if services.is_connected(services.BY_ID[i], services.POV, pov) else 'false') for i in ('trakt', 'mdblist')]
    try:
        write_settings(services.POV, active + [(services.POV_WATCHED['provider'], pov_value)])
        out['pov'] = True
        if services.installed(services.UMBRELLA) and services.is_connected(
                services.BY_ID[source], services.UMBRELLA, services.read_values(services.UMBRELLA) or {}):
            ids = services.UMBRELLA_WATCHED
            write_settings(services.UMBRELLA, ((ids['indicators_label'], label), (ids['scrobble_label'], label),
                                       (ids['scrobble'], number), (ids['indicators'], number)))
            from resources.libs.host_repairs import umbrella_watch_source
            umbrella_watch_source.record_user_choice()
            out['umbrella'] = True
    except AuthError:
        pass
    _log('watched source %s: %s' % (source, out))
    return out


# ---------------------------------------------------------------- disconnect
def disconnect_service(service_id):
    """Log out: revoke at the service where POV does (Trakt, TMDb), empty the settings, carry it to Umbrella.

    An unreachable service never blocks the local part. {'service', 'state', 'revoked' (None = nothing to revoke), 'error', 'error_text'}."""
    service = services.BY_ID[service_id]
    result = {'service': service_id, 'state': FAILED, 'revoked': None, 'error': '', 'error_text': ''}
    addon_id = services.POV if services.POV in service else services.UMBRELLA
    try:
        if addon_id not in service:
            raise AuthError('unsupported')
        if not services.installed(addon_id):
            raise AuthError('pov_missing' if addon_id == services.POV else 'umbrella_missing')
        values = services.read_values(addon_id) or {}
        revoke = {'trakt': _revoke_trakt, 'tmdb': _revoke_tmdb}.get(service_id)
        if revoke and values.get(service[addon_id]['token']):
            try:
                result['revoked'] = bool(revoke(values))
            except Exception as exc:
                result['revoked'] = False
                _log('%s: not revoked at the service (%s)' % (service_id, type(exc).__name__), 'WARNING')
        pairs = [(key, '') for key in service[addon_id]['credentials']]
        if service_id == 'easynews':
            pairs.append((service[addon_id]['enable'], 'false'))
        if service_id in ('trakt', 'mdblist'):
            pairs.append((services.POV_WATCHED[service_id + '_active'], 'false'))
            if values.get(services.POV_WATCHED['provider']) == services.WATCHED_VALUES[service_id][0]:
                pairs.append((services.POV_WATCHED['provider'], services.WATCHED_VALUES['local'][0]))
        write_settings(addon_id, pairs)
        if service_id == 'mdblist':
            _sync_ratings()
            _clear_umbrella_mdblist(values)
        elif service_id != 'realdebrid_umbrella':
            _mirror(service_id)
        if addon_id == services.POV:
            clear_pov_cache(service_id)
        result['state'] = services.DISCONNECTED
    except AuthError as exc:
        result.update(error=exc.code, error_text=ERRORS[exc.code])
    _log('%s: %s, revoked: %s' % (service_id, result['state'], result['revoked']))
    return result


def _revoke_trakt(values):
    status, _body = http('POST', Trakt.auth + '/oauth/revoke', json_body={
        'token': values['trakt.token'], 'client_id': _pov_setting('trakt.client_id'),
        'client_secret': _pov_setting('trakt.client_secret')})
    return status < 400


def _revoke_tmdb(values):
    """Both halves, as POV does: the v3 session, then the v4 token. The second is tried even when the first fails."""
    head, done = _bearer(_pov_setting('tmdb_read_token')), []
    for path, key, field in (('/3/authentication/session', 'session_id', 'tmdb.session_id'),
                             ('/4/auth/access_token', 'access_token', 'tmdb.token')):
        if values.get(field):
            try:
                status, body = http('DELETE', TMDb.base + path, head, json_body={key: values[field]})
                done.append(status < 400 and bool(body.get('success')))
            except AuthError:
                done.append(False)
    return bool(done) and all(done)


def _clear_umbrella_mdblist(pov_before):
    """Empty Umbrella's MDBList token when it is the copy of the POV token that has just gone. The mirror hands Umbrella the access
    token without a refresh token, so a refresh token there means a login of Umbrella's own."""
    try:
        if not services.installed(services.UMBRELLA):
            return
        umbrella = services.read_values(services.UMBRELLA) or {}
        token = pov_before.get('mdblist.token')
        if not token or umbrella.get('mdblist.token') != token or umbrella.get('mdblist.refresh.token'):
            return
        from resources.libs.host_repairs import umbrella_watch_source
        write_settings(services.UMBRELLA, [('mdblist.token', '')] + umbrella_watch_source.back_to_local(
            umbrella.get, umbrella_watch_source.MDBLIST))
        umbrella_watch_source.forget()
    except Exception as exc:
        _log('mdblist: Umbrella not cleared (%s)' % type(exc).__name__, 'WARNING')


def clear_pov_cache(service_id):
    """Ask POV to drop its cached lists of one account, without its "are you sure" question.

    The route exists only through patches/pov_myservices. Without the patch the same address would open POV's own screen in the
    user's face, so the patched file is looked at first."""
    cache = services.BY_ID[service_id].get(services.POV, {}).get('cache')
    if not cache or not re.match(r'^[a-z_]+$', cache):
        return False
    try:
        import os
        import xbmc
        from resources.libs.host_repairs import addon_presence
        path = os.path.join(addon_presence.addon_dir(services.POV), 'resources', 'lib', 'modules', 'myservices.py')
        with open(path, encoding='utf-8', errors='replace') as handle:
            if 'pov_myservices.get_authorize_override' not in handle.read():
                return False
        xbmc.executebuiltin('RunPlugin(plugin://%s/?mode=myservices&clear_cache=%s&silent=1)' % (services.POV, cache))
        return True
    except Exception as exc:
        _log('%s: POV cache not cleared (%s)' % (service_id, type(exc).__name__), 'WARNING')
        return False
