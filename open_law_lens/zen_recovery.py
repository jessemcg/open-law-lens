"""Validate Zen DOM snapshots under the caller's existing RecoveryLock."""
from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urlsplit

from . import browser_recovery as br
from . import zen_bridge as bridge
from .scholar_browser import CLIPBOARD_MAX_BYTES, build_scholar_case_search_url
from .statutes import LegInfoError, StatuteCitation, statute_url


class CompanionText(str):
    """Transport provenance for the existing plain-text import boundary."""


def _field(data: dict, name: str, limit: int) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > limit:
        raise ValueError
    return value


def statute(citation: StatuteCitation, timeout: float) -> CompanionText:
    from .leginfo_browser import _title_matches, section_url_matches, validated_section_text

    url = statute_url(citation.law_code, citation.section)
    try:
        with bridge.Session(timeout) as session:
            data = session.request('statute', url=url)
        if data.get('error') in ('blocked', 'redirect', 'timeout'):
            raise LegInfoError('Check the Zen window for LegInfo verification, then retry manually.')
        if ('error' in data or not section_url_matches(_field(data, 'url', 2048), citation)
                or not _title_matches(_field(data, 'title', 500), citation)):
            raise LegInfoError('Zen could not verify the requested LegInfo section.')
        return CompanionText(validated_section_text(_field(data, 'text', 4 * 1024 * 1024), citation))
    except (OSError, bridge.Unavailable, ValueError) as exc:
        raise LegInfoError('Check Zen Companion and the requested LegInfo section.') from exc


def _candidates(rows: list) -> list:
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError
    candidates = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError
        if not row.get('meta'):
            continue
        title = _field(row, 'title', 1000)
        metadata = _field(row, 'meta', 2000)
        if metadata.startswith(('...', '…')) or not br.normalize_official_citation(metadata):
            continue
        link = {'index': index, 'name': title, 'href': _field(row, 'href', 8192)}
        candidates.append((link, br.ScholarResultText(title, metadata, '')))
    return candidates


def _opinion_url(href: str) -> str:
    parsed = urlsplit(href)
    ids = parse_qs(parsed.query, keep_blank_values=True).get('case', [])
    if (parsed.scheme != 'https' or parsed.netloc != 'scholar.google.com'
            or parsed.path != '/scholar_case' or len(ids) != 1 or not re.fullmatch('[0-9]{1,32}', ids[0])):
        raise ValueError
    return 'https://scholar.google.com/scholar_case?case=' + ids[0] + '&hl=en'


def scholar(
    request: br.ScholarRecoveryRequest, timeout: float,
    progress: br.ProgressCallback | None, cancelled: br.CancelCallback | None,
) -> tuple[br.ScholarRecoveryOutcome, str | None]:
    stage = br.STAGE_DESKTOP
    start = time.monotonic()

    def fail(code, message, outcome='failed'):
        return br.ScholarRecoveryOutcome(1, outcome, request.query, '', message,
                                         stage=stage, reason_code=code), None

    class UnexpectedRedirect(Exception):
        pass

    def page(op, url):
        if progress:
            progress('Finding matching case' if op == 'search' else 'Opening opinion', time.monotonic() - start)
        data = session.request(op, url=url)
        if data.get('error') == 'redirect':
            raise UnexpectedRedirect
        if data.get('error') == 'blocked':
            return None
        if data.get('error') == 'timeout':
            raise TimeoutError
        if 'error' in data or data.get('url') != url:
            raise ValueError
        return data

    if not bridge.enabled():
        return fail('companion_disabled', 'Zen Companion is not enabled.')
    try:
        with bridge.Session(timeout, cancelled) as session:
            stage = br.STAGE_SEARCH
            url = build_scholar_case_search_url(request.query)
            search = page('search', url)
            if search is None:
                return fail('challenge_review', 'Check the Scholar window in Zen.', 'blocked')
            candidates = _candidates(search.get('rows'))
            if not candidates and search.get('empty') is not True:
                raise ValueError
            matches = br.match_primary_results(
                candidates, request.expected_citation, request.case_name, request.docket_number,
                request.filing_year, request.query,
            )
            if not matches:
                return fail(br.REASON_NO_MATCHING_RESULT, 'No matching Scholar result.', 'not_found')
            if len(matches) != 1:
                return fail(br.REASON_AMBIGUOUS_RESULTS, 'Multiple matching Scholar results.')
            match = matches[0]
            stage = br.STAGE_OPINION
            source = _opinion_url(match.link['href'])
            opinion = page('opinion', source)
            if opinion is None:
                return fail('challenge_review', 'Check the Scholar window in Zen.', 'blocked')
            text = _field(opinion, 'text', CLIPBOARD_MAX_BYTES)
            front = ' '.join(line.strip() for line in text.splitlines()[:48] if line.strip())[:600]
            if not br.opinion_identity_confirmed(
                expected_citation=request.expected_citation, case_name=request.case_name,
                docket_number=request.docket_number,
                filing_year='' if match.requires_docket_confirmation else request.filing_year,
                observed_title=_field(opinion, 'title', 1000), page_text=front,
                official_citation=match.official_citation,
            ):
                return fail(br.REASON_IDENTITY_MISMATCH, 'Scholar opinion identity did not match.')
            return br.ScholarRecoveryOutcome(
                1, 'copied', request.query, source, 'Retrieved through Zen Companion.',
                official_citation=match.official_citation, stage=br.STAGE_COPY,
            ), CompanionText(text)
    except UnexpectedRedirect:
        return fail('unexpected_redirect', 'Zen opened a different or unreadable URL. '
                    'Check the Scholar window. No opinion was saved.')
    except InterruptedError:
        return fail(br.REASON_CANCELLED, 'Scholar recovery cancelled.')
    except TimeoutError:
        return fail(br.REASON_PAGE_LOAD_TIMEOUT, 'Zen Companion timed out.')
    except (bridge.Unavailable, OSError):
        return fail('companion_unavailable', 'Check Zen Companion pairing.')
    except ValueError:
        return fail(br.REASON_INSPECTION_INCOMPLETE, 'Zen could not verify the Scholar page.')
