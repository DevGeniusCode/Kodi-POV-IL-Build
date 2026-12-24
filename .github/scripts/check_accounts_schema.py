#!/usr/bin/env python3
"""Do the setting ids and routes our Account Hub relies on still exist in the current POV and Umbrella?

Usage::

    python .github/scripts/check_accounts_schema.py            # the versions their repositories serve now (CI)
    python .github/scripts/check_accounts_schema.py --local    # the copies in _reference_addons/ (offline)

WHY IT EXISTS: a setting id that an add-on renames does not fail. Kodi writes the unknown id nowhere, reads '' back, and the Hub
shows "not connected" for a working login (pov_visibility_mgr looked for rd.auth and torbox.token for months). POV and Umbrella
update themselves on every device, so we want to know the day it happens.

The ids come from the code that uses them: accounts_auth/services.py (the registry) and patches/pov_visibility_mgr._SOURCES. In the
default mode each add-on's zip is downloaded from the index repository.povil.upstream points at and read in memory; nothing is
written to disk.

  FAIL  a declared setting id is gone, a switch or an application id has another default than we assume, a class, route or cache
        name we call is gone, or POV no longer refreshes its MDBList login in the background (FENtastic's ratings use that login and
        nothing else refreshes it)
  WARN  an address or a client id of a login flow is no longer in POV's / Umbrella's code: compare auth_flows.py with it

Exit code 1 on any FAIL. Run daily by .github/workflows/upstream-health.yml.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import io
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
from kodi_addons import REPO_ROOT  # noqa: E402

LIBS = os.path.join(REPO_ROOT, "plugin.program.kodipovilwizard", "resources", "libs")
POV_CLASSES = ("Trakt", "MDBList", "TMDbList", "Premiumize", "Offcloud", "TorBox", "RealDebrid", "AllDebrid", "EasyNews")
UMBRELLA_ACTIONS = ("rd_Authorize", "rd_Revoke", "ad_Authorize", "ad_Revoke", "pm_Authorize", "pm_Revoke", "tb_Authorize", "tb_Revoke",
                    "oc_Authorize", "oc_Deauthorize", "traktAuth", "traktRevoke", "mdblistAuth", "mdblistRevoke")
MYSERVICES, ENTRY, CACHE = (f"resources/lib/modules/{n}.py" for n in ("myservices", "entry", "cache"))
MDBLIST = "resources/lib/indexers/mdblist_api.py"
POV_FLOW_STRINGS = (
    "https://api.torbox.app", "/v1/api/user/auth/device/start", "/v1/api/user/auth/device/token", "/v1/api/user/me",
    "https://api.alldebrid.com", "/v4/pin/get", "/v4/user", "https://www.premiumize.me", "'384733001'", "/api/account/info",
    "https://offcloud.com", "/oauth/device/code", "https://app.real-debrid.com", "/oauth/v2/device/credentials", "/oauth/v2/token",
    "'X245A4XAIBGVM'", "https://auth.trakt.tv", "/oauth/device/token", "/oauth/revoke", "https://api.trakt.tv/users/me",
    "https://api.mdblist.com", "/oauth/device-authorization/", "https://api.themoviedb.org", "/4/auth/request_token",
    "/4/auth/access_token", "/3/authentication/session/convert/4", "/3/authentication/session'")
UMBRELLA_FLOW_STRINGS = ("https://api.real-debrid.com/oauth/v2/", "X245A4XAIBGVM", "http://oauth.net/grant_type/device/1.0")


def load(rel: str):
    """Import one Wizard module by its path (both are importable without Kodi)."""
    path = os.path.join(LIBS, *rel.split("/"))
    spec = importlib.util.spec_from_file_location("povil_" + os.path.basename(path)[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- where the two add-ons come from
class LocalAddon:
    def __init__(self, addon_id: str):
        self.root = os.path.join(REPO_ROOT, "_reference_addons", addon_id)

    def read(self, rel: str) -> str:
        with open(os.path.join(self.root, *rel.split("/")), encoding="utf-8-sig") as fh:
            return fh.read()


class RemoteAddon:
    """The highest version any <dir> of repository.povil.upstream that serves Kodi 21 offers, unzipped in memory."""

    def __init__(self, addon_id: str):
        from check_upstreams import fetch, parse_dirs
        best = None
        for block in parse_dirs(os.path.join(REPO_ROOT, "repository.povil.upstream", "addon.xml")):
            if "maxversion=" in block["range"]:
                continue                                    # an index for an older Kodi
            status, body = fetch(block["info"])
            if status != 200:
                continue
            for node in ET.fromstring(body).iter("addon"):
                if node.get("id") == addon_id:
                    version = node.get("version") or "0"
                    key = [int(n) for n in re.findall(r"\d+", version)]
                    if best is None or key > best[0]:
                        best = key, version, block["datadir"]
        if best is None:
            raise OSError(f"{addon_id}: no index offers it (or none could be fetched)")
        url = f"{best[2].rstrip('/')}/{addon_id}/{addon_id}-{best[1]}.zip"
        status, body = fetch(url)
        if status != 200:
            raise OSError(f"{url}: {status}")
        self.id, self.zip = addon_id, zipfile.ZipFile(io.BytesIO(body))

    def read(self, rel: str) -> str:
        return self.zip.read(f"{self.id}/{rel}").decode("utf-8-sig")


# --------------------------------------------------------------------------- the checks
def declared(text: str) -> dict[str, str]:
    """{setting id: default} of a settings.xml, in the old (default="") and the new (<default>) format."""
    return {n.get("id"): (n.get("default") if n.get("default") is not None else n.findtext("default") or "")
            for n in ET.fromstring(text).iter("setting") if n.get("id")}


def mdblist_refresh_gaps(api: str, entry: str) -> list[str]:
    """What is missing from the chain that keeps POV's MDBList login fresh with nobody opening POV:
    SyncMonitorService -> mdbl_sync_activities(init_callback=True) -> mdbl_expires -> mdbl_refresh."""
    def body(tree, name):
        return next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == name), None)

    def calls(node, name, **keywords):
        for call in ast.walk(node) if node else ():
            if isinstance(call, ast.Call) and getattr(call.func, "id", getattr(call.func, "attr", "")) == name:
                given = {k.arg: getattr(k.value, "value", None) for k in call.keywords}
                if all(given.get(key) is value for key, value in keywords.items()):
                    return True
        return False
    api_tree, entry_tree = ast.parse(api), ast.parse(entry)
    refresh = body(api_tree, "mdbl_refresh")
    stored = {n.value for n in ast.walk(refresh) if isinstance(n, ast.Constant)} if refresh else set()
    return [text for good, text in (
        (calls(body(entry_tree, "SyncMonitorService"), "mdbl_sync_activities", init_callback=True),
         "SyncMonitorService no longer calls mdbl_sync_activities(init_callback=True)"),
        (calls(body(api_tree, "mdbl_sync_activities"), "mdbl_expires"), "mdbl_sync_activities no longer calls mdbl_expires"),
        (calls(body(api_tree, "mdbl_expires"), "mdbl_refresh"), "mdbl_expires no longer calls mdbl_refresh"),
        ({"mdblist.token", "mdblist.refresh"} <= stored, "mdbl_refresh no longer stores mdblist.token and mdblist.refresh")) if not good]


def check(open_addon, services, visibility):
    """(fails, warns, summary lines)."""
    fails, warns, info = [], [], []
    settings = {}
    addons = {}
    for addon_id in (services.POV, services.UMBRELLA):
        addon = addons[addon_id] = open_addon(addon_id)
        version = ET.fromstring(addon.read("addon.xml")).get("version")
        have = settings[addon_id] = declared(addon.read("resources/settings.xml"))
        want = services.credential_ids(addon_id) + services.switch_ids(addon_id)
        fails += [f"{addon_id} {version}: setting '{i}' (accounts_auth/services.py) is gone" for i in want if i not in have]
        for ident in services.switch_ids(addon_id):
            if ident.endswith((".enabled", ".enable")) or ident in services.SWITCH_DEFAULTS:
                assumed = services.SWITCH_DEFAULTS.get(ident, "true")
                if ident in have and have[ident].lower() != assumed:
                    fails.append(f"{addon_id} {version}: '{ident}' now ships '{have[ident]}', services.py assumes '{assumed}'")
        info.append(f"{addon_id} {version}: {len(want)} setting ids")

    for ident in services.POV_APP_IDS:
        if ident in settings[services.POV] and not settings[services.POV][ident]:
            fails.append(f"{services.POV}: '{ident}' has no default any more; auth_flows.py cannot log in without it")
    for addon_id, groups in visibility._SOURCES:
        have = settings.get(addon_id)
        if have is None:
            fails.append(f"pov_visibility_mgr._SOURCES names {addon_id}, which this script does not know")
            continue
        fails += [f"{addon_id}: setting '{i}' (pov_visibility_mgr, {name}) is gone"
                  for name, ids in groups.items() for i in ids if i not in have]

    pov = addons[services.POV]
    source = pov.read(MYSERVICES)
    top = {n.name: n for n in ast.parse(source).body if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
    fails += [f"POV {MYSERVICES}: {n} is gone" for n in ("authorize", "RepeatTimer") + POV_CLASSES if n not in top]
    for name in POV_CLASSES:
        methods = {n.name for n in getattr(top.get(name), "body", ()) if isinstance(n, ast.FunctionDef)}
        if name in top and not {"set", "clear"} <= methods:
            fails.append(f"POV {MYSERVICES}: {name} has no set() / clear() any more")
    if not re.search(r"'myservices'\s*:.*'modules\.myservices'\s*,\s*'authorize'", pov.read(ENTRY)):
        fails.append(f"POV {ENTRY}: mode=myservices no longer calls modules.myservices.authorize")
    caches = set(re.findall(r"cache_type == '(\w+)'", pov.read(CACHE)))
    fails += [f"POV {CACHE}: cache '{s[services.POV]['cache']}' is gone" for s in services.SERVICES
              if services.POV in s and s[services.POV]["cache"] not in caches]
    warns += [f"POV {MYSERVICES}: {text} is no longer there" for text in POV_FLOW_STRINGS if text not in source]
    gaps = mdblist_refresh_gaps(pov.read(MDBLIST), pov.read(ENTRY))
    fails += [f"POV MDBList refresh (FENtastic's ratings need it): {gap}" for gap in gaps]
    if not gaps:
        info.append("POV: the background refresh of the MDBList login is intact")

    umbrella = addons[services.UMBRELLA]
    router = umbrella.read("resources/lib/modules/router.py")
    fails += [f"Umbrella router: action {a} is gone" for a in UMBRELLA_ACTIONS if not re.search(r"['\"]%s['\"]" % a, router)]
    if "'umbrella.trakt.access_token'" not in umbrella.read("resources/lib/modules/trakt.py"):
        fails.append("Umbrella trakt.py: the window property umbrella.trakt.access_token is gone")
    source = umbrella.read("resources/lib/debrid/realdebrid.py")
    warns += [f"Umbrella realdebrid.py: {text} is no longer there" for text in UMBRELLA_FLOW_STRINGS if text not in source]
    info.append(f"POV: {len(POV_CLASSES)} login classes, {len(caches)} cache names; Umbrella: {len(UMBRELLA_ACTIONS)} login actions")
    return fails, warns, info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--local", action="store_true", help="read _reference_addons/ instead of the live repositories")
    args = parser.parse_args()
    services = load("accounts_auth/services.py")
    visibility = load("patches/pov_visibility_mgr.py")
    try:
        fails, warns, info = check(LocalAddon if args.local else RemoteAddon, services, visibility)
    except (OSError, KeyError, ET.ParseError, SyntaxError, zipfile.BadZipFile) as exc:
        fails, warns, info = [f"could not read an add-on: {exc}"], [], []
    for line in info:
        print("ok    " + line)
    for line in warns:
        print("WARN  " + line)
    for line in fails:
        print("FAIL  " + line)
    print(f"accounts schema: {len(fails)} failed, {len(warns)} warnings")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
