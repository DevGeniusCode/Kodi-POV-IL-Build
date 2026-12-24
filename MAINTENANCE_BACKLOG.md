# Maintenance backlog

Deferred items: known, checked as far as the "Checked" line says, and **not** implemented. `output.txt` is overwritten, this file is not. When an
item is done, delete its section and name it in the `history` of `MAINTENANCE_STATE.json`. `W` = `plugin.program.kodipovilwizard/resources/libs`,
`R` = `service.subtitles.kodipovilai/resources/lib`. Item numbers are those of the 2026-12-22 scouting report.

| Item | Subject | Urgency | Waits for |
|---|---|---|---|
| #20 | Account Hub replaces Account Manager: implemented, not yet run in Kodi | **before the push** | the live Kodi check |
| #9 | The viewer's own subtitle delay is never read, and its sign is inverted | medium | a sign test in Kodi |
| N1 | POV saved lists and the widget budget do nothing inside POV | medium | a fix session |
| P2 | MDBList pagination can keep a partial list | low | a fix session |
| P3 | AF3 3.5.2: our branded profile picker is not applied | low | a fix and a Kodi test |
| P4 | Obsolete values in the baked POV settings | low | the next `userdata/` change |
| #17 | Old settings copies: what is left after the 0.3.117 fix | low | a Kodi test |
| S1 | FENtastic: media flags whose visibility is a text label | low | a look at the screen |
| U1 | Upstream indexes: a jurialmunkey checksum answers 404; AF3 3.8.8 needs a TMDbHelper no index offers | medium | the owner's choice |

---

## #20 Account Hub instead of Account Manager (implemented, awaiting the live check)

- **Done (2026-12-23):** Account Manager was removed from its server on 24 Nov 2026, so it is no longer required, offered or called. The Wizard's own
  Account Hub (`W/accounts_auth/`, README section 3.C) connects the services for POV and Umbrella: a TV window that needs only the remote, and a phone
  page on the local network. Wizard 0.5.18, subtitles 0.3.118, skin.fentastic 1.0.44, config 2.0.23, repository.povil 1.0.3, repository.povil.upstream 1.0.1.
- **Checked offline:** `test_accounts.py`, `check_accounts_schema.py --local`, the phone page in a desktop browser. **Nothing was run in Kodi.**
- **Before the push, in Kodi:** a fresh install; a login with the remote; a login from a phone (Android and iPhone); Real-Debrid in POV and in Umbrella;
  Trakt + MDBList; a child profile (parent's code, taking the main profile's debrid services); Gemini. Then delete this section and name #20 in the
  `history` of `MAINTENANCE_STATE.json`.

## #9 The viewer's subtitle delay (Kodi 21)

`_start_subsync_delay_watch` (`R/entry/service.py`) is a protected surface: keep the function and the pool reporting, change only what is below.
**Read and sign must be fixed together.** With the read alone fixed, wrong corrections would go to the shared pool.

- **The read never works.** The watcher asks JSON-RPC `Player.GetProperties` for `subtitledelay`. Kodi 21 has no such property (`Player.Property.Name` in
  its `types.json`), so the value is always 0. The info label `Player.SubtitleDelay` has it, as text such as `1.500 s`.
- **The sign is inverted.** Kodi 21: `CVideoPlayer::SetSubTitleDelay(f)` stores `-f` and looks subtitles up at `pts - m_iSubtitleDelay`, so a
  **positive** delay shows the subtitle **earlier**. `finalize_delay_session` (`R/sync/verdicts.py`) computes `off = base_off - d * 1000 * scale`; it
  should be `base_off + d * 1000 * scale`.
- **The badge has the same mistake.** `describe_fix` (`R/sync/common.py`) says "+ = the subtitle appears LATER (the sign of Kodi's slider)". Decide what
  `+2.5s` means and fix the comment, the badge and the toast in one change (FENtastic shows it through `subs.sync.offset`).
- **Old pool votes.** Upstream found that "human" pool records from before 1 Nov 2026 were not real viewer fixes. `community_verdict` still trusts them
  at any size. Treat them as automatic, and let a single viewer's fix below 1 s wait for a second vote.
- **When a delay counts.** Only after it has been held for 3 minutes: people move the slider while looking for the right value.
- **Restored delays.** Kodi restores a saved delay when a file is played again. That is not a new fix: never apply or report one on top of it, and never
  report a delay we set ourselves.
- **Kodi test first, with pool reporting OFF:** play a file with a subtitle that is known to be right, set +2.5 s, note whether the text comes earlier or
  later and what `Player.SubtitleDelay` says; stop, play again and note what Kodi restores.
- **Checked:** Kodi 21 source and our code. Nothing was run in Kodi.

## N1 POV saved lists and the widget budget are inert

- `W/patches/pov_widget_budget.py` (two places) and `W/patches/pov_list_snapshot.py` run `from resources.libs.profiles import profile_age_guard`. Inside
  POV, `resources` is POV's own package, so the import fails and the `except` branch quietly gives up: the widget budget returns POV's own worker, and
  the snapshot treats every viewer as a restricted profile and serves no saved list. No error is logged; the features just do not work.
- **Fix:** import `profile_age_guard` by its bare name from `GUARD_DIR`, as the working hooks do (`_build_patch_hook(..., patch_dir=GUARD_DIR)`).
- **Risk:** this turns on code that has not been running. Test the child profile, saved lists and long widget rows in Kodi.

## P2 `mdblist_complete_pagination` can keep a partial list

- When a page read fails, the hook falls through to POV's native code, which reads only the first page (`limit` 1000), and POV caches that as the whole
  list.
- **Fix:** a failed read must raise or return what POV does not cache (compare `mdblist_manager_read_failure`).

## P3 AF3 3.5.2: the branded profile picker

- In Arctic Fuse 3 3.5.2 list 52 of `LoginScreen.xml` comes from the include `Object_StartUp_Selector`, so our patcher finds no control 52 and leaves the
  file alone (`WARN af3_skin` in the Track 1 run). The skin's own login screen works.
- **Fix:** patch the include, not the window. Needs AF3 on a device.

## P4 Obsolete values in the baked POV settings

- The baked `plugin.video.pov/settings.xml` still carries `comet`, `torz` and `max_threads` values that POV 6.12.12 does not use. Harmless. Remove them
  together with the next `userdata/` change that bumps `config_version`.

## #17 Old settings copies: what is left

- **Done in subtitles 0.3.117:** `core/addon.refresh()` runs once at the start of each plugin action, so a reused interpreter reads the settings as they
  are now and cannot write old values back.
- **Why:** each `xbmcaddon.Addon()` holds its own copy of the settings; after a save Kodi reloads only the first living handle of that id
  (`CAddonMgr::ReloadSettings`, Kodi 21 source).
- **Left, to be checked in Kodi:** (1) Is the background service's handle really the first one? Change a setting while a video plays and see whether the
  service notices without a restart. If not, refresh at the start of a job, never per cue. (2) The provider modules keep module-level handles
  (`Addon = xbmcaddon.Addon()` in `R/fetching/providers/engine.py` and others) that `refresh()` does not touch.

## S1 FENtastic: text labels used as yes / no

- `Includes_VideoOsd3.xml` and `Includes_VideoOsd4.xml` give media flags a visibility such as `VideoPlayer.VideoCodec` or `Player.Process(VideoFPS)`: a text
  label, which Kodi most likely reads as "no", so these flags would not show. The intended form is `!String.IsEmpty(...)`.
- Not changed in 1.0.43, because the row would then appear in the "pretty" and simple players and its layout has to be seen on a screen first.

## U1 A jurialmunkey checksum answers 404 (unrelated to the Hub)

- `check_upstreams.py` reports a 404 for the Kodi 20 checksum of the jurialmunkey `<dir>` in `repository.povil.upstream`. It predates the Hub. Kodi 21 does
  not read a `<dir>` limited to version 20, so viewers are not affected.
- **Fix:** drop that `<dir>`, or let the check skip version ranges below Kodi 21.
- **Separate from the 404: AF3's TMDbHelper.** AF3 (`skin.arctic.fuse.3`) 3.8.8 imports `plugin.video.themoviedb.helper` 6.22.2 or newer. Of the
  indexes checked on 2026-12-24, Kodi's official Omega one offers 5.4.16 and jurialmunkey's Omega one does not list it (newer versions were seen only
  on GitHub). A fresh AF3 install may therefore fail on the dependency; an installed one keeps its TMDbHelper. `check_upstreams.py` does not watch it.
- **Next step:** try a fresh AF3 install in Kodi; if it fails, find the index that serves TMDbHelper 6.22.x, add its `<dir>` to
  `repository.povil.upstream` and TMDbHelper to `check_upstreams.REQUIRED`.
