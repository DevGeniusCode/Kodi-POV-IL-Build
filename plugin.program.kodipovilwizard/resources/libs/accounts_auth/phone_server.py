# -*- coding: utf-8 -*-
"""The phone half of the Account Hub: a small web server on the home network that serves phone_ui's page and its JSON calls.

It lives inside the TV window's script and drives the same hub_actions.Actions, so a login started on one screen shows on both.
PhoneServer(actions).start() -> True when it listens; .url is the address for the QR code, .others the other addresses of this device
that may work instead (same port and path); .stop() ends it.

Safety. The address holds a random 128-bit path segment, and every request without it gets a bare 404. No answer ever holds a token, a
password or a client secret: they are built from services.inspect() and the engine's session dicts, field by field. Bodies are
capped, connections are capped and time-limited, nothing about a request is logged. The server ends when the window closes, when
Kodi stops, or after IDLE_SECONDS without a call. The page travels over plain HTTP: phone_ui says so where a password is typed.

The page is static; everything variable arrives through /api/status. This module never touches a window.
"""
import array
import hmac
import http.server
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import struct
import sys
import threading
import time

from resources.libs.accounts_auth import auth_flows, gemini_bridge, hub_actions, phone_ui, services

PORTS = range(8775, 8796)
GEMINI_PORTS = range(8765, 8770)        # the subtitle add-on's own pairing page
IDLE_SECONDS = 15 * 60
MAX_BODY = 16 * 1024
MAX_CONNECTIONS = 16
SOCKET_TIMEOUT = 10
MAX_FIELD = 200                         # characters of a typed name or password

HEADERS = (('Cache-Control', 'no-store'), ('Referrer-Policy', 'no-referrer'), ('X-Content-Type-Options', 'nosniff'),
           ('X-Frame-Options', 'DENY'), ('Connection', 'close'))
GEMINI_FORM = {'status': 'use_form', 'message': 'מדביקים את מפתח Gemini בטופס שבכרטיס ולוחצים "שמור"'}

# Interfaces a phone on the home network cannot reach: loopback, VPN tunnels, containers
VIRTUAL_PREFIXES = ('lo', 'tun', 'tap', 'ppp', 'wg', 'ipsec', 'docker', 'veth', 'tailscale', 'utun', 'br-')
PHYSICAL_PREFIXES = ('eth', 'en', 'wlan', 'wl')     # wired and Wi-Fi, by Android's names and by desktop Linux's
WIRED_PREFIXES = ('eth', 'en')
PROBED_INTERFACES = ('eth0', 'eth1', 'wlan0', 'wlan1')
PROBE_TARGETS = ('8.8.8.8', '192.168.1.1', '10.0.0.1', '172.16.0.1')
SUBNETS = tuple(ipaddress.ip_network(n) for n in ('192.168.0.0/16', '10.0.0.0/8', '172.16.0.0/12', '100.64.0.0/10'))
SIOCGIFCONF, SIOCGIFADDR = 0x8912, 0x8915          # Linux / Android ioctl numbers


def _log(message, level='INFO'):
    try:
        from resources.libs.host_repairs import kodi_utils
        kodi_utils.log('phone_server: ' + message, level=level)
    except Exception:
        pass


# ---------------------------------------------------------------- the address
def is_lan_address(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return False
    return ip.is_private or ip in ipaddress.ip_network('100.64.0.0/10')


def _is_windows():
    return os.name == 'nt'


def _ifconf(fcntl, sock):
    """[(name, IPv4)] from SIOCGIFCONF: every interface that is up and has an address. [] when the system refuses."""
    size = 40 if struct.calcsize('P') == 8 else 32          # sizeof(struct ifreq)
    buffer = array.array('B', bytes(size * 64))
    try:
        answer = fcntl.ioctl(sock.fileno(), SIOCGIFCONF, struct.pack('iP', len(buffer), buffer.buffer_info()[0]))
    except (OSError, ValueError):
        return []
    data = buffer.tobytes()
    used = min(struct.unpack('iP', answer)[0], len(data))
    return [(data[at:at + 16].split(b'\0', 1)[0].decode('utf-8', 'replace'), socket.inet_ntoa(data[at + 20:at + 24]))
            for at in range(0, used - size + 1, size)]


def _ifaddr(fcntl, sock, name):
    """The IPv4 address of one interface (SIOCGIFADDR), or ''."""
    try:
        return socket.inet_ntoa(fcntl.ioctl(sock.fileno(), SIOCGIFADDR, struct.pack('256s', name.encode()))[20:24])
    except (OSError, ValueError):
        return ''


def _interfaces():
    """[(name, IPv4)] as Android and Linux list them; [] on other systems. No subprocess, no DNS. When the list holds nothing a phone
    could use, the usual names are asked one by one."""
    if not sys.platform.startswith(('linux', 'android')):
        return []
    try:
        import fcntl
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            found = _ifconf(fcntl, sock)
            if not rank_interfaces(found):
                found += [(name, ip) for name, ip in ((n, _ifaddr(fcntl, sock, n)) for n in PROBED_INTERFACES) if ip]
            return found
    except (ImportError, OSError):
        return []


def rank_interfaces(found):
    """The (name, IPv4) pairs a phone could reach, best first: no loopback, VPN or container interface; wired and Wi-Fi before any other
    name; then 192.168 > 10 > 172.16-31 > 100.64; then wired before Wi-Fi. One entry per address."""
    def order(item):
        name, ip = item
        address = ipaddress.IPv4Address(ip)
        subnet = next((rank for rank, net in enumerate(SUBNETS) if address in net), len(SUBNETS))
        return not name.startswith(PHYSICAL_PREFIXES), subnet, not name.startswith(WIRED_PREFIXES)

    best = {}
    for name, ip in sorted((i for i in found if not i[0].startswith(VIRTUAL_PREFIXES) and is_lan_address(i[1])), key=order):
        best.setdefault(ip, name)
    return [(name, ip) for ip, name in best.items()]


def _kodi_ip():
    try:
        import xbmc
        return (xbmc.getIPAddress() or '').strip()
    except Exception:
        return ''


def _probe_ip(target):
    """The address the system would send from to `target` (a UDP socket is only "connected": no packet leaves), or ''."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.settimeout(0.5)
        probe.connect((target, 1))
        return probe.getsockname()[0]
    except OSError:
        return ''
    finally:
        probe.close()


def lan_addresses():
    """This device's addresses on the home network as (source, IPv4) pairs, best first; [] when there is none.

    Android / Linux: the ranked interfaces, because Kodi may report a VPN tunnel's address there. Windows, and when the interfaces
    cannot be listed: Kodi's own answer first (on Windows it is not fooled by the WSL and virtual-machine adapters), then the
    addresses the system would send from."""
    virtual = set()
    if not _is_windows():
        found = _interfaces()
        ranked = rank_interfaces(found)
        if ranked:
            return ranked
        virtual = {ip for name, ip in found if name.startswith(VIRTUAL_PREFIXES)}
    best = {}
    for source, ip in [('kodi', _kodi_ip())] + [('route', _probe_ip(target)) for target in PROBE_TARGETS]:
        if ip not in virtual and is_lan_address(ip):
            best.setdefault(ip, source)
    return [(source, ip) for ip, source in best.items()]


# ---------------------------------------------------------------- the answers
SESSION_FIELDS = (('session', 'session'), ('service_id', 'service'), ('name', 'name'), ('state', 'state'), ('code', 'user_code'),
                  ('verification_url', 'verification_url'), ('verification_url_complete', 'verification_url_complete'),
                  ('expires_in', 'expires_in'), ('error_text', 'error_text'), ('account', 'account'),
                  ('needs_watched_choice', 'needs_watched_choice'))
SERVICE_FIELDS = ('id', 'name', 'group', 'kind', 'auth', 'description', 'state', 'state_label', 'account', 'torrents_enabled', 'umbrella',
                  'umbrella_label', 'fentastic', 'fentastic_label')
JOB_FIELDS = ('job', 'action', 'service_id', 'state', 'message')


def public_session(view):
    return {name: view[key] for name, key in SESSION_FIELDS}


def status_payload(actions):
    """Everything the page shows. Every field is listed above on purpose: nothing else can slip out."""
    snapshot = actions.snapshot()
    latest = {view['service']: view for view in actions.sessions()}     # the last login of each service
    pending = actions.watched_pending()
    return {
        'services': [{key: row[key] for key in SERVICE_FIELDS} for row in snapshot['services']],
        'active_sessions': [public_session(view) for view in latest.values()],
        'umbrella_installed': snapshot['umbrella_installed'],
        'secondary_profile': dict(snapshot['secondary_profile'], rd_missing=hub_actions.real_debrid_missing(snapshot)),
        'watched_choice_pending': pending is not None,
        'watched_source': snapshot['watched_source'],
        'jobs': [{key: job[key] for key in JOB_FIELDS} for job in actions.jobs()],
    }


_PASTE_FIXES = dict.fromkeys(map(ord, '\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff'))
_PASTE_FIXES.update({ord('\u2018'): "'", ord('\u2019'): "'", ord('\u201a'): "'", ord('\u201c'): '"', ord('\u201d'): '"', ord('\u201e'): '"',
                     ord('\u00a0'): ' '})


def clean_credential(value):
    """Undo what a phone's keyboard and clipboard do to a name or a password: curly quotes, invisible marks, spaces around it.
    phone_ui's clean() does the same in the page."""
    if not isinstance(value, str):
        return ''
    value = value.translate(_PASTE_FIXES).strip()
    return value if len(value) <= MAX_FIELD and value.isprintable() else ''


class BadRequest(Exception):
    """The call makes no sense; the text is shown on the phone."""


def _known(service_id):
    if not isinstance(service_id, str) or service_id not in services.visible_ids():
        raise BadRequest('שירות לא מוכר')
    return service_id


def _job(job):
    return {'status': 'accepted', 'job': job['job']}


def api_start(actions, data):
    service_id = _known(data.get('service_id'))
    if service_id == 'gemini':
        return dict(GEMINI_FORM)
    if service_id not in auth_flows.FLOWS:
        raise BadRequest(auth_flows.ERRORS['unsupported'])
    return {'status': 'ok', 'session': public_session(actions.start(service_id, phone=True))}


def api_cancel(actions, data):
    session = data.get('session') or ''
    if not isinstance(session, str) or not actions.cancel(session):
        raise BadRequest('החיבור הזה כבר לא פעיל')
    return {'status': 'ok'}


def api_easynews(actions, data):
    username, password = clean_credential(data.get('username')), clean_credential(data.get('password'))
    if not username or not password:
        raise BadRequest(auth_flows.ERRORS['missing_fields'])
    return _job(actions.save_easynews(username, password))


def api_disconnect(actions, data):
    service_id = _known(data.get('service_id'))
    if service_id == 'gemini':
        return dict(GEMINI_FORM)
    return _job(actions.disconnect(service_id))


def api_gemini(actions, data):
    if data.get('action') == 'clear':
        return _job(actions.clear_gemini())
    if data.get('action') != 'save':
        raise BadRequest('בקשה לא תקינה')
    key = gemini_bridge.clean_key(data.get('api_key'))
    if not key:
        raise BadRequest(gemini_bridge.ERRORS['empty'])
    return _job(actions.save_gemini(key))


def api_watched_source(actions, data):
    if data.get('source') not in ('trakt', 'mdblist'):
        raise BadRequest('צריך לבחור Trakt או MDBList')
    return _job(actions.watched_source(data['source']))


def api_sync_master(actions, data):
    return _job(actions.sync_master(include_rd=data.get('include_rd') is True))


POST_ROUTES = {
    'api/start': api_start, 'api/cancel': api_cancel, 'api/easynews': api_easynews, 'api/gemini': api_gemini,
    'api/disconnect': api_disconnect,
    'api/watched_source': api_watched_source, 'api/sync_umbrella': lambda actions, data: _job(actions.sync_umbrella()),
    'api/sync_master': api_sync_master,
}


# ---------------------------------------------------------------- HTTP
class _Handler(http.server.BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT        # a stalled phone does not keep a thread
    server_version, sys_version = 'KodiPOVIL', ''

    def _route(self):
        """The path after the secret segment ('' = the page), or None when the secret is not there."""
        parts = (getattr(self, 'path', '') or '').split('?', 1)[0].split('/')
        if len(parts) < 2 or parts[0] or not hmac.compare_digest(parts[1].encode('utf-8', 'replace'), self.server.owner.token.encode()):
            return None
        return '/'.join(parts[2:])

    def _reply(self, code, body=b'', content_type='text/plain; charset=utf-8', extra=()):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for name, value in HEADERS + tuple(extra):
            self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, code, data):
        self._reply(code, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def _refuse(self, code, message):
        self._json(code, {'status': 'error', 'message': message})
        self._drain()

    def _drain(self):
        """Read a little of a refused body: closing a socket with unread data can reset it before the answer arrives."""
        try:
            left = min(int(self.headers.get('Content-Length') or 0), 4 * MAX_BODY)
            self.connection.settimeout(1)
            while left > 0:
                data = self.rfile.read(min(left, 4096))
                if not data:
                    break
                left -= len(data)
        except (OSError, ValueError):
            pass

    def do_GET(self):
        route = self._route()
        if route is None:
            self._reply(404)
        elif route == '':
            nonce = secrets.token_urlsafe(12)
            self._reply(200, phone_ui.page(nonce).encode('utf-8'), 'text/html; charset=utf-8',
                        (('Content-Security-Policy', phone_ui.policy(nonce)),))
        elif route == 'api/status':
            self._answer(lambda: status_payload(self.server.owner.actions))
        else:
            self._reply(404)

    def do_POST(self):
        handler = POST_ROUTES.get(self._route())
        if handler is None:
            self._reply(404)
            self._drain()
            return
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = -1
        if length > MAX_BODY:
            self._refuse(413, 'הבקשה גדולה מדי')
            return
        try:
            data = json.loads(self.rfile.read(length).decode('utf-8')) if length > 0 else {}
        except (OSError, ValueError):
            data = None
        if length < 0 or not isinstance(data, dict):
            self._refuse(400, 'בקשה לא תקינה')
            return
        self._answer(lambda: handler(self.server.owner.actions, data))

    def _answer(self, work):
        self.server.owner.touch()
        try:
            code, data = 200, work()
        except BadRequest as exc:
            code, data = 400, {'status': 'error', 'message': str(exc)}
        except hub_actions.Closed:
            code, data = 503, {'status': 'error', 'message': 'המסך בטלוויזיה נסגר'}
        except Exception as exc:
            _log('a call failed (%s)' % type(exc).__name__, 'WARNING')
            code, data = 500, {'status': 'error', 'message': auth_flows.ERRORS['internal']}
        self._json(code, data)

    def send_error(self, code, message=None, explain=None):
        """http.server's own refusals (a broken request line, an unknown method): no page, no echo of the request."""
        self.command = getattr(self, 'command', None)
        self._reply(404 if self._route() is None else code)

    def address_string(self):
        return self.client_address[0]       # never a reverse DNS lookup

    def log_message(self, *args):
        pass


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    # On Windows this option means "share the port with whoever already has it", so it stays off there
    allow_reuse_address = os.name != 'nt'
    timeout = 0.5                           # handle_request() returns at least this often

    def __init__(self, port, owner):
        self.owner = owner
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(('', port), _Handler)

    def server_bind(self):
        """HTTPServer's own version ends with a reverse DNS lookup of the host name, which can take ten seconds."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        pass                                # a phone that went away; the default prints a traceback to Kodi's log


class PhoneServer:
    def __init__(self, actions, ports=PORTS, idle_seconds=IDLE_SECONDS):
        self.actions = actions
        self.token = secrets.token_urlsafe(16)
        self.url, self.port, self.others = '', 0, []
        self._ports, self._idle = ports, idle_seconds
        self._stop = threading.Event()
        self._thread = self._server = None
        self.touch()

    def touch(self):
        self._deadline = time.monotonic() + self._idle

    def start(self):
        """Listen. False when there is no home network or no free port (the TV window works without the phone)."""
        addresses = lan_addresses()
        self._server = self._bind() if addresses else None
        if self._server is None:
            _log('not started (%s)' % ('no free port' if addresses else 'no local network address'), 'WARNING')
            return False
        source, ip = addresses[0]
        self.port = self._server.server_port
        self.url = 'http://%s:%d/%s/' % (ip, self.port, self.token)
        self.others = [other for _source, other in addresses[1:]]
        self.touch()
        self._thread = threading.Thread(target=self._serve, name='povil-hub-phone', daemon=True)
        self._thread.start()
        _log('listening on port %d, address %s (%s), %d other(s)' % (self.port, ip, source, len(self.others)))
        return True

    def _bind(self):
        for port in list(self._ports) + [0] * 5:        # 0 = any free port
            try:
                server = _Server(port, self)
            except OSError:
                continue
            if server.server_port not in GEMINI_PORTS:
                return server
            server.server_close()
        return None

    @property
    def alive(self):
        return bool(self._thread) and self._thread.is_alive() and not self._stop.is_set()

    def _serve(self):
        try:
            import xbmc
            aborting = xbmc.Monitor().abortRequested
        except Exception:
            def aborting():
                return False
        try:
            while not self._stop.is_set() and not aborting() and time.monotonic() < self._deadline:
                self._server.handle_request()
        except Exception as exc:
            _log('stopped by %s' % type(exc).__name__, 'WARNING')
        finally:
            self._stop.set()
            self._server.server_close()
            _log('closed')

    def stop(self):
        """End the server (within about half a second) and free the port. May be called again."""
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)
