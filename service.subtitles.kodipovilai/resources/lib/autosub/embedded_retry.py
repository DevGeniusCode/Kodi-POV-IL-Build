# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
# The one more read of the video's own subtitle when its index did not answer at the start of playback.

import time
try:
    import xbmc
except ImportError:
    xbmc = None
from resources.lib.core import kodi


# The film has played on this long (of its own time) without a pause or a refill ...
STEADY_S = 20.0
# ... and is waited for this long at most.
WAIT_S = 90.0


def wait_until_steady(still_ours, on_start=None, need_s=STEADY_S, limit_s=WAIT_S):
    """True once the film has played `need_s` seconds without a pause, a refill or a jump back, within `limit_s`.
    False when it stopped, Kodi is closing, the time ran out, or `still_ours()` says the viewer picked a subtitle or
    another video plays. No player call is made while add-on updates install. Never raises."""
    try:
        monitor, player = xbmc.Monitor(), xbmc.Player()
        if on_start is not None:
            on_start()
        end, since = time.monotonic() + limit_s, None
        while time.monotonic() < end:
            if kodi.updates_installing():
                since = None
            else:
                if not still_ours() or not player.isPlayingVideo():
                    return False
                now = player.getTime()
                if xbmc.getCondVisibility('Player.Paused | Player.Caching'):
                    since = None
                elif since is None or now < since:
                    since = now
                elif now - since >= need_s:
                    return True
            if monitor.waitForAbort(1.0):
                return False
    except Exception as e:
        kodi.log('embedded retry wait ended: %r' % e, level='DEBUG')
    return False
