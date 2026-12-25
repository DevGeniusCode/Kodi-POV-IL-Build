# MoranSubs by MoranTheKing - https://github.com/MoranTheKing/Kodi-POV-IL
# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
"""The build's host-repair runner (Phase 3).

Everything the subtitle add-on's service used to do for the build, in the same order, as its own long-lived script.
Kodi runs ONE service script per add-on, so the Wizard's startup.py launches host_repairs_service.py (which calls main()
here) as an independent script, first thing: nothing in the boot sequence can delay or cancel the repairs, and the
clock-bound POV language-invoker step is reached as early as before.
"""
import threading
import time

try:
    import xbmc
except ImportError:
    xbmc = None

from resources.libs.host_repairs.flow.af3_steps import _maybe_patch_af3_dialog_subtitles, _maybe_patch_hub_search, _maybe_restore_af3_font_early
from resources.libs.host_repairs.flow.addon_update_watch import POLL_SECONDS, AddonUpdateWatch, _busy
from resources.libs.host_repairs.flow.pov_steps import _maybe_default_pov_autoplay, _maybe_revert_pov_always_resume, _maybe_revert_pov_autoplay
from resources.libs.host_repairs.flow.skin_steps import _maybe_default_fentastic_player, _maybe_default_nox_poster_rating, _maybe_enable_osd_autoclose
from resources.libs.host_repairs.flow.startup_pass import _run_build_startup_repairs
from resources.libs.host_repairs.flow.umbrella_steps import _start_service_mirror_keeper
from resources.libs.provisioning.update_window import RUNNER_LOCK, UpdateWindow
from resources.libs.common import thread_report
from resources.libs.common.config import CONFIG
from resources.libs.system.playback_watch import PlaybackWatch
from resources.libs.system.playlist_timeout import SETTING_ID as PLAYLIST_TIMEOUT_SETTING, PlaylistTimeoutSync

LOCK = RUNNER_LOCK     # provisioning/update_window.py reads it too: the Maintenance update check asks this runner for a window
LOCK_STALE_SECONDS = 120
LOCK_REFRESH_SECONDS = 30


def _run_build_flow(monitor):
    # Before the home-rows wait: AF3 without its Hebrew font is boxes.
    _maybe_restore_af3_font_early()

    # Keep the default search target correct even before a user opens the
    # POV/Umbrella picker, and heal skin XML after an upstream skin update.
    _maybe_patch_hub_search()

    # Heal the FENtastic player choice only if it's empty (prevents the
    # "player with nothing" bug) -- never overrides a value the user picked.
    # The quickfix no longer ships the skin settings file, so this is what
    # guarantees a valid default without reverting manual choices on update.
    _maybe_default_fentastic_player()

    # Arctic Fuse 3 ships its subtitle dialog layout in a separate
    # file (Dialog_DialogSubtitles.xml) referenced via a named
    # include. The generic skin header patcher above won't find
    # $INFO[Player.FileName] there because it's wrapped in a
    # <param> rather than a <control type="label">. Dedicated AF3
    # patcher handles that file -- skin-gated, no-op when AF3 isn't
    # installed.
    _maybe_patch_af3_dialog_subtitles()

    # Turn NOX's rating/score circle ON for posters by default (one-shot, only
    # while NOX is the active skin; a later manual change sticks).
    _maybe_default_nox_poster_rating()

    # If something armed a POV cycle (today: a repaired POV settings.xml, see
    # pov_steps), run it now (deferred, idle-only). No-op unless armed above.
    try:
        from resources.libs.host_repairs import pov_reload
        pov_reload.reload_if_patched()
    except Exception:
        pass

    # CONTAINED HERE, NOT IN THE LOOP. The pass re-raises a BaseException
    # from a step on purpose, so that _publish_repairs_state is not
    # reached and the pass never looks finished. That is right. What was
    # wrong is where it landed: nothing on this path catches it, so a
    # single misbehaving repair step took main() down with it -- and
    # everything BELOW this line is what actually puts Hebrew subtitles on
    # screen. SubsFilenamePublisher, the autoplay listener, the pool
    # drainer and the maintenance loop are not related to any repair, and
    # none of them ran for the rest of that session.
    #
    # HANDOFF records a patcher raising SystemExit as something that has
    # actually happened here, so this is not hypothetical. Both properties
    # are kept: the pass still does not publish, and the service still
    # starts.
    try:
        _run_build_startup_repairs()
    except BaseException as e:
        try:
            from resources.libs.host_repairs import kodi_utils
            kodi_utils.log(
                'the startup repair pass ended early ({0}: {1}); the '
                'subtitle service is starting anyway and the repairs are '
                'not recorded as done'.format(type(e).__name__, e),
                level='WARNING')
        except Exception:
            pass

    # Same idea for POV: cycle it (deferred, idle-only) if something armed a
    # cycle (today: a repaired POV settings.xml). No-op unless armed.
    #
    # ARMED HERE, AFTER THE BUILD REPAIRS, AND THAT POSITION IS THE POINT.
    # Arming raises a flag that pov_reload.wait_until_settled() blocks on, and
    # three of its four callers are steps INSIDE _run_build_startup_repairs --
    # run inline on this thread, each with a 30s budget that is not shared. So
    # arming first meant every one of them could spend its budget waiting for a
    # cycle that had not started, come back False, leave its work undone, and
    # cost the subtitle service half a minute apiece for the privilege. That was
    # survivable while the cycle waited only for the home window to appear; it
    # is not now that it waits for the home screen to SETTLE.
    #
    # Arming last also closes a gap that was always there: note_patched() calls
    # made by anything running after this line were simply never seen, because
    # nothing asks again.
    try:
        from resources.libs.host_repairs import pov_reload
        pov_reload.reload_if_patched()
    except Exception:
        pass

    # If malformed Umbrella/Coco settings were repaired on disk, reconstruct
    # their CAddon objects this session after the POV cycle has settled. The
    # worker touches enabled add-ons only and records every disable first.
    try:
        from resources.libs.host_repairs import source_settings_reload
        source_settings_reload.reload_if_repaired()
    except Exception:
        pass

    # One-shot per skin: enable the active skin's own OSD auto-close (4s) so the
    # player bars hide after a few idle seconds. Detected from the skin's XML,
    # not from a list of skin names -- Nox ships the same feature FENtastic does
    # and was missed by the old name check.
    _maybe_enable_osd_autoclose()

    # One-shot: enable POV Auto Play + Always-Resume so "Continue Watching" is
    # one click (no source dialog, resumes where you stopped). Marker-gated.
    _maybe_default_pov_autoplay()

    # One-shot fix: undo the 0.2.158 mistake that forced POV Auto Play on
    # (it skipped the source dialog even on first watch). Restores the dialog.
    _maybe_revert_pov_autoplay()

    # One-shot: undo our forced always-resume so "Play from start" really starts
    # from 0 (it was resuming to the stop point). Marker-gated.
    _maybe_revert_pov_always_resume()

    _start_service_mirror_keeper(monitor)


def _heartbeat(window, monitor, stop):
    """Keep the single-runner lock fresh while this script lives, so a second launch can tell a live runner from a dead one. Ends
    the moment `stop` is set (the lock is cleared right after it, so nothing may write it again)."""
    while not stop.is_set():
        try:
            window.setProperty(LOCK, str(time.monotonic()))
        except Exception:
            pass
        if monitor.abortRequested():
            return
        stop.wait(LOCK_REFRESH_SECONDS)


def main():
    if xbmc is None:
        return
    import xbmcgui
    window = xbmcgui.Window(10000)
    try:
        held = 0 <= time.monotonic() - float(window.getProperty(LOCK) or 'x') < LOCK_STALE_SECONDS
    except ValueError:
        held = False
    if held:
        return  # a runner started earlier in this Kodi session is still alive
    monitor = xbmc.Monitor()
    stop = threading.Event()
    window.setProperty(LOCK, str(time.monotonic()))
    beat = threading.Thread(target=_heartbeat, args=(window, monitor, stop), name='povil_runner_heartbeat', daemon=True)
    beat.start()
    update = UpdateWindow(_busy)
    hand_over = False
    try:
        # The Wizard setting playlist_timeout -> <playlisttimeout> in advancedsettings.xml (system/playlist_timeout.py). One look now,
        # then every idle tick: it also restores the value after a config pack replaced the file with the baked default.
        from resources.libs.host_repairs import kodi_utils
        playlist_timeout = PlaylistTimeoutSync(lambda: kodi_utils.get_setting(PLAYLIST_TIMEOUT_SETTING, ''))
        playlist_timeout.poll()
        _run_build_flow(monitor)
        # The service-mirror keeper (and the other helper threads) are daemons: stay alive until Kodi shuts down.
        # Meanwhile an install or update of any patched add-on (POV, Umbrella, Idan Plus, Arctic Fuse 3: Kodi replaces its
        # files and wipes the patches) is repaired within seconds of Kodi finishing unpacking it.
        watch = AddonUpdateWatch()
        # Slow source / stuck player notices (system/playback_watch.py): one lock-free question per tick, a thread only while a stream plays.
        playback = PlaybackWatch(stop, monitor)
        while not monitor.abortRequested():
            if monitor.waitForAbort(POLL_SECONDS):
                break
            watch.poll(monitor)
            playlist_timeout.poll()
            playback.poll()
            # The update window (provisioning/update_window.py): the only moment Kodi installs add-on updates. True = Kodi just
            # replaced the Wizard itself, and this runner (old code) must give way to a new instance.
            if update.poll(monitor):
                hand_over = True
                break
    finally:
        update.join(3)          # a window that is closing puts Kodi's update mode back
        stop.set()
        beat.join(2)
        try:
            window.clearProperty(LOCK)
        except Exception:
            pass
        thread_report.log_stragglers('the host-repair runner')
    if hand_over:
        # The lock is free: the new Wizard's runner (it may already have been refused once, while this one held the lock) starts
        # now and finishes the window: the config pack.
        xbmc.executebuiltin('RunScript(special://home/addons/{0}/host_repairs_service.py)'.format(CONFIG.ADDON_ID))
