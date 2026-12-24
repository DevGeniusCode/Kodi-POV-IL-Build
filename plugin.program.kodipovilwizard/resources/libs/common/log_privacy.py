# -*- coding: utf-8 -*-
"""What a posted log must not carry.

"Send log" puts kodi.log on a public paste page, where nothing can be deleted. mask() takes out tokens and keys,
stream links, IP addresses and e-mail addresses. It keeps what a fault is read from: the time, the add-on, the player's
and FFmpeg's own lines, codecs, version numbers, the host of every address and the names of its parameters.

Only the stdlib is imported, so it can be run on a log file outside Kodi.
"""
import re

HIDDEN = 'REDACTED'

# Parameter / key names whose value is a credential or names the viewer.
_FIELDS = (r'(?:access_?|refresh_?|auth_?|api_?|id_?|bearer_?|session_?|device_?|user_?)?token|api_?key|apikey|x-goog-api-key|'
           r'trakt-api-key|client_?id|client_?secret|device_?code|user_?code|secret|password|passwd|pass|pwd|username|'
           r'authorization|auth|signature|sig|lsig|hmac|hdnea|hdnts|hdntl|policy|key-pair-id|ticket|cookie|ip|email|e-mail')

# Hosts whose links are a viewer's own stream: the host stays, the path and the query go.
_STREAM_HOSTS = (r'real-debrid|premiumize|energycdn|alldebrid|debrid\.it|debrid-?link|debrid\.link|torbox|tb-cdn|easydebrid|'
                 r'offcloud|easynews|put\.io|googlevideo')
_MEDIA = r'mkv|mp4|m4v|avi|mov|wmv|webm|m2ts|iso|flv'
_END = r'[^\s"\'<>|\\]'
_OCTET = r'(?:25[0-5]|2[0-4]\d|1?\d?\d)'

# Setting ids of POV 6.12.12 and Umbrella 6.8.04 whose value is a login, its expiry or the viewer's account name. Every id of
# accounts_auth/services.ALL_CREDENTIAL_IDS must match (a unit test checks it); the list is repeated here because this file runs alone.
_SETTINGS = '|'.join([re.escape(name) for name in (
    # POV
    'tb.token', 'tb.account_id', 'ad.token', 'ad.account_id', 'pm.token', 'pm.account_id', 'oc.token', 'oc.account_id',
    'rd.token', 'rd.refresh', 'rd.secret', 'rd.client_id', 'rd.account_id', 'easynews_user', 'easynews_password',
    'trakt.token', 'trakt.refresh', 'trakt.expires', 'trakt.client_id', 'trakt.client_secret', 'trakt_user',
    'mdblist.token', 'mdblist.refresh', 'mdblist.expires', 'mdblist.client_id', 'mdblist_user',
    'tmdb.token', 'tmdb.account_id', 'tmdb.session_id', 'tmdb.session_account_id', 'tmdb.username', 'tmdb_read_token',
    # Umbrella
    'torboxtoken', 'torbox.username', 'alldebridtoken', 'alldebridusername', 'premiumizetoken', 'premiumizeusername',
    'offcloudtoken', 'offcloud.username', 'easynews.user', 'easynews.password', 'realdebridtoken', 'realdebridrefresh',
    'realdebridsecret', 'realdebrid.clientid', 'realdebridusername', 'trakt.user.token', 'trakt.refreshtoken', 'trakt.clientsecret',
    'trakt.clientid', 'trakt.authed.clientid', 'trakt.token.expires', 'trakt.user.name', 'trakt.isauthed', 'mdblist.refresh.token',
    'tmdb.v4.accesstoken', 'tmdb.v4.accountid', 'tmdb.v4.readtoken', 'tmdb.sessionid', 'tmdb.apikey', 'tmdbusername', 'tmdbpassword',
)] + [
    # any other id of theirs with a telling name (simkltoken, scrob.accesstoken, custom.clientsecret, opensubspassword ...)
    r'[\w.]*(?:token|secret|password|passwd|apikey|api_key|session_?id)',
])

_RULES = tuple((re.compile(pattern, flags), new) for pattern, flags, new in (
    # a stored setting: <setting id="tb.token">value</setting>, and the older value="..." attribute on either side of the id
    (r'(<setting\b[^>]*?\bid=["\'](?:%s)["\'][^>]*(?<!/)>)[^<]+' % _SETTINGS, re.I, r'\1' + HIDDEN),
    (r'(<setting\b[^>]*?\bid=["\'](?:%s)["\'][^>]*?\b(?:value|default)=)(["\']).*?\2' % _SETTINGS, re.I, r'\1\2' + HIDDEN + r'\2'),
    (r'(<setting\b[^>]*?\bvalue=)(["\'])[^"\']*\2(?=[^>]*?\bid=["\'](?:%s)["\'])' % _SETTINGS, re.I, r'\1\2' + HIDDEN + r'\2'),
    # "tb.token": "value" (JSON, a Python dict or a (key, value) pair), the same escaped inside a string, and a bare number
    (r'(["\'](?:%s)["\']\s*[:,=]\s*[bu]?)(["\'])(?:\\.|(?!\2)[^\\])+' % _SETTINGS, re.I, r'\1\2' + HIDDEN),
    (r'(\\+["\'](?:%s)\\+["\']\s*[:,=]\s*\\+["\']).+?(?=\\+["\'])' % _SETTINGS, re.I, r'\1' + HIDDEN),
    (r'(["\'](?:%s)["\']\s*[:=]\s*)(?!None\b|null\b)[^\s"\'\\,}\])]+' % _SETTINGS, re.I, r'\1' + HIDDEN),
    # tb.token=value and tb.token: value, quoted or not
    (r'(?<![\w.])((?:%s)\s*[=:]\s*)(["\'])(?:\\.|(?!\2)[^\\])+' % _SETTINGS, re.I, r'\1\2' + HIDDEN),
    (r'(?<![\w.])((?:%s)[ \t]*[=:][ \t]*)(?!%s)[^\s"\'<>&]+' % (_SETTINGS, HIDDEN), re.I, r'\1' + HIDDEN),
    # the viewer's own MDBList key on its way to the skin; the Wizard's marker is no key and stays readable
    (r'(\bSkin\.SetString\(\s*["\']?mdblist_api_key["\']?\s*,\s*)(?!pov_mdblist\s*\))[^)\r\n]+', re.I, r'\1' + HIDDEN),
    # user:password@host
    (r'(://)[^/\s:@"\'<>]+:[^/\s@"\'<>]+@', 0, r'\1' + HIDDEN + '@'),
    (r'<(user|pass)>.+?</\1>', re.I, r'<\1>' + HIDDEN + r'</\1>'),
    # a stream of a debrid service, a news server or YouTube
    (r'(https?://[^/\s"\'<>|]*(?:%s)[^/\s"\'<>|]*)/%s+' % (_STREAM_HOSTS, _END), re.I, r'\1/' + HIDDEN),
    # any other link to a video file: its host and its type stay
    (r'(https?://[^/\s"\'<>|]+)/[^\s"\'<>|\\?]*?\.(%s)(?:\?%s*)?(?=[\s"\'<>|\\]|$)' % (_MEDIA, _END), re.I,
     r'\1/' + HIDDEN + r'.\2'),
    # an IPTV address: /live/<user>/<password>/123.ts
    (r'(https?://[^/\s"\'<>|]+/(?:live/|movie/|series/)?)[^/\s"\'<>|]+/[^/\s"\'<>|]+/(\d+\.(?:ts|m3u8))', re.I,
     r'\1' + HIDDEN + r'/\2'),
    (r'(magnet:\?xt=urn:btih:|(?:%3A|:)btih(?:%3A|:))\w+', re.I, r'\1' + HIDDEN),
    # name=value in an address or a header list, then the same percent-encoded inside another address
    (r'((?:[?&;|]|&amp;)(?:%s|key)=)[^&\s"\'<>|]+' % _FIELDS, re.I, r'\1' + HIDDEN),
    (r'((?:%%3F|%%26|%%7C)(?:%s|key)%%3D)(?:(?!%%26|%%7C)[^&\s"\'<>|])+' % _FIELDS, re.I, r'\1' + HIDDEN),
    # "name": "value" (a dict or JSON in a line); a bare "key" only when its value is as long as a real one
    (r'(["\'](?:%s)["\']\s*:\s*[bu]?["\'])[^"\']+' % _FIELDS, re.I, r'\1' + HIDDEN),
    (r'(["\']key["\']\s*:\s*[bu]?["\'])[^"\'\s]{20,}', re.I, r'\1' + HIDDEN),
    (r'(\b(?:set-)?cookie:[ \t]*)[^\r\n"\']+', re.I, r'\1' + HIDDEN),
    (r'(\b(?:access_token|refresh_token|api_key|apikey|x-goog-api-key|client_secret|password)[ \t]*[=:][ \t]*)[^\s&,;"\'<>|)\]}]+', re.I,
     r'\1' + HIDDEN),
    (r'(\bbearer(?:%20|\+|[ \t]+))[\w.~+/=-]{8,}', re.I, r'\1' + HIDDEN),
    # keys known by their shape: a Google key (both formats of AI Studio), a JSON web token
    (r'\bAIza[\w-]{20,}|\bAQ\.[\w-]{20,}|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*', 0, HIDDEN),
    # the token in the name of a Gemini key handoff file
    (r'(gemini_handoff_)[0-9a-f]{8,}', re.I, r'\1' + HIDDEN),
    # (Kodi writes CAddonSettings[0@plugin.video.pov]: the number and the id of an add-on, which stay)
    (r'(?<![\w.+-])(?<!CAddonSettings\[)[\w.+-]+(?:@|%40)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b', re.I, 'EMAIL'),
    # IPv4, but not this device's loopback, "any", or a four-part version number
    (r'(?<![\w.])(?<!version )(?<!version: )(?<!Version )(?<!Version: )(?!127\.0\.0\.1\b)(?!0\.0\.0\.0\b)'
     r'(?:%s\.){3}%s(?![\w-]|\.\d)' % (_OCTET, _OCTET), 0, 'x.x.x.x'),
    # IPv6: global, unique-local and link-local addresses (never a C++ name or a clock time)
    (r'(?<![\w:.])(?:[23][0-9a-f]{3}|f[de][0-9a-f]{2})(?:(?::[0-9a-f]{1,4}){7}|(?::[0-9a-f]{1,4}){0,6}::'
     r'(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?)(?![\w:])', re.I, 'x:x:x:x'),
))


def mask(text):
    """`text` without what must not be made public."""
    for rule, new in _RULES:
        text = rule.sub(new, text)
    return text
