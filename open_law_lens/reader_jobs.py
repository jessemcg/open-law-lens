"""Pure, private reader operations. No application, GTK or storage handles."""
from dataclasses import dataclass, replace
from typing import Any

from .citation_context import CitationContext
from .citation_links import (CitationStyleSpan, CitedCaseLink, collect_authority_links,
                             citation_italic_spans, slip_matches)
from .library import TEXT_FIELDS, DisplayText, opinion_display_text
from .reader_footnotes import FootnoteLink, Span, document_footnotes
from .rules import RuleLink
from .statutes import StatuteLink

Link = CitedCaseLink | RuleLink | StatuteLink | FootnoteLink


@dataclass(frozen=True)
class Extraction:
    field: str
    text: str
    flags: tuple[tuple[str, str], ...]

    @classmethod
    def select(cls, opinion: dict[str, Any]) -> 'Extraction':
        flags = tuple((k, opinion[k]) for k in ('source_provider', 'source_type', 'formatting_mode')
                      if isinstance(opinion.get(k), str))
        for field in TEXT_FIELDS:
            value = opinion.get(field)
            if isinstance(value, str) and value.strip():
                return cls(field, value, flags)
        return cls('plain_text', '', flags)

    def run(self) -> DisplayText:
        return opinion_display_text({self.field: self.text, **dict(self.flags)})


@dataclass(frozen=True)
class Section:
    bounds: Span
    occupied: tuple[Span, ...]
    notes: tuple[FootnoteLink, ...]


@dataclass(frozen=True)
class Decorations:
    links: tuple[Link, ...]
    italics: tuple[CitationStyleSpan, ...]

    def validate(self, length: int) -> None:
        for item in (*self.links, *self.italics):
            if not 0 <= item.start_offset < item.end_offset <= length:
                raise ValueError('Invalid reader decoration')
            if isinstance(item, FootnoteLink):
                a, b = item.destination
                if not 0 <= a < b <= length:
                    raise ValueError('Invalid note destination')


@dataclass(frozen=True)
class Annotation:
    text: str
    context: CitationContext
    exclusions: tuple[str, ...]
    # None is a shared document; () is an empty case.
    sections: tuple[Section, ...] | None = None
    occupied: tuple[Span, ...] = ()
    writer_notes: bool = False

    def run(self) -> Decorations:
        slips = slip_matches(self.text)
        sections = self.sections
        if sections is None:
            notes = document_footnotes(self.text, self.occupied, writer_notes=self.writer_notes)
            occupied = self.occupied + tuple((n.start_offset, n.end_offset) for n in notes)
            sections = (Section((0, len(self.text)), occupied, notes),)
        links: list[Link] = []
        for section in sections:
            start, end = section.bounds
            found = collect_authority_links(
                self.text[start:end], context=self.context, occupied_ranges=section.occupied,
                excluded_case_citations=self.exclusions,
                _slips=slips if section.bounds == (0, len(self.text)) else None,
            )
            links.extend(replace(link, start_offset=start + link.start_offset,
                                 end_offset=start + link.end_offset) for link in found)
            links.extend(section.notes)
        return Decorations(tuple(links), tuple(citation_italic_spans(self.text, _slips=slips)))
