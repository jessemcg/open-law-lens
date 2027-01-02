"""One locked Zen Companion attempt for a current official LegInfo section."""
from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlsplit

from .browser_recovery import RecoveryLock
from . import zen_bridge
from .statutes import (
    CODE_LABELS, LegInfoError, StatuteCitation, extract_leginfo_text,
)

BROWSER_TIMEOUT = 60.0


def section_url_matches(value: str, citation: StatuteCitation) -> bool:
    """Accept only the exact current section endpoint/identity, not archives."""
    try:
        parsed = urlsplit(value)
        query = parse_qs(parsed.query, keep_blank_values=True)
        return (
            parsed.scheme == 'https'
            and parsed.netloc.casefold() == 'leginfo.legislature.ca.gov'
            and parsed.path == '/faces/codes_displaySection.xhtml'
            and not parsed.fragment
            and set(query) == {'lawCode', 'sectionNum'}
            and query['lawCode'] == [citation.law_code]
            and query['sectionNum'] in ([citation.section], [citation.section + '.'])
        )
    except ValueError:
        return False


def _title_matches(title: str, citation: StatuteCitation) -> bool:
    return bool(re.fullmatch(
        rf'California Code,\s*{re.escape(citation.law_code)}\s+'
        rf'{re.escape(citation.section)}\.?', title.strip(), re.I,
    ))


def validated_section_text(value: str, citation: StatuteCitation) -> str:
    """Require the code header, exact section and complete enactment end note."""
    value = value.replace('\r\n', '\n').replace('\r', '\n')
    heading = re.search(rf'(?m)^\s*{re.escape(citation.section)}\.\s', value)
    if not heading:
        raise LegInfoError('LegInfo browser copy has no matching section heading.')
    front = value[:heading.start()]
    code_headers = re.findall(r'(?im)^\s*([A-Z][A-Z &.]* CODE)\s*-\s*([A-Z]+)\s*$', front)
    expected = (CODE_LABELS[citation.law_code].casefold(), citation.law_code)
    if not code_headers or any((label.casefold(), code.upper()) != expected
                               for label, code in code_headers):
        raise LegInfoError('LegInfo browser copy has missing or conflicting code identity.')
    # A partial rendered section is not sufficient without the enactment note.
    body = value[heading.start():]
    if re.search(r'(?m)^\s*(?:Section\s+)?\d+[a-z]*(?:\.\d+[a-z]*)?\.\s', value[heading.end():], re.I):
        raise LegInfoError('LegInfo browser copy contains more than one section.')
    notes = list(re.finditer(
        r'(?m)^[ \t]*\((?:Amended|Added|Enacted|Repealed|Renumbered)\b[^\n]{0,4096}\)[ \t]*$',
        body, re.I,
    ))
    if not notes:
        raise LegInfoError('LegInfo browser copy is incomplete (no enactment end note).')
    substantive = body[:notes[-1].start()]
    if not re.search(r'[A-Za-z]{2,}\s+[A-Za-z]{2,}', substantive):
        raise LegInfoError('LegInfo browser copy has no substantive section body.')
    body = body[:notes[-1].end()]
    raw = '<div id="single_law_section">' + ''.join(
        '<p>' + html.escape(line) + '</p>' for line in body.splitlines()
    ) + '</div>'
    return extract_leginfo_text(raw, citation)


def recover_leginfo_text(citation: StatuteCitation, *, timeout: float = BROWSER_TIMEOUT) -> str:
    """One browser attempt; leave real challenges visible for the user."""
    if not zen_bridge.enabled():
        raise LegInfoError('LegInfo requires browser verification. Set up Zen Companion: open-law-lens zen-companion prepare.')
    if timeout <= 0:
        raise LegInfoError('LegInfo browser recovery timed out.')
    lock = RecoveryLock()
    if not lock.acquire():
        raise LegInfoError('LegInfo browser recovery is busy: another authority recovery is running.')
    try:
        from .zen_recovery import statute
        return statute(citation, timeout)
    finally:
        lock.release()
