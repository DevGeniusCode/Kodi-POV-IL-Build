# SPDX-License-Identifier: GPL-3.0-or-later (additional terms: LICENSE.txt)
# Pooled translations of an embedded track that lost the second line of every cue.
#
# Until 0.3.117 an MKV text track's CR LF line breaks reached a file that Windows wrote as CR CR LF. Read back, every
# cue lost its second line. The translations made from such files are in the pool as embedded copies (kind "ai_emb"),
# and such a copy of the playing release leads the AI list and hides "translate the video's own subtitle". So a copy
# uploaded before the fix reached the devices is read once -- the fetch a pick makes anyway, kept as the same local
# file -- and left out when it looks cut: the device then translates the track itself. On any doubt a copy stays.

import time
from resources.lib.ai_translation.proofread.gp_jobs import pool_gp_base
from resources.lib.ai_translation.reuse.pool_reuse import pool_source_text
from resources.lib.core import kodi
from resources.lib.core.srt import blocks as srt_blocks
from resources.lib.scoring_matching.ranking import is_same_source


# Uploads from this moment on are trusted: 19 Jan 2027 00:00 UTC, four weeks after 0.3.117, for devices that update late.
TRUSTED_FROM_MS = 1800316800000
# A healthy translation has two lines in a quarter of its cues or more; a cut one in almost none (0-2% measured).
MIN_CUES = 80
MAX_TWO_LINE_SHARE = 0.05
# No new copy is fetched for the check after this many seconds.
BUDGET_S = 6.0


def looks_cut(text):
    """True for an SRT of MIN_CUES cues or more of which under MAX_TWO_LINE_SHARE hold two text lines. Pure."""
    texts = [srt_blocks.block_text_only(b) for b in srt_blocks.parse_blocks(text or '')]
    texts = [t for t in texts if t]
    two = sum(1 for t in texts if len([ln for ln in t.split('\n') if ln.strip()]) > 1)
    return len(texts) >= MIN_CUES and two < MAX_TWO_LINE_SHARE * len(texts)


def _is_cut(info, variant, deadline):
    """The verdict on one copy, kept beside its local file; False when it could not be read in time."""
    base = pool_gp_base(variant.get('hash'))
    if not base:
        return False
    mark = base + '.embcut'
    try:
        with open(mark, 'r', encoding='utf-8') as f:
            return f.read().strip() == 'cut'
    except OSError:
        pass
    text = pool_source_text(info, variant.get('hash'), cache_only=True)[0]
    if not text and time.monotonic() < deadline:
        text = pool_source_text(info, variant.get('hash'))[0]
    if not text:
        return False
    cut = looks_cut(text)
    try:
        with open(mark, 'w', encoding='utf-8') as f:
            f.write('cut' if cut else 'ok')
    except OSError:
        pass
    if cut:
        kodi.log('pool: an embedded copy of "{0}" is left out: its cues lost their second line'.format(
            variant.get('release') or ''), level='INFO')
    return cut


def without_cut_copies(info, variants, playing_release):
    """`variants` without the cut embedded copies of the playing release. Never raises."""
    kept, deadline = [], time.monotonic() + BUDGET_S
    for v in variants or []:
        try:
            if ((v.get('kind') or '') == 'ai_emb' and int(v.get('ts') or 0) < TRUSTED_FROM_MS
                    and is_same_source(playing_release, (v.get('release') or '').strip())
                    and _is_cut(info, v, deadline)):
                continue
        except Exception as e:
            kodi.log('pool cut check skipped: {0}'.format(e), level='DEBUG')
        kept.append(v)
    return kept
