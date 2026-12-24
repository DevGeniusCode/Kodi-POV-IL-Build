# MoranSubs by MoranTheKing - https://github.com/MoranTheKing/Kodi-POV-IL
# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
"""Umbrella / MDBList / Trakt repair steps and the service-mirror keeper.

Moved verbatim from service.subtitles.kodipovilai/service.py (Phase 3, step 3); only the import prefix differs.

Phase 5: the source patches of Umbrella (prewarm, source name, subtitle match, MDBList token and sync) are registry entries
now, and its settings (API language, content filters, External Provider, CocoScrapers providers, defaults) are baked into
userdata. What stays here is data that is rebuilt after an Umbrella update, the two token mirrors, and the two edits the
registry cannot express (the Hebrew-search URL fix and the personal-list order).
"""
import threading


def _maybe_sync_fentastic_ratings():
    """FENtastic's ratings follow POV's MDBList login (accounts_auth/fentastic_ratings). It needs no Umbrella and logs its own outcome."""
    try:
        from resources.libs.accounts_auth import fentastic_ratings
        fentastic_ratings.sync()
    except Exception:
        pass


def _maybe_patch_umbrella():
    """Hebrew menu strings, the POV -> Umbrella login mirrors and the two
    runtime source edits for Umbrella (the opt-in pilot add-on). Instant no-op for everyone who never installed it."""
    try:
        from resources.libs.host_repairs import kodi_utils
    except Exception:
        return
    # Hebrew for the menus themselves. Additive: we create the he_il folder Umbrella does not ship, so their updates keep
    # applying and a string we did not translate simply falls back to English. An Umbrella update replaces the add-on
    # folder and takes the file with it, so this re-runs at every start.
    try:
        from resources.libs.host_repairs import umbrella_hebrew_ui_patcher
        if umbrella_hebrew_ui_patcher.ensure_patched() == 'patched':
            kodi_utils.log(
                'umbrella_hebrew_ui_patcher: Hebrew menu strings '
                'installed', level='INFO')
    except Exception:
        pass
    # The logins that never rotate (TorBox, AllDebrid, Premiumize, Offcloud, Easynews). It logs its own outcome.
    try:
        from resources.libs.accounts_auth import static_mirror
        static_mirror.sync()
    except Exception:
        pass
    # Keep Umbrella on whatever MDBList and Trakt authorisations POV currently holds. POV owns the refreshing -- only its
    # client_id can -- so this is what carries a refreshed token across to Umbrella, and what covers a user who
    # authorised before this existed.
    #
    # MDBLIST FIRST, AND THE ORDER IS LOAD-BEARING. Both mirrors claim the same two Umbrella settings
    # (indicators.alt / scrobble.source) and the claim is one-shot per key, so whichever runs first while they are still at
    # the shipped Local wins permanently. This build prefers MDBList, and the keeper loop in _start_service_mirror_keeper
    # runs them in this same order for the same reason -- if you change one, change both.
    try:
        from resources.libs.host_repairs import mdblist_umbrella_mirror
        st = mdblist_umbrella_mirror.mirror()
        if st == 'mirrored':
            kodi_utils.log(
                'mdblist_umbrella_mirror: Umbrella now shares POV\'s MDBList '
                'authorisation', level='INFO')
        elif st == 'write_failed':
            kodi_utils.log(
                'mdblist_umbrella_mirror: ' + st, level='WARNING')
    except Exception as e:
        try:
            kodi_utils.log(
                'mdblist_umbrella_mirror failed: {0}'.format(e),
                level='WARNING')
        except Exception:
            pass
    try:
        from resources.libs.host_repairs import trakt_umbrella_mirror
        st = trakt_umbrella_mirror.mirror()
        if st == 'mirrored':
            kodi_utils.log(
                'trakt_umbrella_mirror: Umbrella now shares POV\'s Trakt '
                'authorisation', level='INFO')
        elif st in ('write_failed', 'incomplete'):
            kodi_utils.log('trakt_umbrella_mirror: ' + st, level='WARNING')
    except Exception as e:
        try:
            kodi_utils.log(
                'trakt_umbrella_mirror failed: {0}'.format(e), level='WARNING')
        except Exception:
            pass
    # Searching Umbrella in Hebrew found nothing: the percent-encoded query made Umbrella's own api_key substitution raise,
    # so the request was never sent. See umbrella_tmdb_apikey_patcher for the full account. It REPLACES six call sites, so
    # it cannot be a registry hook.
    try:
        from resources.libs.host_repairs import umbrella_tmdb_apikey_patcher
        st = umbrella_tmdb_apikey_patcher.ensure_patched()
        if st == 'patched':
            kodi_utils.log(
                'umbrella_tmdb_apikey_patcher: non-ASCII search repaired',
                level='INFO')
        elif st in ('unmatched', 'compile_failed', 'write_failed',
                    'read_failed'):
            kodi_utils.log(
                'umbrella_tmdb_apikey_patcher: ' + st, level='WARNING')
    except Exception as e:
        try:
            kodi_utils.log(
                'umbrella_tmdb_apikey_patcher failed: {0}'.format(e),
                level='WARNING')
        except Exception:
            pass
    try:
        from resources.libs.host_repairs import umbrella_list_order_patcher
        st = umbrella_list_order_patcher.ensure_personal_list_order()
        if st in ('patched', 'unmatched', 'write_failed'):
            kodi_utils.log('umbrella personal list order: ' + st)
    except Exception as e:
        kodi_utils.log('umbrella personal list order failed: ' + str(e), level='WARNING')


# The auto-on-play machinery (state, the on-play search/apply flow, and the
# Player listener) lives in the subtitle add-on, resources/lib/autosub/player.py
# (and autosub/policy.py), so the standalone (repo-channel) service runs the exact same code.


def _start_service_mirror_keeper(monitor):
    """Keep Umbrella on whatever MDBList and Trakt authorisations POV holds.

    The startup mirror covers most of it, but POV refreshes its token
    silently in the background -- with its own client_id, the only one that
    can -- and a set-top box stays on for days. Once POV rotates the token,
    the copy Umbrella reads from disk is stale, so the next Umbrella session
    authenticates with a dead token. Umbrella also fixes its Authorization
    header at module-import time and reuses its interpreter, so there is no
    way to hand it a new token mid-session; what matters is that the value on
    disk is right BEFORE it next imports.

    A periodic re-mirror is two settings reads and writes only on a change,
    so it costs nothing to run often. Deliberately NOT a patch to POV's own
    mdbl_refresh(): another injection into somebody else's file, to achieve
    what a cheap poll already achieves, is surface area for no gain.

    Every minute, not every quarter of an hour. The Account Hub pushes a
    fresh connect at once (accounts_auth/auth_flows); this is what lands one
    made on POV's own screen, and every rotation. In the steady state a pass
    is a handful of reads and no writes at all.

    The static logins (accounts_auth/static_mirror) go along: they never
    rotate, but they are connected, replaced and disconnected in POV too.

    MDBLIST BEFORE TRAKT, and the startup pass in _maybe_patch_umbrella_
    language uses the same order for the same reason: both claim the same
    two watch-source settings, once, and first past the post wins.

    FENtastic's ratings marker is looked after in the same loop: it needs
    no Umbrella, and a skin switch or a login made in POV itself reaches it
    within a minute."""
    try:
        from resources.libs.host_repairs import mdblist_umbrella_mirror
    except Exception:
        mdblist_umbrella_mirror = None
    try:
        from resources.libs.host_repairs import trakt_umbrella_mirror
    except Exception:
        trakt_umbrella_mirror = None
    try:
        from resources.libs.host_repairs import umbrella_watch_prompt
    except Exception:
        umbrella_watch_prompt = None
    try:
        from resources.libs.accounts_auth import static_mirror
    except Exception:
        static_mirror = None

    def _loop():
        try:
            if monitor.waitForAbort(90):   # let startup settle first
                return
            while not monitor.abortRequested():
                _maybe_sync_fentastic_ratings()
                if mdblist_umbrella_mirror is not None:
                    try:
                        mdblist_umbrella_mirror.mirror()
                    except Exception:
                        pass
                if trakt_umbrella_mirror is not None:
                    try:
                        trakt_umbrella_mirror.mirror()
                    except Exception:
                        pass
                if static_mirror is not None:
                    static_mirror.sync()        # never raises
                # Deliberately in the keeper and not in the startup steps:
                # it can put a dialog on screen, and boot is already crowded
                # with them. By the first tick the splash is long gone.
                if umbrella_watch_prompt is not None:
                    try:
                        umbrella_watch_prompt.maybe_ask_async()
                    except Exception:
                        pass
                if monitor.waitForAbort(60):
                    break
        except Exception:
            pass

    try:
        threading.Thread(target=_loop, daemon=True).start()
    except Exception:
        pass
