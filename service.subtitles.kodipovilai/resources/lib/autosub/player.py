# MoranSubs by MoranTheKing - https://github.com/MoranTheKing/Kodi-POV-IL
# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
# Autosub player: the play event (AutoSubPlayer), the automatic pick and its application.

import threading
import time
try:
    import xbmc
except ImportError:
    xbmc = None
from resources.lib.autosub import embedded_retry, fast_lane, policy as autosub_policy
from resources.lib.autosub.policy import AI_ROW_TYPES, CHECKED_HEADINGS, EMBEDDED_MISS_LINES, LOADED_HEADINGS, SYNC_CHECK_END_TOAST_MS, SYNC_CHECK_START_TOAST_MS, ask_ai_translation, banner_name, banner_text, sync_heading, wait_for_sync_check, ai_when_no_hebrew


STATE = {'last_file': None, 'busy': False, 'player': None, 'snap_file': None,
         'active_file': '', 'run_id': 0}
_STATE_LOCK = threading.Lock()


def autosub_on_play():
    """Phase C auto-on-play: when the built-in engine is on, search and apply
    the best Hebrew subtitle automatically (replacing DarkSubs's autosub).
    Runs in its own thread so it never blocks Kodi's playback callback."""
    try:
        from resources.lib import pipeline
        from resources.lib.ai_translation import progress
        from resources.lib.ai_translation.proofread import gp_jobs
        from resources.lib.fetching.embedded import extraction
        from resources.lib.fetching import bridge
        from resources.lib.fetching.embedded import streams as embedded_streams
        from resources.lib.core import kodi, selection as core_selection, settings, video_context, link_codec
    except Exception:
        return
    try:
        if not settings.get_bool('use_builtin_engine', False):
            return
        if not settings.get_bool('engine_autosub', True):
            return
        if not settings.hebrew_subtitle_wanted():
            # Correct to skip here -- this is the AUTOMATIC on-play search, and
            # fetching Hebrew for someone who asked for English would be
            # presumptuous. But it used to return in total silence, which is
            # how "auto-subs stopped working" became unexplainable: nothing in
            # the log said why. Say it once per playback.
            kodi.log(
                'autosub: skipped -- Kodi\'s subtitle language preference does '
                'not name Hebrew. Add Hebrew under Settings > Player > '
                'Language > "languages to download subtitles for" to get '
                'automatic Hebrew subs.', level='INFO')
            return
    except Exception:
        return

    # Honor the one-shot 'skip_autosub' marker on Window(10000): set when the
    # item being played is already in the target language, so our auto-on-play
    # search must NOT run for it -- same guard as default.py::_handle_search. We
    # do NOT clear the prop here (the search-path guard clears it / it expires at
    # 90s), so both paths still see it fresh.
    try:
        import xbmcgui
        _sa = xbmcgui.Window(10000).getProperty('skip_autosub')
        if _sa and (time.time() - float(_sa)) < 90:
            return
    except Exception:
        pass

    # LIVE / IPTV playback (Idan Plus, PVR channels, live plugins) must never
    # trigger the Hebrew auto-search: there is no release to match and the
    # search overlay just gets in the way of channel zapping. Three guards:
    # a PVR/streaming-protocol path, a PVR channel name, and a per-addon
    # exclusion list (comma-separated plugin ids, configurable) matched
    # against both the playing plugin:// path and the window the playback
    # was started from. A fourth catches what these three miss -- an IPTV plugin
    # that resolves to a plain http:// URL -- by testing for zero duration once
    # the player has settled; it runs below, but BEFORE anything is drawn.
    # All guarded: on any doubt, autosub runs.
    try:
        _pf = (xbmc.Player().getPlayingFile() or '')
    except Exception:
        _pf = ''
    if _pf.startswith(('pvr://', 'udp://', 'rtp://', 'rtsp://')):
        return
    try:
        if (xbmc.getInfoLabel('VideoPlayer.ChannelName') or '').strip():
            return
    except Exception:
        pass
    try:
        # An EMPTY value is a deliberate user choice ("no exclusions") and is
        # respected; the default only applies when the setting can't be read.
        _raw = settings.get_setting('autosub_excluded_addons',
                                      'plugin.video.idanplus')
    except Exception:
        _raw = 'plugin.video.idanplus'
    _excluded = {x.strip().lower() for x in _raw.split(',') if x.strip()}
    if _excluded:
        _src_ids = set()
        # The ITEM's path, not only the playing file: a plugin that resolves
        # to a stream (Idan Plus does, live and VOD alike) leaves
        # getPlayingFile() on the plain https:// URL, and Container.PluginName
        # is empty when playback starts from a home widget, a favourite or a
        # JSON-RPC Player.Open -- so neither caught Kan, which then got the
        # search overlay and an AI-translation toast. Player.Filenameandpath
        # keeps the plugin:// path the item was started from.
        _paths = [_pf]
        for _label in ('Player.Filenameandpath', 'Player.FolderPath'):
            try:
                _paths.append(xbmc.getInfoLabel(_label) or '')
            except Exception:
                pass
        try:
            import urllib.parse as _up
            for _path in _paths:
                if _path.startswith('plugin://'):
                    _src_ids.add((_up.urlparse(_path).netloc or '').lower())
        except Exception:
            pass
        try:
            _src_ids.add((xbmc.getInfoLabel('Container.PluginName')
                          or '').strip().lower())
        except Exception:
            pass
        if _src_ids & _excluded:
            return

    # LIVE / IPTV before the busy flag is taken. This wait can run for
    # 13 seconds, and STATE['busy'] is a single global: holding it here
    # would make a live channel block autosub for whatever the user plays
    # NEXT -- onAVStarted fires once, so that item would lose autosub
    # silently and permanently. Review caught this. Nothing below needs
    # the flag, so the check runs outside it.
    # Zero duration == live. This used to run further down, AFTER the overlay
    # was already on screen, so an Idan Plus channel flashed
    # "MoranSubs — מחפש כתוביות עברית" and then silently gave up: the exact
    # field report of "the search was cancelled but the message still pops up".
    # The three guards above miss it because an IPTV plugin resolves to a plain
    # http:// URL, so the playing file is no longer a plugin:// path.
    #
    # Costs nothing on normal playback: getTotalTime() is already non-zero by
    # onAVStarted for a VOD file, so the loop exits on its first test and the
    # overlay still appears immediately.
    #
    # The grace period is 13s, not the 5s this loop used to have, and that is
    # deliberate. Sitting where it did -- below the overlay and below the
    # up-to-8s metadata wait -- a slow VOD effectively had ~13s of wall clock
    # to expose a duration before being judged live. Moving the check up
    # without widening it would have cut that to 5s and started silently
    # SKIPPING autosub on slow sources (debrid, 4K remux) to fix a cosmetic
    # flash: a bad trade, and one review caught.
    try:
        _pl_live = xbmc.Player()
        _dur_waited = 0.0
        while (_pl_live.isPlayingVideo()
               and _pl_live.getTotalTime() <= 0 and _dur_waited < 13.0):
            xbmc.sleep(250)
            _dur_waited += 0.25
        if _pl_live.isPlayingVideo() and _pl_live.getTotalTime() <= 0:
            return  # no duration after the grace period -> live stream
    except Exception:
        pass


    try:
        _playback_file = xbmc.Player().getPlayingFile() or ''
    except Exception:
        _playback_file = ''
    with _STATE_LOCK:
        # A previous film can spend minutes in Gemini retries. Its worker must
        # not make the next film silently miss its one onAVStarted event.
        if STATE['busy'] and STATE['active_file'] == _playback_file:
            return
        STATE['run_id'] += 1
        _run_id = STATE['run_id']
        STATE['active_file'] = _playback_file
        STATE['busy'] = True
    _eng_general = None
    _lane_stop = threading.Event()   # Step 8: ends the fast-lane worker (set when the run ends)
    _overlay_thread = [None]    # the top overlay's thread (_overlay_show)
    _run_t0 = time.time()       # what translate reports after this is this run's
    try:
        # Ownership starts as the selection token present when auto-on-play
        # began. Once autosub claims a candidate it advances to that exact
        # token/link/stream snapshot. Any manual pick changes the token and
        # permanently aborts this run instead of being overwritten by a later
        # fallback candidate.
        try:
            _initial_selection_token = (
                core_selection.get_subtitle_selection_token() or '')
        except Exception:
            _initial_selection_token = ''
        _run_owner = {'selection': None}

        def _autosub_owns_player():
            with _STATE_LOCK:
                if STATE['run_id'] != _run_id:
                    return False
            try:
                if _playback_file and (
                        xbmc.Player().getPlayingFile() or '') != _playback_file:
                    return False
            except Exception:
                return False
            owned = _run_owner.get('selection')
            try:
                if owned:
                    return bool(core_selection.subtitle_selection_matches(
                        owned.get('token') or '',
                        owned.get('link_hash') or '',
                        owned.get('stream_hash') or ''))
                return ((core_selection.get_subtitle_selection_token() or '')
                        == _run_owner.get('token', _initial_selection_token))
            except Exception:
                return False

        def _claim_candidate(candidate_link):
            if not _autosub_owns_player():
                return {}
            try:
                core_selection.set_current_subtitle(candidate_link)
                claimed = core_selection.current_subtitle_selection(
                    expected_link=candidate_link)
                if not core_selection.subtitle_selection_matches(
                        claimed.get('token') or '',
                        claimed.get('link_hash') or '',
                        claimed.get('stream_hash') or ''):
                    return {}
                _run_owner['selection'] = dict(claimed)
                return claimed
            except Exception:
                return {}

        # Show the DarkSubs-style top overlay (with live per-source counts the
        # engine fills into general.show_msg as it searches), so the user sees
        # the same "loading subtitles" screen from the start of the search --
        # not after the metadata wait below.
        try:
            bridge.ensure_engine_settings()
            from resources.lib.fetching import provider_adapter
            _eng_general = provider_adapter.load_general()
            _eng_general.break_all = False
            _eng_general.with_dp = False
            _eng_general.show_msg = kodi.DIALOG_TITLE + ' — מחפש כתוביות עברית'
            _overlay_thread[0] = threading.Thread(
                target=_eng_general.show_results, args=(False,), daemon=True)
            _overlay_thread[0].start()
        except Exception:
            _eng_general = None

        def _overlay_show(msg):
            """Put msg in the top overlay, opening it again when it closed.
            The engine's search ends the overlay it shares with this run
            ('END' in subs_engine_bridge._search_inner), so every line
            written after the search -- "בודק סנכרון", "כתובית מסונכרנת",
            "לא נמצאה כתובית עברית" -- went nowhere (QA Kodi, 17 Nov 2026,
            screenshots: the overlay gone 2-4 s after the start, the 'checking'
            line never on screen). A background search can also write its own
            progress into it: _overlay_keep() puts the line back."""
            if _eng_general is None or not _autosub_owns_player():
                return False
            try:
                t = _overlay_thread[0]
                if (t is not None and t.is_alive()
                        and getattr(_eng_general, 'show_msg', '') == 'END'):
                    t.join(1.0)         # let a closing overlay finish closing
                _eng_general.show_msg = msg
                t = _overlay_thread[0]
                if t is None or not t.is_alive():
                    _eng_general.break_all = False
                    _eng_general.with_dp = False
                    t = threading.Thread(target=_eng_general.show_results,
                                         args=(False,), daemon=True)
                    _overlay_thread[0] = t
                    t.start()
                return True
            except Exception:
                return False

        def _overlay_keep(msg):
            # the line again when a search closed the overlay ('END') or
            # wrote its own progress into it; an overlay that closed on its
            # own (its two-minute limit, the end of playback) stays closed
            try:
                if getattr(_eng_general, 'show_msg', None) != msg:
                    _overlay_show(msg)
            except Exception:
                pass

        # While auto-on-play drives, success/progress toasts from resolve() are
        # suppressed -- the top overlay shows status instead (exactly like
        # DarkSubs, which never toasts during autosub).
        try:
            progress.set_quiet(True)
        except Exception:
            pass

        def _announce_retry():
            # a corner toast, not the overlay: the wait can last a minute and a half
            try:
                if _eng_general is not None:
                    _eng_general.show_msg = 'END'
            except Exception:
                pass
            kodi.log('autosub: the embedded subtitle\'s index did not answer -- '
                     'reading it once more when the film plays steadily')
            kodi.notify(kodi.localised(32761), sound=False)

        def _final_overlay(msg, hold=5.0):
            """Show a final status line in the top overlay for ~hold seconds
            (DarkSubs shows its 'כתובית מוכנה' / 'אין כתוביות' line for ~5s
            before the overlay closes). No-op if the overlay isn't up."""
            if not _overlay_show(msg):
                return
            waited = 0.0
            while waited < hold:
                if not _autosub_owns_player():
                    break
                try:
                    if not xbmc.Player().isPlayingVideo():
                        break
                except Exception:
                    break
                xbmc.sleep(200)
                waited += 0.2
                if waited < hold:
                    _overlay_keep(msg)

        # Right after onAVStarted the player metadata (imdb/title) often
        # isn't populated yet -- poll briefly until it is (mirrors how
        # DarkSubs waits for the video before searching).
        info = {}
        for _ in range(40):  # up to ~8s
            if not _autosub_owns_player():
                return
            info = video_context.current_video_info()
            have_id = (info.get('imdb_id') or info.get('tmdb_id')
                       or info.get('title'))
            # Also wait for the release name to settle: on an auto-advance to
            # the next episode the metadata transitions a moment after play,
            # and the sync-% is computed from the release name -- searching
            # (and caching) before it's ready yields 0% matches. Once we have
            # both an id/title AND a release name, proceed.
            try:
                have_release = bridge.release_ready(info)
            except Exception:
                have_release = True
            if have_id and have_release:
                break
            try:
                if not xbmc.Player().isPlayingVideo():
                    return
            except Exception:
                pass
            xbmc.sleep(200)

        f = info.get('filepath') or info.get('title') or ''
        if not _autosub_owns_player():
            return
        if not (info.get('imdb_id') or info.get('tmdb_id')
                or info.get('title')):
            return
        # onAVStarted can fire more than once for the same file. Claim only a
        # usable metadata snapshot, atomically with the playback generation.
        with _STATE_LOCK:
            if STATE['run_id'] != _run_id:
                return
            if f and f == STATE['last_file']:
                return
            STATE['last_file'] = f

        # Deferred live-stream check: a genuinely live stream (IPTV channel
        # played over plain http, so the protocol/plugin guards above can't
        # see it) reports NO total duration; VOD always has one. Duration can
        # lag a moment at start even for VOD, so give it a bounded grace
        # period before concluding "live". Fail-open: any doubt -> autosub.
        # Embedded Hebrew is the best, perfectly-synced subtitle -- apply it
        # FIRST whenever the file has one. The demuxer often hasn't exposed the
        # embedded streams yet this early after play, so poll while the stream
        # list is still empty (then check once for a 'heb' track). Matches how
        # DarkSubs waits for the stream list before deciding.
        try:
            _pl = xbmc.Player()
            _heb_idx = None
            _streams = []
            for _ in range(80):  # up to ~8s, but only while streams aren't listed yet
                if not _autosub_owns_player():
                    return
                try:
                    _streams = _pl.getAvailableSubtitleStreams() or []
                except Exception:
                    _streams = []
                if _streams:
                    _heb_idx = next(
                        (i for i, n in enumerate(_streams)
                         if (n or '').strip().lower() == 'heb'), None)
                    break  # streams listed -- decided (heb or not)
                if not _pl.isPlayingVideo():
                    break
                xbmc.sleep(100)
            # Snapshot these PLAY-START streams as the embedded baseline. This is
            # the only moment we're sure no external sub (incl. one WE load
            # below) is present, so the picker can later tell embedded from
            # external and never mistake an AI translation for "embedded Hebrew".
            try:
                # This poll has run to completion. Seal even an empty result
                # before we append an external subtitle, otherwise the parallel
                # snapshot poller can mistake our own file for an embedded one.
                embedded_streams.note_playback_streams(
                    info, _streams, final=True)
            except Exception:
                pass
            if _heb_idx is not None:
                try:
                    import json as _json
                    import urllib.parse as _up
                    _elink = _up.quote(_json.dumps(
                        {'type': 'engine', 'embedded': True,
                         'stream_index': _heb_idx}, ensure_ascii=False))
                except Exception:
                    _elink = ''
                _selection = _claim_candidate(_elink) if _elink else {}
                if not _selection or not _autosub_owns_player():
                    return
                # Bare calls, deliberately: a Player-API failure raises into the
                # except below, which skips the overlay and the return, so
                # execution falls through to the real subtitle search. Routing
                # these through something that swallows its own exceptions and
                # returns a bool would announce a subtitle that is not on
                # screen and lose that recovery -- unless the caller checks the
                # bool, which is a second thing to get right for no gain.
                _pl.setSubtitleStream(_heb_idx)
                _pl.showSubtitles(True)
                try:
                    if not _autosub_owns_player():
                        return
                    core_selection.set_subtitle_sync_status(
                        'confirmed', source='embedded',
                        selection_token=_selection.get('token') or '',
                        link_hash=_selection.get('link_hash') or '',
                        stream_hash=_selection.get('stream_hash') or '')
                except Exception:
                    pass
                _final_overlay('[COLOR lightblue]הופעל תרגום מובנה בעברית[/COLOR]')
                return  # embedded Hebrew applied -- it's the best, we're done
        except Exception:
            pass

        # Non-modal search (the overlay above is the progress). list_candidates
        # returns everything in priority order; the first 'he' row is the best
        # Hebrew (embedded > human > pool > MT).
        # ---- Step 8: the fast lane + the minimum match number ---------------------------------------
        # autosub_min_match_pct (0 = off) keeps every automatic pick at or above that match number.
        # The fast lane applies a Ktuvit / Wizdom subtitle at max(90, that number) the moment the
        # provider answers (see autosub/fast_lane.py); it uses the same claim -> resolve -> apply as
        # the loop below, and the delivery gate still checks its timing in the background.
        _min_pct = autosub_policy.min_match_pct(settings)
        _fast = {'entry': None, 'selection': None, 'link': '', 'name': '', 'cache': False}
        _first_applied = []      # seconds from the start of this run to the first subtitle on screen
        _lane = None
        _lane_thread = None
        _on_provider = None

        def _note_first_applied(how, name):
            if not _first_applied:
                _first_applied.append(time.time() - _run_t0)
                kodi.log('autosub: first subtitle applied after %.1fs (%s: %s)' % (
                    _first_applied[0], how, name or '?'))

        try:
            if autosub_policy.fast_apply_enabled(settings):
                _expected = set(n for n in autosub_policy.FAST_SOURCES
                                if settings.get_bool(n, True))
                if _expected:
                    _lane = fast_lane.FastLane(
                        autosub_policy.fast_threshold(_min_pct), _expected, info,
                        video_context.release_name(info, 'scored') or '')
        except Exception as e:
            _lane = None
            kodi.log('autosub: fast lane unavailable: %r' % (e,), level='WARNING')

        if _lane is not None:
            def _apply_fast(entry):
                link = entry['row'].get('link') or ''
                if not _autosub_owns_player():
                    return False
                sel = _claim_candidate(link)
                if not sel:
                    return False
                try:
                    path = pipeline.resolve(link, info, selection=sel)
                except Exception:
                    path = None
                if not _autosub_owns_player():
                    return False
                if not (path and core_selection.subtitle_selection_matches(
                        sel.get('token') or '', sel.get('link_hash') or '',
                        sel.get('stream_hash') or '')):
                    return False
                if not core_selection.apply_subtitle_file(path, selection=sel):
                    return False
                name = banner_name(entry['payload'], entry['row'])
                try:
                    from_cache = bool(bridge.LAST_DOWNLOAD_FROM_CACHE)
                except Exception:
                    from_cache = False
                _fast.update(entry=entry, selection=sel, link=link, name=name,
                             cache=from_cache)
                _note_first_applied('fast lane', '%s %s%% %s' % (
                    entry['provider'], entry['pct'], name))
                _overlay_show(banner_text('כתובית נטענה', name, entry['pct'], from_cache))
                return True

            def _lane_worker():
                try:
                    fast_lane.run(
                        _lane, _apply_fast, time.monotonic, _lane_stop.wait,
                        lambda: _lane_stop.is_set() or not _autosub_owns_player())
                except Exception as e:
                    kodi.log('autosub: fast lane worker failed: %r' % (e,),
                             level='WARNING')

            def _lane_hook(name, rows):
                _lane.offer(name, rows, time.monotonic())

            _on_provider = _lane_hook

            _lane_thread = threading.Thread(target=_lane_worker, daemon=True)
            _lane_thread.start()

        cands = pipeline.search(info, modal_progress=False,
                                on_provider=_on_provider)
        if _lane is not None:
            # the search is over: let a subtitle that is being applied finish, then stop the worker
            _lane.end_search()
            _lane_thread.join(30)
            _lane_stop.set()
        if not _autosub_owns_player():
            return
        # (list_candidates already queued every human Ktuvit release for the
        # background harvest; the service drainer downloads + uploads them
        # gently over time. Nothing to do here.)
        try:
            from resources.lib.sync import candidates
            from resources.lib.sync.probes import bundle
            # Begin the exact-file cue read only for a genuinely uncertain
            # multi-human choice.  It runs alongside the normal first subtitle
            # download; the deep verifier reuses the same read if it is still
            # in flight.  The initial application never waits for this thread.
            # Its own guard: a prefetch problem must never cost the ranking or
            # the alternatives below.
            try:
                bundle.prefetch_autosub_reference(info, cands)
            except Exception:
                pass
            cands = candidates.rank_ready_candidates(info, cands)
            _human_fallbacks = candidates.diverse_human_alternatives(
                cands, info=info)
        except Exception:
            _human_fallbacks = []
        # Try the ready Hebrew candidates in priority order until one actually
        # downloads. If a source fails (e.g. Ktuvit rate-limited / "refused"),
        # skip the rest from that SAME source (they fail identically) and move
        # straight on to the next source -- OpenSubtitles / pool / Wizdom.
        he_list = [c for c in cands if c.get('language') == 'he']
        # 0.3.74: outside 'auto' every AI translation waits for the user --
        # one question a video, asked when the first one is reached
        _have_key = bool((settings.get_setting('api_key', '') or '').strip())
        _mode = (settings.get_setting('translation_mode', 'ai') or 'ai')
        _ai_ok = _mode != 'none'
        # Google Translate needs no key; Gemini has nothing to translate with without one
        _can_translate = _ai_ok and (_have_key or _mode == 'google')
        _by = 'Google Translate' if _mode == 'google' else 'AI'
        _when = ai_when_no_hebrew(settings)
        _ai_offered = False      # an AI translation the user can pick instead
        _ai_answer = []          # the user's answer, once asked

        def _is_ai_row(row):
            try:
                return (link_codec.decode_link(row.get('link') or '')
                        or {}).get('type') in AI_ROW_TYPES
            except Exception:
                return False

        def _ai_allowed():
            if _when == 'auto':
                return True
            if _when == 'manual' or not _can_translate:
                return False
            if not _ai_answer:
                if _eng_general is not None:
                    try:
                        _eng_general.show_msg = (
                            '[COLOR lightblue]אין כתובית עברית — לתרגם?[/COLOR]')
                    except Exception:
                        pass
                _ai_answer.append(ask_ai_translation(google=_mode == 'google'))
                if (_ai_answer[0] and _eng_general is not None
                        and _autosub_owns_player()):
                    try:
                        _eng_general.show_msg = (
                            '[COLOR lightblue]מתרגם ב-%s[/COLOR]' % _by)
                    except Exception:
                        pass
            return _ai_answer[0]

        if _when != 'auto':
            # every real Hebrew subtitle is tried before any translation
            he_list = ([c for c in he_list if not _is_ai_row(c)]
                       + [c for c in he_list if _is_ai_row(c)])
        applied = False
        chosen_link = None
        chosen_name = ''
        chosen_pct = None
        chosen_from_cache = False
        # a source whose subtitle the fast lane already failed to apply is not tried again
        failed_sources = set(_lane.failed) if _lane is not None else set()
        _emb_tried = None        # the video's own subtitle, picked and not applied
        _min_skipped = 0
        if _min_pct:
            he_list, _min_skipped = autosub_policy.filter_min(he_list, _min_pct)
            if _min_skipped:
                kodi.log('autosub: %d candidate(s) below the minimum match of %d%% '
                         'skipped' % (_min_skipped, _min_pct))
        _swap_row = None
        if _fast['link']:
            # A fast-lane subtitle is on screen. Replace it only by a strictly better human Hebrew
            # row (at most once), never after the viewer opened the chooser and never over a timing
            # verdict SubSync proved; otherwise it stays and the loop below has nothing to do.
            try:
                import xbmcgui as _gui
                _chooser_open = bool(_gui.Window(10000).getProperty('MoranSubsChooserOpen'))
            except Exception:
                _chooser_open = False
            _why_not = autosub_policy.swap_blocked(
                core_selection.get_subtitle_sync_status(_fast['link']), _chooser_open)
            if not _why_not and _autosub_owns_player():
                _swap_row = autosub_policy.swap_choice(
                    _fast['entry']['payload'], _fast['entry']['pct'], he_list, info,
                    video_context.release_name(info, 'scored') or '', _min_pct)
            if _swap_row is None:
                kodi.log('autosub: the fast-lane subtitle stays%s' % (
                    ' (%s)' % _why_not if _why_not else ''))
                he_list = []
                applied = True
                chosen_link = _fast['link']
                chosen_name = _fast['name']
                chosen_pct = _fast['entry']['pct']
                chosen_from_cache = _fast['cache']
                selection = _fast['selection']
            else:
                kodi.log('autosub: a better match arrived, swapping the fast-lane subtitle for %r'
                         % ((link_codec.decode_link(_swap_row.get('link') or '') or {}).get('filename'),))
                he_list = [_swap_row]
        for c in he_list[:12]:
            link2 = c.get('link') or ''
            try:
                pl = link_codec.decode_link(link2) or {}
            except Exception:
                pl = {}
            src = pl.get('source')
            if src and src in failed_sources:
                continue  # this source already failed -- don't waste time on it
            if pl.get('type') == 'embedded_sync':
                # "עברית מסונכרנת למובנה" is a CHOICE, never automatic. It
                # delivers a different translation from the one inside the file,
                # which is the whole reason it is offered as a row rather than
                # applied for you -- and resolving it costs a 45s alignment that
                # reads the debrid token, where auto-on-play is supposed to be
                # immediate.
                #
                # It is reachable from here, which is not obvious: the fast path
                # above only matches a stream labelled exactly 'heb', while
                # embedded_candidates() normalises 'Hebrew'/'HE'/'iw' too. So a
                # file whose Hebrew track is spelled any other way falls through
                # to this loop, and the row sorts to the FRONT of he_list --
                # first pick, by default, on an ordinary install.
                continue
            if _when != 'auto' and pl.get('type') in AI_ROW_TYPES:
                _ai_offered = True
                if not _autosub_owns_player():
                    return
                _allowed = _ai_allowed()
                if not _autosub_owns_player():
                    return
                if not _allowed:
                    continue
            is_embedded = (pl.get('type') == 'engine' and pl.get('embedded'))
            if not _autosub_owns_player():
                return
            try:
                # Associate foreground/background SubSync state with this
                # candidate before resolve() can enqueue its service job.
                selection = _claim_candidate(link2)
                if not selection:
                    return
                path = pipeline.resolve(
                    link2, info, selection=selection,
                    fallback_links=[link for link in _human_fallbacks
                                    if link != link2])
            except Exception:
                path = None
            if not _autosub_owns_player():
                return
            if pl.get('type') == 'embedded_ai' and _emb_tried is None:
                _emb_tried = c
            if is_embedded:
                # resolve() switched the embedded stream and returns None -- that
                # IS success for an embedded pick.
                status = core_selection.get_subtitle_sync_status(link2)
                if (status.get('state') == 'confirmed'
                        and core_selection.subtitle_selection_matches(
                            selection.get('token') or '',
                            selection.get('link_hash') or '',
                            selection.get('stream_hash') or '')):
                    applied = True
                    chosen_link = link2
                    chosen_name = 'תרגום מובנה בעברית'
                    chosen_pct = None
                    break
            if (path and core_selection.subtitle_selection_matches(
                    selection.get('token') or '',
                    selection.get('link_hash') or '',
                    selection.get('stream_hash') or '')):
                try:
                    if not core_selection.apply_subtitle_file(
                            path, selection=selection):
                        if not _autosub_owns_player():
                            return
                        continue
                    applied = True
                    chosen_link = link2
                    # Full subtitle name + cache note for the overlay status,
                    # exactly like DarkSubs's "כתובית מוכנה\n{name}".
                    chosen_name = banner_name(pl, c)
                    chosen_pct = c.get('pct')
                    try:
                        if pl.get('type') == 'engine':
                            chosen_from_cache = bool(
                                bridge.LAST_DOWNLOAD_FROM_CACHE)
                    except Exception:
                        chosen_from_cache = False
                    break
                except Exception:
                    pass
            if src:
                failed_sources.add(src)

        if _fast['link'] and _swap_row is not None and not applied:
            # the swap failed: the fast-lane file is still what the player shows
            _again = _claim_candidate(_fast['link'])
            kodi.log('autosub: the swap failed, the fast-lane subtitle stays')
            applied = True
            chosen_link = _fast['link']
            chosen_name = _fast['name']
            chosen_pct = _fast['entry']['pct']
            chosen_from_cache = _fast['cache']
            selection = _again or _fast['selection']
        if applied and not _first_applied:
            _note_first_applied('full list', '%s%% %s' % (
                next((c.get('pct') for c in cands if c.get('link') == chosen_link), '?'),
                chosen_name))

        # No Hebrew anywhere -- not embedded, not human, not the community pool,
        # not machine-translated. ONLY in that case, auto-translate the best
        # foreign sub (the highest-match English, which list_candidates already
        # orders first) to Hebrew on play, exactly like DarkSubs's auto_translate.
        # Gated so we NEVER spend quota when a ready Hebrew sub exists:
        #   * there is a translator: Gemini with a connected API key, or Google
        #     Translate, which needs none, and
        #   * the user hasn't opted out of translation (translation_mode != 'none').
        # (The legacy engine_force_translate toggle still forces it if set.)
        # 0.3.74: outside 'auto' the user's answer decides (asked once)
        if _when == 'auto':
            _auto_ai = _can_translate or settings.get_bool(
                'engine_force_translate', False)
        else:
            _auto_ai = False
            _eng_ai = False
            if not applied:
                for c in cands:
                    try:
                        p2 = link_codec.decode_link(c.get('link') or '')
                    except Exception:
                        p2 = None
                    if (p2 and p2.get('type') == 'engine_ai'
                            and autosub_policy.passes_min(c, _min_pct)):
                        _eng_ai = True
                        break
            if _eng_ai:
                _ai_offered = True
                if not _autosub_owns_player():
                    return
                _auto_ai = _ai_allowed()
                if not _autosub_owns_player():
                    return
        if not applied and _auto_ai:
            for c in cands:
                try:
                    p2 = link_codec.decode_link(c.get('link') or '')
                except Exception:
                    p2 = None
                if p2 and p2.get('type') == 'engine_ai':
                    if not autosub_policy.passes_min(c, _min_pct):
                        _min_skipped += 1
                        continue
                    if _eng_general is not None:
                        try:
                            _eng_general.show_msg = (
                                '[COLOR lightblue]אין עברית — מתרגם ב-%s[/COLOR]' % _by)
                        except Exception:
                            pass
                    try:
                        ai_link = c.get('link') or ''
                        selection = _claim_candidate(ai_link)
                        if not selection:
                            return
                        path = pipeline.resolve(
                            ai_link, info, selection=selection)
                    except Exception:
                        path = None
                    if not _autosub_owns_player():
                        return
                    if (path and core_selection.subtitle_selection_matches(
                            selection.get('token') or '',
                            selection.get('link_hash') or '',
                            selection.get('stream_hash') or '')):
                        try:
                            if not core_selection.apply_subtitle_file(
                                    path, selection=selection):
                                if not _autosub_owns_player():
                                    return
                                continue
                            applied = True
                            chosen_link = c.get('link')
                        except Exception:
                            pass
                    break

        # The video's own subtitle was the pick, its index did not answer (the
        # player was still filling its buffer) and nothing else could be
        # translated: read it once more when the film plays steadily.
        if not applied and _emb_tried and _autosub_owns_player():
            _link = _emb_tried.get('link') or ''
            if (extraction.embedded_miss_since(_run_t0, _playback_file) == 'index_unread'
                    and embedded_retry.wait_until_steady(
                        _autosub_owns_player, on_start=_announce_retry)):
                selection = _claim_candidate(_link)
                if not selection:
                    return
                try:
                    path = pipeline.resolve(_link, info, selection=selection)
                except Exception:
                    path = None
                if not _autosub_owns_player():
                    return
                try:
                    applied = bool(path and core_selection.apply_subtitle_file(
                        path, selection=selection))
                except Exception:
                    applied = False
                if applied:
                    chosen_link = _link
                    chosen_name = banner_name(link_codec.decode_link(_link) or {}, _emb_tried)
                kodi.log('autosub: the second read of the embedded subtitle %s'
                         % ('worked' if applied else 'gave nothing'))

        if not applied:
            if not _autosub_owns_player():
                return
            try:
                core_selection.set_current_subtitle('')
                # Still this run's player, now with no subtitle: the claim of
                # the candidate that failed no longer matches the cleared
                # selection, so without this every line below went nowhere.
                _run_owner['selection'] = None
                _run_owner['token'] = (
                    core_selection.get_subtitle_selection_token() or '')
            except Exception:
                pass
            try:
                _miss = extraction.embedded_miss_since(_run_t0, _playback_file)
            except Exception:
                _miss = None
            if _miss is not None:
                # the video's own subtitle was the pick and gave nothing
                _final_overlay('[COLOR red]לא נמצאה כתובית עברית[/COLOR]\n'
                               '[COLOR lightblue]' + EMBEDDED_MISS_LINES.get(
                                   _miss, EMBEDDED_MISS_LINES['']) + '[/COLOR]',
                               hold=7.0)
            elif _min_skipped:
                _final_overlay('[COLOR red]לא נמצאה כתובית עברית[/COLOR]\n'
                               '[COLOR lightblue]אף כתובית לא הגיעה להתאמה המינימלית '
                               '(%d) · אפשר לשנות בהגדרות[/COLOR]' % _min_pct, hold=6.0)
            elif (_ai_offered and _when != 'auto' and _can_translate
                    and _ai_answer[:1] != [True]):
                # left to the user: say where the translation is
                _final_overlay('[COLOR red]לא נמצאה כתובית עברית[/COLOR]\n'
                               '[COLOR lightblue]תרגום %s זמין ברשימת הכתוביות[/COLOR]' % _by,
                               hold=5.0)
            else:
                _final_overlay('[COLOR red]לא נמצאה כתובית עברית[/COLOR]', hold=4.0)
            return
        # The winning candidate was already claimed before resolve. Rewriting
        # it here would let an old autosub run steal ownership back from a
        # manual pick that happened during delivery.
        if not _autosub_owns_player():
            return
        # A pooled AI translation, or the one it just made: its gender
        # proofread in a job of its own (proofread_later picks what qualifies;
        # `selection` is the applied candidate's claim).
        try:
            gp_jobs.proofread_later(chosen_link, selection)
        except Exception:
            pass
        # DarkSubs-style final status in the top overlay (full subtitle name,
        # + cache note when it came straight from the Cached_subs folder),
        # instead of a success toast.
        # This first delivery can be provisional while exact-cut timing is
        # checked in the background. Never call it "ready" or "synced" before
        # the current selection actually has that verdict; the later worker
        # may still replace it with a proven alternative.
        try:
            _sync_record = core_selection.get_subtitle_sync_status(chosen_link) or {}
        except Exception:
            _sync_record = {}
        _sync_state = _sync_record.get('state')
        def _status_line(heading):
            # the heading, the subtitle's name (a cache hit shows it like a fresh download), and one line with the
            # match percentage and the cache note (autosub/policy.banner_text)
            return banner_text(heading, chosen_name, chosen_pct, chosen_from_cache)

        if _sync_state != 'checking' or _eng_general is None:
            # the subtitle is on screen and its timing needs no check: a
            # two-second note, not the usual five
            _final_overlay(_status_line(
                sync_heading(LOADED_HEADINGS, _sync_record)), hold=2.0)
            return
        # The check is still running, and a subtitle made for another cut can
        # be seconds off until its fix arrives.  The top overlay used to stay
        # over the picture until the check ended (17-25 s measured); now the
        # overlay is closed and the check is announced with two corner toasts:
        # one when it starts and one with the result.  A "fixed" result already
        # has SubSync's own toast (with the offset), so it gets no second one.
        if not _autosub_owns_player():
            return          # a stale run never toasts for the next film
        try:
            _eng_general.show_msg = 'END'
        except Exception:
            pass
        kodi.notify('בודק איכות סנכרון...',
                    time_ms=SYNC_CHECK_START_TOAST_MS, sound=False)

        def _check_state():
            try:
                return (core_selection.get_subtitle_sync_status(chosen_link)
                        or {}).get('state') or ''
            except Exception:
                return ''

        def _check_is_ours():
            try:
                return bool(_autosub_owns_player()
                            and xbmc.Player().isPlayingVideo())
            except Exception:
                return False

        def _sleep_step(seconds):
            xbmc.sleep(int(seconds * 1000))

        _end_state, _waited = wait_for_sync_check(
            _check_state, _check_is_ours, _sleep_step)
        try:
            kodi.log('autosub: timing check %s after %.1fs' % (
                ('ended ' + _end_state) if _end_state
                else 'left to another pick or a stop' if _end_state is None
                else 'not followed further',
                _waited))
        except Exception:
            pass
        if _end_state == 'fixed':
            return          # SubSync's own toast carries the result
        if _end_state:
            try:
                _sync_record = core_selection.get_subtitle_sync_status(chosen_link) or {}
            except Exception:
                _sync_record = {}
            kodi.notify(sync_heading(CHECKED_HEADINGS, dict(_sync_record, state=_end_state)),
                        time_ms=SYNC_CHECK_END_TOAST_MS, sound=False)
    except Exception as e:
        try:
            kodi.log('autosub_on_play failed: {0}'.format(e),
                           level='WARNING')
        except Exception:
            pass
    finally:
        _lane_stop.set()
        with _STATE_LOCK:
            _still_active = STATE['run_id'] == _run_id
            if _still_active:
                STATE['busy'] = False
                STATE['active_file'] = ''
        if _still_active:
            try:
                progress.set_quiet(False)
            except Exception:
                pass
        # A stale film must never close the next film's overlay.
        if _still_active and _eng_general is not None:
            try:
                _eng_general.show_msg = 'END'
            except Exception:
                pass


def snapshot_on_play():
    """Record the file's subtitle streams at play start. NOTHING ELSE.

    This is the only producer of the play-start snapshot that
    subs_engine_bridge.embedded_candidates() needs, and the picker shows NO
    embedded row without it -- neither "[מובנה] XX" nor
    "תרגום מובנה → עברית (AI)". It used to live inside autosub_on_play, behind
    that function's engine_autosub / hebrew_subtitle_wanted / skip_autosub /
    live-stream guards, so a user who turned OFF "auto-search and apply Hebrew
    on play" silently lost every embedded row as well -- two features that have
    nothing to do with each other (field report: a user disabled autosub to stop
    a duplicate extraction and the embedded AI rows disappeared with it).

    Snapshotting is cheap and side-effect-free for playback: it polls Kodi's own
    stream list and stores it on a window property. It must therefore run
    whenever the engine is on, independent of the autosub setting.

    Kept SEPARATE from autosub_on_play rather than hoisted out of it, so the
    autosub path is untouched. note_playback_streams() is idempotent per file,
    so when both run whichever arrives first wins and the other returns.
    """
    if xbmc is None:
        return
    try:
        from resources.lib.fetching.embedded import streams as embedded_streams
        from resources.lib.core import settings, video_context
        if not settings.get_bool('use_builtin_engine', False):
            return          # embedded_candidates() is inert anyway
    except Exception:
        return
    try:
        player = xbmc.Player()
        # Kodi can fire onAVStarted more than once for one file, and each firing
        # would otherwise spawn another poller that may live for 30s. Skip when
        # this file ALREADY has a real snapshot -- deliberately keyed on the
        # snapshot rather than on "have we run before", so a previous attempt
        # that captured nothing (demuxer still catching up) is retried instead
        # of being locked out. Same rule as note_playback_streams: only a
        # non-empty capture counts as done.
        if embedded_streams.have_playback_snapshot():
            return
        # Live/PVR has no embedded subtitle picking to do; skip the poll.
        try:
            if (player.getPlayingFile() or '').startswith(
                    ('pvr://', 'udp://', 'rtp://', 'rtsp://')):
                return
        except Exception:
            pass
        # The demuxer often has not exposed the streams this early, so poll
        # while the list is still empty. Longer than autosub_on_play's own 8s
        # wait ON PURPOSE: with autosub off this is the ONLY writer, and it
        # starts at t=0 with no preamble, whereas autosub does not begin its
        # poll until after its metadata and live-duration waits. Giving up at 8s
        # would leave a slow-to-enumerate file (4K remux over debrid) with no
        # embedded rows at all. The poll itself is a local call and exits the
        # moment streams appear or playback stops, so the ceiling costs nothing
        # on a normal file.
        streams = []
        for _ in range(300):           # up to ~30s
            try:
                streams = player.getAvailableSubtitleStreams() or []
            except Exception:
                streams = []
            if streams:
                break
            if not player.isPlayingVideo():
                return
            xbmc.sleep(100)
        # Pass the real info dict: note_playback_streams reads ids off it to
        # flag a built-in Hebrew track for the community pool, and its
        # embedded-report diagnostic reads several fields. Falling back to {}
        # (never None) keeps the .get() calls in there safe.
        try:
            info = video_context.current_video_info() or {}
        except Exception:
            info = {}
        embedded_streams.note_playback_streams(info, streams, final=True)
    except Exception as e:
        try:
            from resources.lib.core import kodi, settings, video_context
            kodi.log('snapshot_on_play failed: {0}'.format(e),
                           level='DEBUG')
        except Exception:
            pass


def playback_over():
    """A playback ended and nothing plays after it: forget the file, so that
    playing it again is a new viewing and gets its automatic subtitle.

    STATE['last_file'] is there because onAVStarted can fire more than once
    for one playback; it was never cleared, so a file played twice in a row
    -- stopped and started again, or picked again from the list -- got no
    automatic subtitle the second time, and nothing in the log said why
    (QA Kodi, 16 Nov 2026: a file with only an embedded English track had its
    Hebrew on screen 10 s after the first start and nothing at all after the
    second). Not when another file is already playing: that playback's own
    run has set last_file, and clearing it would let a repeated onAVStarted
    search again over a subtitle the viewer chose. Never raises."""
    try:
        if xbmc.Player().isPlaying():
            return False
    except Exception:
        return False
    with _STATE_LOCK:
        STATE['last_file'] = None
    return True


if xbmc is not None:
    class AutoSubPlayer(xbmc.Player):
        def onAVStarted(self):
            # Always snapshot; auto-search only when the user asked for it.
            try:
                threading.Thread(target=snapshot_on_play, daemon=True).start()
            except Exception:
                pass
            try:
                from resources.lib.core import settings
                if not settings.get_bool('engine_autosub', True):
                    return
            except Exception:
                pass
            try:
                threading.Thread(target=autosub_on_play, daemon=True).start()
            except Exception:
                pass
        def onPlayBackStopped(self):
            playback_over()

        def onPlayBackEnded(self):
            playback_over()

        def onPlayBackError(self):
            playback_over()


def start_if_enabled():
    """Register the play-start Player listener whenever the built-in engine is
    on. The listener always snapshots the embedded streams (so the picker can
    offer embedded + embedded-AI rows) and additionally runs the Hebrew
    auto-search when `engine_autosub` is on -- that setting gates the SEARCH,
    not the snapshot. The service's existing prune loop keeps the process alive,
    so the Player callbacks fire; we just hold a reference."""
    if xbmc is None:
        return
    try:
        from resources.lib.core import settings
        if not settings.get_bool('use_builtin_engine', False):
            return
        autosub = settings.get_bool('engine_autosub', True)
    except Exception:
        return
    try:
        STATE['player'] = AutoSubPlayer()  # keep a ref alive
        # If a video is already playing when the service starts, kick once.
        try:
            if xbmc.Player().isPlayingVideo():
                threading.Thread(target=snapshot_on_play, daemon=True).start()
                if autosub:
                    threading.Thread(target=autosub_on_play,
                                     daemon=True).start()
        except Exception:
            pass
    except Exception:
        pass


def prewarm_engine():
    """If the built-in sources engine is enabled, import it (and ensure its
    settings) in a background thread so the first subtitle search is warm.
    Fully guarded; a failure here never affects anything."""
    try:
        from resources.lib.core import settings
        if not settings.get_bool('use_builtin_engine', False):
            return
    except Exception:
        return

    def _work():
        try:
            from resources.lib.fetching import bridge
            bridge.ensure_engine_settings()
            # Deliberate pre-import (side effect only): warm the engine off the request path.
            from resources.lib.fetching import provider_adapter
            provider_adapter.load_engine()  # noqa: F401
        except Exception:
            pass

    try:
        threading.Thread(target=_work, daemon=True).start()
    except Exception:
        pass
