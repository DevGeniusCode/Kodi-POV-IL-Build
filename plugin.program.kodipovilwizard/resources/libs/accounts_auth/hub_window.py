# -*- coding: utf-8 -*-
"""The Account Hub on the TV: a full-screen WindowXMLDialog (resources/skins/Default/1080i/AccountHub.xml).

Right: the services and their state. Left: a QR code of the phone page (phone_server), or, while a login runs, the QR code, the
address and the code of that login. Everything can be done with the remote alone; the phone is a convenience.

ONE OWNER THREAD. The script's own thread shows the window and serves it (run(): show() + waitForAbort, the pattern of the subtitle
chooser, made after a Kodi 21.3 crash in makePendingCalls). Only that thread makes ListItems, touches controls and window properties and
opens dialogs. The HTTP threads, the login threads and the writes only change the state of hub_actions.Actions and set a flag;
pump() reads that state four times a second and redraws what changed. A click only queues a command for pump(), so no dialog is ever
opened from inside a window callback.

row_props() and panel_props() are plain functions from state to window properties.
"""
import collections
import threading
import time
from urllib.parse import urlsplit

import xbmc
import xbmcgui

from resources.libs.accounts_auth import auth_flows, hub_actions, phone_server, qr_helper, services
from resources.libs.common import logging
from resources.libs.common.config import CONFIG

XML_FILE = 'AccountHub.xml'
TITLE = 'מרכז החשבונות'
LIST, REFRESH, CLOSE, SYNC_UMBRELLA, SYNC_MASTER, PANEL_BUTTON = 100, 201, 202, 203, 204, 300
QR_IMAGES = (401, 402)      # the QR of the phone page and the QR of a login
BACK_ACTIONS = (9, 10, 92)
TICK = 0.25                 # seconds between two looks at the state
SHOW_RESULT = 4             # seconds "connected" stays in the panel
PHONE_ANSWER_TIME = 20      # seconds the phone that made a login has to answer "Trakt or MDBList?" before the TV asks
DRAIN_SECONDS = 15          # how long a closed window waits for a write that has already started
LOAD_SECONDS = 15           # Kodi reports a window file it cannot load in its log only: onInit then never comes
OPEN_PROPERTY = 'POVIL.AccountHubWindow'        # the window's id; 'opening:<time>' until it is on screen
ICONS = 'special://home/addons/%s/resources/skins/Default/media/' % services.POV

GREEN, AMBER, MUTED, RED = 'FF7BC98A', 'FFF0A848', 'FFA5B4C5', 'FFE88C8C'
STATE_COLOURS = {services.CONNECTED: GREEN, services.CONNECTED_DISABLED: AMBER}
CONNECTED_STATES = (services.CONNECTED, services.CONNECTED_DISABLED)


def _log(message, level=xbmc.LOGINFO):
    logging.log('[Account Hub] ' + message, level=level)


# ---------------------------------------------------------------- state -> what is on screen (no Kodi call)
def _colour(colour, text):
    return '[COLOR %s]%s[/COLOR]' % (colour, text) if text else ''


def row_props(row):
    """The ListItem properties of one service (a row of services.inspect_all)."""
    connected = row['state'] in CONNECTED_STATES
    state = row['state_label'] + (' ✓' if row['state'] == services.CONNECTED else '')
    detail = '' if connected else row['description']
    if row['id'] == 'gemini' and connected:
        detail = row['description']
    account, umbrella = row['account'], _colour(GREEN if row['umbrella'] == services.SYNCED else AMBER, row['umbrella_label'])
    if row['fentastic_label'] and connected:        # the free half of the second line: Umbrella's place, else after the account
        ratings = _colour(MUTED if row['fentastic'] == services.RATINGS_OFF else GREEN, row['fentastic_label'])
        if umbrella:
            account = '  |  '.join(filter(None, (account, ratings)))
        else:
            umbrella = ratings
    return {'id': row['id'], 'name': row['name'], 'icon': ICONS + row['icon'], 'status': _colour(STATE_COLOURS.get(row['state'], MUTED), state),
            'account': account, 'detail': detail, 'umbrella': umbrella}


def typed_address(url):
    """The address as a person types it: no scheme, and no query (TMDb's holds a 200-character request that nobody can type)."""
    parts = urlsplit(url)
    return (parts.netloc + parts.path).rstrip('/')


def clock(seconds):
    return '%d:%02d' % divmod(max(0, int(seconds)), 60)


def phone_panel(url, qr, stopped, others=()):
    """The panel when no login runs. `others`: more addresses of this device, for a box that sits on two networks."""
    if url:
        alt = 'IP: ' + '  |  '.join(others[:3]) if others else ''
        return {'mode': 'idle', 'heading': 'ניהול מהיר מהטלפון', 'service': '', 'qr': qr, 'url': url, 'alt': alt, 'code': '', 'time': '', 'button': '',
                'text': 'סרוק בטלפון או בחר שירות בשלט', 'hint': 'הטלפון צריך להיות מחובר לאותה רשת ביתית'}
    text = 'הקישור לטלפון נסגר כי לא היה בשימוש. לחץ על "רענן" כדי לפתוח אותו שוב' if stopped else \
        'אין כרגע חיבור לרשת הביתית, ולכן אין קישור לטלפון. אפשר לבחור שירות בשלט'
    return {'mode': 'idle', 'heading': 'ניהול מהיר מהטלפון', 'service': '', 'qr': '', 'url': '', 'alt': '', 'code': '', 'time': '', 'button': '',
            'text': text, 'hint': ''}


def login_panel(view, qr):
    """The panel of one login (a session dict of auth_flows)."""
    state = view['state']
    out = {'mode': 'login', 'heading': 'חיבור חשבון', 'service': view['name'], 'qr': '', 'url': '', 'alt': '', 'code': '', 'time': '', 'hint': '',
           'button': 'ביטול'}
    if state == auth_flows.WAITING:
        out.update(qr=qr, url=typed_address(view['verification_url']), code=view['user_code'], time=clock(view['expires_in']),
                   text='ממתין לאישור...')
        out['hint'] = 'סרוק, או פתח את הכתובת והקלד את הקוד' if view['user_code'] else 'סרוק את הקוד ואשר בטלפון. אין קוד להקליד'
    elif state == auth_flows.CONNECTED:
        out.update(text=_colour(GREEN, 'מחובר ✓'), button='')
    elif state in auth_flows.FINAL:
        out.update(text=_colour(RED, view['error_text'] or 'החיבור לא הושלם'), button='חזרה')
    else:
        out['text'] = 'שומר את החיבור...' if state == auth_flows.SAVING else 'מבקש קוד מהשירות...'
    return out


# ---------------------------------------------------------------- the window
class AccountHubWindow(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, **kwargs):
        super().__init__()
        self.changed = threading.Event()        # set by any thread: look at the state again, now
        self.actions = hub_actions.Actions(on_change=self.changed.set)
        self.phone = None
        self.closed = self.ready = self.closed_by_user = False
        self.after = ''                         # the builtin to run once the window is gone (Gemini's own dialog)
        self._commands = collections.deque()
        self._rows = []                         # the services in the list now
        self._drawn = {}                        # window property -> value now on screen
        self._dismissed = set()                 # logins the panel no longer shows
        self._finished_at = {}                  # login -> when it ended
        self._asked = set()                     # logins whose watched question the TV already asked
        self._pending_since = {}
        self._told = set()                      # jobs whose result was shown
        self._offer_after = ''                  # the job to wait for before offering the master's Real-Debrid
        self._qr = {}                           # text -> image path ('' = being made, or not possible)
        self._qr_threads = []
        self._last_error = ''

    # ------------------------------------------------------------ callbacks: queue only
    def onInit(self):
        self._drawn, self._rows = {}, []        # Kodi calls it again after a skin reload: draw everything
        self.ready = True

    def onClick(self, control):
        if control == LIST:
            position = self.getControl(LIST).getSelectedPosition()
            if 0 <= position < len(self._rows):
                self._commands.append(('service', self._rows[position]['id']))
        elif control == CLOSE:
            self.close()
        elif control in (REFRESH, SYNC_UMBRELLA, SYNC_MASTER, PANEL_BUTTON):
            self._commands.append(('button', control))

    def onAction(self, action):
        if action.getId() in BACK_ACTIONS:
            self.closed_by_user = True
            self.close()

    def close(self):
        self.closed = True
        super().close()

    # ------------------------------------------------------------ the owner thread
    def run(self, monitor):
        self.show()
        give_up = time.monotonic() + LOAD_SECONDS
        try:
            while not self.closed:
                if monitor.waitForAbort(TICK):      # Kodi runs the callbacks above in here
                    break
                if not self.ready and time.monotonic() > give_up:
                    _log('%s was not shown' % XML_FILE, xbmc.LOGERROR)
                    break
                if self.ready and not self.closed:
                    try:
                        self.pump()
                    except Exception as exc:
                        self._note_error(exc)
        finally:
            if not self.closed:
                self.close()

    def _note_error(self, exc):
        name = type(exc).__name__
        if name != self._last_error:                # pump() runs four times a second: one line per kind of failure
            self._last_error = name
            _log('the window could not be updated (%s)' % name, xbmc.LOGWARNING)

    def pump(self):
        if self.phone is None:
            self._start_phone()
            xbmcgui.Window(10000).setProperty(OPEN_PROPERTY, str(xbmcgui.getCurrentWindowDialogId()))
        if self.changed.is_set():
            self.changed.clear()
            self.actions.invalidate()
        self.draw()
        if self._commands:
            kind, value = self._commands.popleft()
            if kind == 'service':
                self.open_service(value)
            else:
                self.press(value)
        if not self.closed:
            self._tell_results()
            self._offer_real_debrid()
            self._ask_watched_source()

    def _start_phone(self):
        self.phone = phone_server.PhoneServer(self.actions)
        self.phone.start()

    # ------------------------------------------------------------ drawing
    def _set(self, name, value):
        if self._drawn.get(name) != value:
            self._drawn[name] = value
            self.setProperty(name, value)

    def draw(self):
        snapshot = self.actions.snapshot()
        flags = snapshot['secondary_profile']
        self._set('title', TITLE)
        if 'profile' not in self._drawn:
            self._set('profile', xbmc.getInfoLabel('System.ProfileName'))
        self._set('umbrella', 'true' if snapshot['umbrella_installed'] else '')
        self._set('umbrella_text', 'Umbrella מותקן: החשבונות מסתנכרנים גם אליו' if snapshot['umbrella_installed'] else 'Umbrella לא מותקן')
        self._set('master', 'true' if flags['is_secondary_profile'] and (flags['has_static'] or hub_actions.real_debrid_missing(snapshot)) else '')
        self._set('busy', 'שומר...' if self.actions.busy() else '')
        self._draw_rows([row_props(row) for row in snapshot['services']])
        self._draw_panel()

    def _draw_rows(self, rows):
        if rows == self._rows:
            return
        first = not self._rows
        control = self.getControl(LIST)
        position = max(0, control.getSelectedPosition()) if not first else 0
        items = []
        for row in rows:
            item = xbmcgui.ListItem(row['name'])
            for key, value in row.items():
                item.setProperty(key, value)
            items.append(item)
        control.reset()
        control.addItems(items)
        self._rows = rows
        if 0 < position < len(items):
            control.selectItem(position)
        if first:
            self.setFocusId(LIST)

    def _shown_login(self):
        """The login the panel shows: the newest one that was not dismissed; a finished one leaves by itself unless it failed."""
        now = time.monotonic()
        for view in reversed(self.actions.sessions()):
            if view['session'] in self._dismissed:
                continue
            if view['state'] in auth_flows.FINAL:
                ended = self._finished_at.setdefault(view['session'], now)
                if view['state'] == auth_flows.CANCELLED or (view['state'] == auth_flows.CONNECTED and now - ended > SHOW_RESULT):
                    self._dismissed.add(view['session'])
                    continue
            return view
        return None

    def _draw_panel(self):
        view = self._shown_login()
        url = self.phone.url if self.phone.alive else ''
        if view:
            target = view['verification_url_complete'] or view['verification_url']
            panel = login_panel(view, self._qr_of(target))
        else:
            panel = phone_panel(url, self._qr_of(url), stopped=bool(self.phone.url), others=self.phone.others)
        self._set('phone', url if view else '')
        button_gone = bool(self._drawn.get('panel_button')) and not panel['button']
        focused = self._focused() if button_gone else 0         # asked before the button disappears
        for name, value in panel.items():
            self._set('panel_' + name, value)
        self._draw_qr(panel['qr'])
        if focused == PANEL_BUTTON:
            self.setFocusId(LIST)

    def _draw_qr(self, path):
        """The images are set from here, not by $INFO[] in the file: useCache=False keeps Kodi's texture cache out of the way."""
        if self._drawn.get('qr_image') != path:
            self._drawn['qr_image'] = path
            for ident in QR_IMAGES:
                self.getControl(ident).setImage(path, False)

    def _focused(self):
        try:
            return self.getFocusId()
        except RuntimeError:                    # Kodi's answer when nothing has the focus
            return 0

    def _qr_of(self, text):
        """The image of `text`, or '' until it is ready. The matrix takes a moment on a weak box, so a helper thread makes it."""
        if text and text not in self._qr:
            self._qr[text] = ''

            def make():
                self._qr[text] = qr_helper.make_qr(text)
            thread = threading.Thread(target=make, name='povil-hub-qr', daemon=True)
            self._qr_threads.append(thread)
            thread.start()
        return self._qr.get(text, '')

    # ------------------------------------------------------------ what a click does
    def press(self, control):
        if control == REFRESH:
            self.actions.invalidate()
            if not self.phone.alive:
                self._start_phone()
        elif control == SYNC_UMBRELLA:
            self.actions.sync_umbrella()
        elif control == SYNC_MASTER:
            self._sync_master()
        elif control == PANEL_BUTTON:
            view = self._shown_login()
            if view:
                self._dismissed.add(view['session'])
                self.actions.cancel(view['session'])

    def _login(self, service_id):
        view = self.actions.start(service_id)
        self._dismissed.discard(view['session'])

    def open_service(self, service_id):
        row = next(r for r in self.actions.snapshot()['services'] if r['id'] == service_id)
        if row['state'] == services.UNAVAILABLE:
            xbmcgui.Dialog().ok(row['name'], 'התוסף שמנהל את החיבור הזה לא מותקן.')
        elif service_id == 'gemini':
            self._gemini_menu(row)
        elif row['state'] in CONNECTED_STATES:
            self._connected_menu(row)
        elif row['auth'] == 'password':
            self._easynews(row)
        else:
            self._login(service_id)

    def _gemini_menu(self, row):
        """A key typed here goes to the subtitle add-on through gemini_bridge; its own QR pairing stays one choice away."""
        choices = [('type', 'הזן/החלף מפתח Gemini במקלדת'), ('pair', 'צימוד עם QR נפרד (תוסף הכתוביות)')]
        if row['state'] == services.CONNECTED:
            choices.append(('disconnect', 'נתק Gemini'))
        picked = xbmcgui.Dialog().select('%s: %s' % (row['name'], row['state_label']), [label for _name, label in choices])
        choice = choices[picked][0] if picked >= 0 else ''
        if choice == 'type':
            key = xbmcgui.Dialog().input('מפתח Gemini (API Key)').strip()
            if key:
                logging.log_notify(TITLE, 'מאמת ושומר מפתח...', times=4000)
                self.actions.save_gemini(key)
        elif choice == 'pair':
            # The subtitle add-on opens dialogs and a pairing page of its own: this window has to be gone first
            self.after = services.BY_ID['gemini']['action']
            self.close()
        elif choice == 'disconnect':
            if xbmcgui.Dialog().yesno(TITLE, 'לנתק את Gemini?\nהמפתח יימחק מתוסף הכתוביות.'):
                self.actions.clear_gemini()

    def _connected_menu(self, row):
        password = row['auth'] == 'password'
        choices = [('login', 'עדכן פרטי התחברות' if password else 'חבר מחדש'), ('disconnect', 'נתק חשבון')]
        if row['id'] in hub_actions.WATCHED_NAMES and hub_actions.both_trackers_connected(self.actions.snapshot()):
            choices.append(('watched', 'הגדר כמקור סימון נצפה'))
        picked = xbmcgui.Dialog().select('%s: %s' % (row['name'], row['state_label']), [label for _name, label in choices])
        choice = choices[picked][0] if picked >= 0 else ''
        if choice == 'login':
            if password:
                self._easynews(row)
            else:
                self._login(row['id'])
        elif choice == 'disconnect':
            self._disconnect(row)
        elif choice == 'watched':
            self.actions.watched_source(row['id'])

    def _disconnect(self, row):
        shared = row['kind'] in (services.STATIC, services.MIRRORED) and self.actions.snapshot()['umbrella_installed']
        text = 'לנתק את %s?' % row['name'] + ('\nהחשבון המסונכרן ינותק גם מ-POV וגם מ-Umbrella.' if shared else '')
        if xbmcgui.Dialog().yesno(TITLE, text):
            self.actions.disconnect(row['id'])

    def _easynews(self, row):
        dialog = xbmcgui.Dialog()
        dialog.ok('Easynews', 'בשלב הבא מקלידים שם משתמש וסיסמה.\nהפרטים לא נבדקים מול האתר: אם יש טעות, פשוט לא יהיו תוצאות מ-Easynews.')
        username = dialog.input('שם המשתמש ב-Easynews', defaultt=row['account']).strip()
        if not username:
            return
        password = dialog.input('הסיסמה ב-Easynews', option=xbmcgui.ALPHANUM_HIDE_INPUT).strip()
        if password:
            self.actions.save_easynews(username, password)

    def _sync_master(self):
        flags = self.actions.snapshot()['secondary_profile']
        if not flags['has_static']:
            self._offer_after = 'now'
            return
        if flags['replaces_static'] and not xbmcgui.Dialog().yesno(
                TITLE, 'חלק מהשירותים מחוברים בפרופיל הזה לחשבון אחר.\nהסנכרון יחליף אותם בחשבונות של הפרופיל הראשי. להמשיך?'):
            return
        self._offer_after = self.actions.sync_master()['job']

    def _offer_real_debrid(self):
        """After the static services: the master's Real-Debrid, when this profile has none."""
        if not self._offer_after:
            return
        if any(job['job'] == self._offer_after and job['state'] == hub_actions.RUNNING for job in self.actions.jobs()):
            return
        self._offer_after = ''
        snapshot = self.actions.snapshot()
        if not hub_actions.real_debrid_missing(snapshot):
            return
        picked = xbmcgui.Dialog().select('Real-Debrid מחובר בפרופיל הראשי, אבל לא כאן', [
            'אשר את אותו חשבון Real-Debrid (מומלץ)', 'העתק חיבור Real-Debrid מהפרופיל הראשי (טוקן משותף)', 'לא עכשיו'])
        if picked == 0:
            states = {row['id']: row['state'] for row in snapshot['services']}
            self._login('realdebrid' if states.get('realdebrid') == services.DISCONNECTED else 'realdebrid_umbrella')
        elif picked == 1 and xbmcgui.Dialog().yesno(
                'Real-Debrid', 'שני הפרופילים ישתמשו באותו טוקן. חידוש שלו בפרופיל אחד עלול לנתק את השני.\nלהעתיק בכל זאת?'):
            self.actions.copy_realdebrid()

    # ------------------------------------------------------------ what happened meanwhile
    def _tell_results(self):
        for job in self.actions.jobs():
            if job['state'] != hub_actions.RUNNING and job['job'] not in self._told:
                self._told.add(job['job'])
                if job['message']:
                    logging.log_notify(TITLE, job['message'], times=4000)

    def _ask_watched_source(self):
        """Trakt and MDBList are both connected and the user has not said which one keeps the watched ticks: ask once. The phone
        that made the login shows the same question, so it gets some time to answer first."""
        view = self.actions.watched_pending()
        if view is None or view['session'] in self._asked:
            return
        since = self._pending_since.setdefault(view['session'], time.monotonic())
        if self.actions.from_phone(view['session']) and time.monotonic() - since < PHONE_ANSWER_TIME:
            return
        self._asked.add(view['session'])
        sources = list(hub_actions.WATCHED_NAMES)
        picked = xbmcgui.Dialog().select('איזה שירות יסמן סרטים וסדרות כנצפים?', list(hub_actions.WATCHED_NAMES.values()))
        if picked >= 0:
            self.actions.watched_source(sources[picked])

    # ------------------------------------------------------------ the end
    def release(self, monitor):
        """After the window: no server, no login, no image left. A write that has started is given time to finish."""
        if self.phone is not None:
            self.phone.stop()
        self.actions.close()
        deadline = time.monotonic() + DRAIN_SECONDS
        while self.actions.busy() and time.monotonic() < deadline and not monitor.waitForAbort(0.1):
            pass
        for thread in self._qr_threads:
            thread.join(1)
        qr_helper.cleanup()


def _already_open(home):
    """A second press while the window opens, or while it is open. An id left behind by a script that was killed is not believed."""
    value = home.getProperty(OPEN_PROPERTY)
    if value.startswith('opening:'):
        try:
            return 0 <= time.time() - float(value[8:]) < 10
        except ValueError:
            return False
    return value.isdigit() and xbmc.getCondVisibility('Window.IsVisible(%s)' % value)


def open_account_hub():
    """Show the window until it is closed. True when it was shown (or is open already), False when Kodi could not load it."""
    home, monitor = xbmcgui.Window(10000), xbmc.Monitor()
    if _already_open(home):
        return True
    home.setProperty(OPEN_PROPERTY, 'opening:%f' % time.time())
    after = ''
    try:
        qr_helper.cleanup()             # images of a session that was killed
        try:
            window = AccountHubWindow(XML_FILE, CONFIG.ADDON_PATH, 'Default', '1080i')
        except Exception as exc:
            _log('%s did not load (%s)' % (XML_FILE, type(exc).__name__), xbmc.LOGERROR)
            return False
        try:
            window.run(monitor)
        finally:
            window.release(monitor)
        shown, after = window.ready or window.closed_by_user or monitor.abortRequested(), window.after
        del window
    finally:
        home.clearProperty(OPEN_PROPERTY)
    if after and not monitor.waitForAbort(0.3):
        # RunScript returns at once and Gemini's screens run in the subtitle add-on's own script, with no signal when they end. The Hub
        # is not opened again behind them: two modal windows and two pairing pages would fight over the screen.
        xbmc.executebuiltin(after)
    return shown
