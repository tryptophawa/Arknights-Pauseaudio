"""Compatibility API for source callers. Editing decisions live in the JSON preset."""
from edit_preset import load_policy

_policy, _ = load_policy()
choose = _policy.choose
background = _policy.background
FADE_MS = _policy.FADE_MS
AUDIO_SHIFT_MS = _policy.AUDIO_SHIFT_MS
floor = _policy.floor
max_boost_db = _policy.max_boost_db
preserve = _policy.preserve
merge_similar = _policy.merge_similar
KEEP_TAILS = True
