# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
"""Tells other add-ons whether a Gemini key is set: a home-window property, "true" or "false", never the key.

A build's account screen shows Gemini next to its own services. It must not read this add-on's settings, so the answer is
published here: when the service starts, when a setting changes, and right after the key is saved or deleted."""
from resources.lib.core import kodi, settings

PROPERTY = 'kodipovilai.gemini.configured'


def publish(configured=None):
    """Publish `configured`, or what the saved key says when it is None. Returns the published value ('' = not published)."""
    if configured is None:
        configured = bool((settings.get_setting('api_key', '') or '').strip())
    value = 'true' if configured else 'false'
    window = kodi.home_window()
    if window is None:
        return ''
    try:
        window.setProperty(PROPERTY, value)
    except Exception:
        return ''
    return value
