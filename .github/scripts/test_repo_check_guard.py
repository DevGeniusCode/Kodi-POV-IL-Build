#!/usr/bin/env python3
"""Offline tests: the Wizard never posts UpdateAddonRepos while an update window is open. Stdlib only, no Kodi, no network, no waiting.

    python .github/scripts/test_repo_check_guard.py

Kodi 21.3 holds the repository updater's lock while it installs a batch; UpdateAddonRepos on the GUI thread needs that lock, and the
active skin's install needs the GUI thread (hang dump of 25 Dec 2026). The park file is a real file in a temporary folder with real ages.
"""
import ast
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
WIZARD = os.path.join(REPO, 'plugin.program.kodipovilwizard')
sys.path.insert(0, WIZARD)
sys.dont_write_bytecode = True

ROOT = tempfile.mkdtemp(prefix='povil_guard_')
TEMP, ADDONS = (os.path.join(ROOT, n) for n in ('temp', 'addons'))
PACKAGES = os.path.join(ADDONS, 'packages')
PARK = os.path.join(TEMP, 'addon_update_window.flag')


class Kodi:
    """What the modules under test ask of Kodi, recorded."""

    def reset(self):
        self.builtins, self.logs, self.toasts, self.properties, self.mode, self.on_wait = [], [], [], {}, 1, None

    def posts(self):
        return [b for b in self.builtins if b.startswith('UpdateAddonRepos')]

    def logged(self, text):
        return [line for line in self.logs if text in line]

    def rpc(self, query):
        query = json.loads(query)
        if query['method'] == 'Settings.SetSettingValue':
            self.mode = query['params']['value']
            return json.dumps({'result': True})
        return json.dumps({'result': {'value': self.mode}})


KODI = Kodi()
CONFIG = types.SimpleNamespace(ADDONTITLE='Wizard', COLOR1='red', COLOR2='white', ADDONS=ADDONS, PACKAGES=PACKAGES,
                               DB_FILES=['Addons'], FORCEUPDATEFAST_ONSTARTUP_NOTIFY='false')


class Monitor:
    def waitForAbort(self, seconds=0):
        return bool(KODI.on_wait and KODI.on_wait(seconds))

    def abortRequested(self):
        return False


class Window:
    def __init__(self, _id):
        pass

    def getProperty(self, name):
        return KODI.properties.get(name, '')

    def setProperty(self, name, value):
        KODI.properties[name] = value

    def clearProperty(self, name):
        KODI.properties.pop(name, None)


def module(name, **values):
    made = mock.MagicMock(name=name)
    for key, value in values.items():
        setattr(made, key, value)
    sys.modules[name] = made
    return made


def install_stubs():
    module('xbmc', LOGDEBUG=0, LOGINFO=1, LOGWARNING=2, LOGERROR=3, Monitor=Monitor, executeJSONRPC=KODI.rpc,
           executebuiltin=lambda command, wait=False: KODI.builtins.append(command),
           log=lambda text, level=1: KODI.logs.append(text), getCondVisibility=lambda condition: False)
    module('xbmcgui', Window=Window)
    module('xbmcvfs', translatePath=lambda path: TEMP)
    module('xbmcaddon')
    logging = module('resources.libs.common.logging', log=lambda text, level=1: KODI.logs.append(text),
                     log_notify=lambda title, text, *a, **k: KODI.toasts.append(text), grab_log=lambda *a, **k: '')
    tools = module('resources.libs.common.tools', percentage=lambda a, b: 100)
    module('resources.libs.common.config', CONFIG=CONFIG)
    module('resources.libs.common.directory')
    import resources.libs.common as common
    common.logging, common.tools, common.directory = logging, tools, sys.modules['resources.libs.common.directory']


KODI.reset()
install_stubs()
from resources.libs import check, db  # noqa: E402
from resources.libs.gui import addon_menu  # noqa: E402
from resources.libs.provisioning import addon_state, repo_bootstrap, update_mode  # noqa: E402


def write(path, age=0.0):
    with open(path, 'w') as handle:
        handle.write('x')
    os.utime(path, (time.time() - age,) * 2)


class Case(unittest.TestCase):
    def setUp(self):
        for folder in (TEMP, ADDONS):
            shutil.rmtree(folder, ignore_errors=True)
        for folder in (TEMP, PACKAGES, os.path.join(ADDONS, 'temp')):
            os.makedirs(folder)
        CONFIG.DATABASE = tempfile.mkdtemp(dir=ROOT)    # its own: force_check_updates leaves its connection open
        KODI.reset()


class ForceUpdate(Case):
    """db.forceUpdate: startup.py (startup=True) and the Maintenance entry (mode=forceupdateFAST)."""

    def test_normal_boot_posts_once(self):
        write(os.path.join(PACKAGES, 'skin.fentastic-1.0.46.zip'), age=7200)
        db.forceUpdate(startup=True)
        self.assertEqual(KODI.builtins, ['UpdateAddonRepos'])
        self.assertFalse(KODI.logged('skipped'))

    def test_start_inside_a_window_posts_nothing_and_says_so(self):
        write(PARK)
        db.forceUpdate(startup=True)
        self.assertEqual(KODI.builtins, [])
        self.assertEqual(len(KODI.logged('[Force Update] skipped: an update window is open')), 1)
        self.assertEqual(KODI.toasts, [])

    def test_self_update_sequence_of_startup_py(self):
        """The old Wizard's window beats, the new startup.py settles the mode, then reaches forceUpdate: the park file must survive."""
        KODI.mode = update_mode.ON
        update_mode.beat()
        update_mode.settle_at_start()
        self.assertTrue(update_mode.services_parked())
        self.assertEqual(KODI.mode, update_mode.ON)
        db.forceUpdate(startup=True)
        self.assertEqual(KODI.posts(), [])

    def test_start_without_a_usable_park_file_while_kodi_installs(self):
        """A window of a Wizard older than 0.5.13 (no park file), or one whose beat stopped: the package Kodi has just written tells."""
        for age in (None, update_mode.WINDOW_STALE_SECONDS + 5):
            with self.subTest(park_age=age):
                self.setUp()
                if age:
                    write(PARK, age)
                write(os.path.join(PACKAGES, 'plugin.program.kodipovilwizard-0.5.23.zip'), age=40)
                db.forceUpdate(startup=True)
                self.assertEqual(KODI.posts(), [])
                self.assertEqual(len(KODI.logged('skipped at start: Kodi is installing (packages/plugin.program.kodipovilwizard')), 1)

    def test_stale_park_file_does_not_block(self):
        write(PARK, update_mode.WINDOW_STALE_SECONDS + 5)
        db.forceUpdate(startup=True)
        self.assertEqual(KODI.posts(), ['UpdateAddonRepos'])

    def test_menu_posts_and_scans_even_after_a_recent_install(self):
        write(os.path.join(PACKAGES, 'plugin.video.pov-6.12.14.zip'), age=5)
        db.forceUpdate()
        self.assertEqual(KODI.builtins, ['UpdateAddonRepos', 'UpdateLocalAddons()'])

    def test_menu_inside_a_window_tells_the_user(self):
        write(PARK)
        db.forceUpdate()
        self.assertEqual(KODI.builtins, [])
        self.assertEqual(KODI.toasts, [update_mode.BUSY_TEXT])


class Callers(Case):
    def database(self):
        path = os.path.join(CONFIG.DATABASE, 'Addons33.db')
        connection = sqlite3.connect(path)
        connection.execute('CREATE TABLE repo (addonID TEXT, version TEXT, checksum TEXT, lastcheck TEXT)')
        connection.execute("INSERT INTO repo VALUES ('repository.povil', '1.0.3', 'abc', '2026-12-25 18:00:00')")
        connection.commit()
        return connection

    def test_force_check_leaves_the_database_alone_inside_a_window(self):
        connection = self.database()
        write(PARK)
        for over in (False, True):
            db.force_check_updates(over=over)
        self.assertEqual(connection.execute('SELECT version, checksum FROM repo').fetchall(), [('1.0.3', 'abc')])
        connection.close()
        self.assertEqual((KODI.posts(), KODI.toasts), ([], [update_mode.BUSY_TEXT]))
        self.assertEqual(len(KODI.logged('[Force Check] skipped')), 2)

    def test_force_check_works_when_no_window_is_open(self):
        connection = self.database()
        stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() + 5))

        def kodi_checks(command, wait=False):
            KODI.builtins.append(command)
            if command == 'UpdateAddonRepos':
                self.assertEqual(connection.execute('SELECT checksum FROM repo').fetchall(), [('',)])
                connection.execute('UPDATE repo SET lastcheck = ?', (stamp,))
                connection.commit()
        with mock.patch.object(sys.modules['xbmc'], 'executebuiltin', kodi_checks):
            db.force_check_updates(auto=True, over=True)
        connection.close()
        self.assertEqual(KODI.builtins, ['UpdateAddonRepos', 'UpdateLocalAddons'])

    def test_broken_repositories_scan(self):
        os.makedirs(os.path.join(ADDONS, 'repository.povil'))
        write(PARK)
        with mock.patch.object(sys.modules['xbmcgui'].DialogProgress(), 'iscanceled', return_value=False), \
                mock.patch.dict(sys.modules, {'resources.libs.gui.window': mock.MagicMock()}):
            check.check_repos()
            self.assertEqual((KODI.posts(), KODI.toasts), ([], [update_mode.BUSY_TEXT]))
            os.remove(PARK)
            check.check_repos()
        self.assertEqual(KODI.posts(), ['UpdateAddonRepos'])

    def test_repository_bootstrap(self):
        for parked in (True, False):
            with self.subTest(parked=parked), mock.patch.object(repo_bootstrap, 'install_repository', return_value=True), \
                    mock.patch.object(addon_state, 'on_disk', return_value=False), \
                    mock.patch.object(addon_state, 'has_addon', side_effect=[False, False] + [True] * 9):
                self.setUp()
                if parked:
                    write(PARK)
                self.assertTrue(repo_bootstrap.ensure_repositories())
                self.assertEqual(KODI.builtins, ['UpdateLocalAddons'] + ([] if parked else ['UpdateAddonRepos']))
                self.assertEqual(len(KODI.logged('Repository bootstrap: UpdateAddonRepos not posted')), int(parked))

    def test_check_before_an_install_waits_for_the_window_to_close(self):
        write(PARK)
        waits = []

        def closes(seconds):
            waits.append(seconds)
            if len(waits) == 3:
                self.assertEqual(KODI.posts(), [])
                os.remove(PARK)
        KODI.on_wait = closes
        with mock.patch.object(addon_state, 'repo_check_stamp', side_effect=['old', 'new']):
            self.assertTrue(addon_state.check_repositories(Monitor()))
        self.assertEqual(KODI.posts(), ['UpdateAddonRepos'])

    def test_check_gives_up_on_a_window_that_stays_open_and_on_exit(self):
        write(PARK)
        self.assertFalse(addon_state.check_repositories(Monitor(), timeout=0))
        KODI.on_wait = lambda seconds: True
        self.assertFalse(update_mode.wait_until_unparked(30, Monitor()))
        self.assertEqual(KODI.posts(), [])

    def test_new_repository_waits_then_checks_then_installs(self):
        write(PARK)
        KODI.on_wait = lambda seconds: os.remove(PARK)
        index = mock.MagicMock(text='<addons><addon id="repository.x" version="1.0.0"/></addons>')
        with mock.patch.object(addon_menu.tools, 'open_url', side_effect=[True, True, index]), \
                mock.patch.object(db, 'addon_database'), \
                mock.patch.object(addon_menu, 'install_from_kodi', side_effect=lambda i: KODI.builtins.append('install ' + i) or True):
            menu = addon_menu.AddonMenu()
            real = menu.install_addon
            menu.install_addon = lambda *a, **k: None       # the inner call that downloads the repository's zip
            self.assertTrue(real('plugin.x', ['u', 'repository.x', 'u', 'u'], over=True))
        self.assertEqual(KODI.builtins, ['UpdateAddonRepos', 'install plugin.x', 'Container.Refresh()'])


class Source(unittest.TestCase):
    def test_only_the_helper_and_the_window_post_it(self):
        found = set()
        for folder, _dirs, names in os.walk(WIZARD):
            for name in names:
                path = os.path.join(folder, name)
                if not name.endswith('.py') or '__pycache__' in path:
                    continue
                with open(path, encoding='utf-8-sig') as handle:
                    tree = ast.parse(handle.read())
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'executebuiltin' and node.args and
                            isinstance(node.args[0], ast.Constant) and str(node.args[0].value).lower().startswith('updateaddonrepos')):
                        found.add(name)
        self.assertEqual(found, {'update_mode.py', 'update_window.py'})


if __name__ == '__main__':
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(ROOT, ignore_errors=True)
