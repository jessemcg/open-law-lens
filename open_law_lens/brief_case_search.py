"""Match case mentions in one brief, using offsets in the supplied display text."""
from __future__ import annotations

import re
from typing import Any

from .case_titles import cluster_display_title_value
from .citation_model import OFFICIAL_CITATION_RE, official_citation_from_cluster

_CAPTION = re.compile(r'\bv\.?\s|^(?:in re|ex parte|\w+ of)\s', re.I)
_CONNECTOR = re.compile(r'\s*,?\s*(?:\((\d{4})\)\s*)?')
_GENERIC_PARTIES = {'people', 'state', 'commonwealth', 'united', 'id', 'ibid'}
_OTHER_REPORTER = re.compile(r'\d+\s+(?:P\.|S\.\s*Ct\.|Cal\.\s*Rptr\.|F\.)(?:\s*\d(?:d|th))?\s+\d+\b', re.I)


def _pattern(value: str) -> str:
    # Periods in reporters, initials and v. are optional; line wraps are spaces.
    parts = re.split(r'(\s+|\.)', value.strip())
    result = []
    for i, part in enumerate(parts):
        if part.isspace():
            result.append(r'\s+')
        elif part == '.':
            following = parts[i + 1]
            result.append(r'\.?\s*' if following and not following.isspace() else r'\.?')
        elif part.lower() == 'v' and parts[i + 1:i + 2] != ['.']:
            result.append(r'v\.?')
        else:
            result.append(re.escape(part.replace('’', "'")).replace("'", "['’]"))
    return ''.join(result)


def _alternatives(values: set[str]) -> str:
    ordered = sorted(filter(None, values), key=len, reverse=True)
    return '|'.join(map(_pattern, ordered)) or '(?!)'


class BriefCaseMatcher:
    def __init__(self, cluster: dict[str, Any]):
        names = {str(cluster.get(k) or '').strip()
                 for k in ('case_name', 'case_name_full', 'case_name_short')}
        names.add(cluster_display_title_value(cluster))
        # A short title consisting of one party isn't a safe stand-alone term.
        names = {n for n in names if _CAPTION.search(n)}
        cites = {official_citation_from_cluster(cluster)}
        for cite in cluster.get('citations') or ():
            if (isinstance(cite, dict) and str(cite.get('volume')).isdigit()
                    and str(cite.get('page')).isdigit() and cite.get('reporter')):
                cites.add(f"{cite['volume']} {cite['reporter']} {cite['page']}")
        self.names = re.compile(rf'(?<!\w)(?:{_alternatives(names)})(?!\w)', re.I)
        self.cites = re.compile(rf'(?<!\w)(?:{_alternatives(cites)})(?!\w)', re.I)
        self.has_citation = any(cites)
        self.year = str(cluster.get('date_filed') or '')[:4]
        aliases = set()
        for name in names:
            for party in re.split(r'\s+v\.?\s+|^In re\s+', name, flags=re.I):
                if re.fullmatch(r"[\w’'-]+", party) and party.lower() not in _GENERIC_PARTIES:
                    aliases.add(party)
        alias = _alternatives(aliases)
        self.supra = re.compile(rf'\b(?:{alias})\s*,\s*supra\b', re.I)
        self.party_in_caption = re.compile(
            rf'\bv\.?\s+(?:{alias})\b|\b(?:{alias})\s+v\.?\s|\bIn re\s+(?:{alias})\b', re.I)

    def spans(self, text: str) -> tuple[tuple[int, int], ...]:
        hits = {m.span() for m in self.cites.finditer(text)}
        names = list(self.names.finditer(text))
        bare_names = set()
        conflicting_caption = False
        for name in names:
            connector = _CONNECTOR.match(text, name.end())
            pos = connector.end()
            cite = self.cites.match(text, pos)
            if cite:
                hits.discard(cite.span())
                hits.add((name.start(), cite.end()))
            elif ((self.has_citation and (OFFICIAL_CITATION_RE.match(text, pos)
                                          or _OTHER_REPORTER.match(text, pos)))
                  or (self.year and connector[1] and self.year != connector[1])):
                conflicting_caption = True
            else:
                bare_names.add(name.span())
        if conflicting_caption:
            return tuple(sorted(hits))
        hits.update(bare_names)
        if not hits:
            return ()
        # Require a preceding identification and no competing caption for this alias.
        ambiguous = any(not any(n.start() <= m.start() and m.end() <= n.end() for n in names)
                        for m in self.party_in_caption.finditer(text))
        if not ambiguous:
            hits.update(m.span() for m in self.supra.finditer(text, min(hits)[1])
                        if not any(n.start() <= m.start() < n.end() for n in names))
        return tuple(sorted(hits))
