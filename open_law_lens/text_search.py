from __future__ import annotations

import re


def literal_match_ranges(text: str, query: str) -> list[tuple[int, int]]:
    needle = query.strip()
    if not needle:
        return []
    # Match the original text so spans are always GTK character offsets.
    needle = needle.replace("’", "'").replace("‘", "'")
    pattern = re.escape(needle).replace("'", "['‘’]")
    return [match.span() for match in re.finditer(pattern, text, re.IGNORECASE)]
