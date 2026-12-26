"""Immutable reader sources and the versioned, text-free saved-answer contract."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

Range = tuple[int, int]
# Generic labels keep client names, paths and private document titles out of routing.
DOCUMENT_LABELS = {
    'socf': 'Current Case — Statement of Case and Facts',
    'brief': 'Displayed prior brief',
    'report': 'Current case report',
    'answer': 'Saved answer',
}
KINDS = frozenset({'case', 'statute', 'rule', *DOCUMENT_LABELS})
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}')


def _range(value: Any) -> Range:
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or any(type(n) is not int for n in value) or not 0 <= value[0] < value[1]):
        raise ValueError('Invalid quote range')
    return value[0], value[1]


@dataclass(frozen=True, slots=True)
class AuthorityIdentity:
    kind: str
    authority_id: str
    edition: str
    fingerprint: str
    opinion_ids: tuple[str, ...]

    def payload(self) -> dict:
        return {'type': self.kind, 'id': self.authority_id, 'edition': self.edition,
                'fingerprint': self.fingerprint, 'opinion_ids': list(self.opinion_ids)}


@dataclass(frozen=True, slots=True)
class AuthoritySource:
    identity: AuthorityIdentity
    title: str
    citation: str
    text: str = field(repr=False)
    sections: tuple[Range, ...]
    markers: tuple[Range, ...]

    @property
    def label(self) -> str:
        if self.identity.kind != 'case' and self.title:
            return self.title  # enactment mastheads already include the section or rule number
        if self.title and self.citation and self.title != self.citation:
            return f'{self.title} — {self.citation}'
        return self.citation or self.title

    def contains(self, ranges: tuple[Range, ...]) -> bool:
        return bool(ranges) and all(any(a <= start < end <= b for a, b in self.sections)
                                    for start, end in ranges)

    def artifact(self) -> dict:
        return {'source': self.identity.payload(), 'title': self.title, 'citation': self.citation,
                'opinion_boundaries': [dict(opinion_id=opinion_id, start_offset=a, end_offset=b)
                                       for opinion_id, (a, b) in zip(self.identity.opinion_ids, self.sections)],
                'displayed_reporter_marker_ranges': self.markers, 'text': self.text}


def authority_source(kind: str, authority_id: str, edition: str, title: str, citation: str,
                     text: str, *, sections: tuple[Range, ...] = (),
                     opinion_ids: tuple[str, ...] = (), markers: tuple[Range, ...] = (),
                     ) -> AuthoritySource | None:
    if kind not in KINDS or not _ID.fullmatch(authority_id) or not text.strip():
        return None
    if kind == 'case':
        if not sections or len(sections) != len(opinion_ids):
            return None
    else:
        sections = ((0, len(text)),)
    markers = tuple(sorted({(start, end) for start, end in markers
                            if any(a <= start < end <= b for a, b in sections)}))
    digest = hashlib.sha256(text.encode('utf-8'))
    digest.update(b'\0')
    digest.update(json.dumps([sections, markers], separators=(',', ':')).encode('ascii'))
    return AuthoritySource(AuthorityIdentity(kind, authority_id, edition, digest.hexdigest(), opinion_ids),
                           title, citation, text, sections, markers)


def reader_document(kind: str, text: str) -> AuthoritySource | None:
    """Identify a private snapshot by its rendered contents, never by a case path."""
    if kind not in DOCUMENT_LABELS or not text.strip():
        return None
    document_id = hashlib.sha256(text.encode('utf-8')).hexdigest()
    return authority_source(kind, document_id, 'reader-v1', DOCUMENT_LABELS[kind], '', text)


@dataclass(frozen=True, slots=True)
class AuthorityQuoteAnchor:
    answer: Range             # raw, trimmed saved answer (before Markdown rendering)
    matches: tuple[Range, ...]  # complete set of verified reader matches in order


@dataclass(frozen=True, slots=True)
class AuthorityQA:
    source: AuthorityIdentity
    anchors: tuple[AuthorityQuoteAnchor, ...]

    def payload(self) -> dict:
        return {'version': 1, 'source': self.source.payload(),
                'anchors': [{'answer': list(a.answer), 'matches': [list(r) for r in a.matches]}
                            for a in self.anchors]}

    @classmethod
    def from_payload(cls, value: Any) -> AuthorityQA | None:
        try:
            if (not isinstance(value, dict) or type(value.get('version')) is not int
                    or value['version'] != 1):
                return None
            source = value['source']
            kind, authority_id, edition, fingerprint, ids = (
                source[key] for key in ('type', 'id', 'edition', 'fingerprint', 'opinion_ids'))
            if (kind not in KINDS or not _ID.fullmatch(authority_id)
                    or not isinstance(edition, str) or not 0 < len(edition) <= 160
                    or not re.fullmatch(r'[a-f0-9]{64}', fingerprint)
                    or not isinstance(ids, list) or bool(ids) != (kind == 'case')
                    or any(not isinstance(i, str) or (i and not _ID.fullmatch(i)) for i in ids)):
                return None
            anchors = tuple(AuthorityQuoteAnchor(_range(a['answer']), tuple(map(_range, a['matches'])))
                            for a in value['anchors'])
            if any(not a.matches or tuple(sorted(set(a.matches))) != a.matches for a in anchors):
                return None
            return cls(AuthorityIdentity(kind, authority_id, edition, fingerprint, tuple(ids)), anchors)
        except (TypeError, ValueError, KeyError):
            return None
