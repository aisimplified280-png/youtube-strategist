"""Canonical metadata comparison and review-diff helpers.

Tags are semantically unordered in YouTube metadata. These helpers ensure
reordering or case-only tag changes are not treated as optimization.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any


_HASHTAG_RE = re.compile(r"(?<![\w])#[\w]+", flags=re.UNICODE)


def normalize_tag(tag: Any) -> str:
    """Normalize a tag for semantic comparison without changing its display value."""
    return " ".join(str(tag or "").split()).casefold()


def tags_equal(left: Any, right: Any) -> bool:
    """Compare tags without treating order, surrounding whitespace, or case as changes."""
    left_values = left if isinstance(left, list) else []
    right_values = right if isinstance(right, list) else []
    return Counter(normalize_tag(tag) for tag in left_values) == Counter(
        normalize_tag(tag) for tag in right_values
    )


def metadata_changed_fields(before: dict, proposed: dict) -> list[str]:
    """Return changed editable fields; tag order/case-only differences are ignored."""
    before = before if isinstance(before, dict) else {}
    proposed = proposed if isinstance(proposed, dict) else {}
    changed = []
    for field in ("title", "description", "tags"):
        old = before.get(field, [] if field == "tags" else "")
        new = proposed.get(field, [] if field == "tags" else "")
        equal = tags_equal(old, new) if field == "tags" else old == new
        if not equal:
            changed.append(field)
    return changed


def build_metadata_diff(before: dict, proposed: dict) -> dict:
    """Build an owner-review diff for title, description, tags and description hashtags."""
    before = before if isinstance(before, dict) else {}
    proposed = proposed if isinstance(proposed, dict) else {}
    old_tags = before.get("tags") if isinstance(before.get("tags"), list) else []
    new_tags = proposed.get("tags") if isinstance(proposed.get("tags"), list) else []
    old_map = {normalize_tag(tag): str(tag) for tag in old_tags}
    new_map = {normalize_tag(tag): str(tag) for tag in new_tags}
    old_desc = str(before.get("description") or "")
    new_desc = str(proposed.get("description") or "")
    old_hashtags = list(dict.fromkeys(_HASHTAG_RE.findall(old_desc)))
    new_hashtags = list(dict.fromkeys(_HASHTAG_RE.findall(new_desc)))
    return {
        "changed_fields": metadata_changed_fields(before, proposed),
        "title": {"before": str(before.get("title") or ""), "after": str(proposed.get("title") or "")},
        "description": {"before": old_desc, "after": new_desc},
        "tags": {
            "before": [str(tag) for tag in old_tags],
            "after": [str(tag) for tag in new_tags],
            "added": [value for key, value in new_map.items() if key not in old_map],
            "removed": [value for key, value in old_map.items() if key not in new_map],
            "reordered_only": bool(old_tags and new_tags and tags_equal(old_tags, new_tags)
                                   and old_tags != new_tags),
        },
        "hashtags": {
            "before": old_hashtags,
            "after": new_hashtags,
            "added": [tag for tag in new_hashtags if tag.casefold() not in {x.casefold() for x in old_hashtags}],
            "removed": [tag for tag in old_hashtags if tag.casefold() not in {x.casefold() for x in new_hashtags}],
        },
    }
