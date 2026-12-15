"""Bounded CourtListener identity check for locally imported treatment targets."""

from dataclasses import dataclass, field
from http.client import HTTPException
import json
import re
from typing import Any

from .cache import cluster_id_from_cluster
from .client import (
    CourtListenerClient, CourtListenerError, CourtListenerSearchResult,
    cluster_title, cluster_year, official_california_reporter_citation,
)
from .external_import import normalize_official_citation
from .library import opinion_display_text


@dataclass
class TreatmentResolution:
    cluster: dict[str, Any] | None = None
    searches: list[str] = field(default_factory=list)
    leads: list[CourtListenerSearchResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _name(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', text.casefold())


def _same_opinion(saved: str, candidate: str) -> bool:
    # Ignore punctuation, line wraps and numeric page markers. Require broad
    # overlap, not a shared caption, standard of review or isolated quotation.
    def words(text: str) -> list[str]:
        return re.findall(r'[a-z]+', re.sub(r'-\s*\n\s*', '', text.casefold()))

    left, right = words(saved), words(candidate)
    if min(len(left), len(right)) < max(80, 0.6 * max(len(left), len(right))):
        return False
    samples = {tuple(left[i:i + 8]) for i in range(0, len(left) - 7, 8)}
    if len(samples) < 10:
        return False
    missing = samples.copy()
    for i in range(len(right) - 7):
        missing.discard(tuple(right[i:i + 8]))
    return len(missing) <= 0.4 * len(samples)


def resolve_external_target(
    client: CourtListenerClient, local_id: str, *, refresh: bool = False,
) -> TreatmentResolution:
    result = TreatmentResolution()
    saved = client.library.read_cluster(local_id)
    if not saved:
        result.warnings.append('Imported target is not in the Library.')
        return result
    title = cluster_title(saved)
    citation = normalize_official_citation(str(saved.get('official_citation') or ''))
    year = cluster_year(saved)
    rows: dict[str, CourtListenerSearchResult] = {}
    for kind, phrase in (('citation', citation), ('name', title)):
        if not phrase or (kind == 'name' and phrase == citation):
            continue
        result.searches.append(kind)
        try:
            page = client.search_cases(json.dumps(phrase, ensure_ascii=False), page_size=10)
        except (CourtListenerError, OSError, HTTPException, ValueError):
            result.warnings.append(f'CourtListener {kind} search failed.')
            continue
        if page.coverage_warning and page.coverage_warning not in result.warnings:
            result.warnings.append(page.coverage_warning)
        for row in page.results:
            if re.fullmatch(r'[1-9][0-9]*', row.cluster_id):
                rows.setdefault(row.cluster_id, row)

    candidates = []
    for row in rows.values():
        reported = normalize_official_citation(row.citation)
        if reported and citation and reported != citation:
            continue
        if year and row.date_filed and row.date_filed[:4] != year:
            continue
        if (citation and citation == reported) or _name(title) == _name(row.case_name):
            candidates.append(row)
    # Keep text-search hits separate from actual graph edges, including on
    # failures. The agent must verify chronology and use in the later opinion.
    result.leads = [
        row for row in rows.values()
        if row not in candidates and (not year or not row.date_filed or row.date_filed[:4] >= year)
    ]
    if not candidates:
        result.warnings.append('No target matched the saved case metadata.')
        return result
    if len(candidates) > 3:
        result.warnings.append('More than three possible targets; identity unresolved.')
        return result
    # Only the saved edition can corroborate identity. Do not fetch a substitute.
    ids = client.library.read_case_opinion_ids(local_id)
    original = client.library.read_opinion(ids[0]) if ids else None
    text = opinion_display_text(original).text if original else ''
    if not text.strip():
        result.warnings.append('Saved opinion text unavailable for comparison.')
        return result
    matches = []
    for row in candidates:
        try:
            cluster = client.fetch_url(
                f'/api/rest/v4/clusters/{row.cluster_id}/', kind='clusters', refresh=refresh,
            )
            reported = normalize_official_citation(official_california_reporter_citation(cluster))
            if cluster_id_from_cluster(cluster) != row.cluster_id:
                result.warnings.append('CourtListener returned a different cluster than requested.')
                return result
            if year and cluster_year(cluster) not in ('', year):
                continue
            if reported and citation and reported != citation:
                continue
            if _name(cluster_title(cluster)) != _name(title) and not (citation and reported == citation):
                continue
            opinion_id = CourtListenerClient.primary_opinion_id(cluster)
            if not opinion_id:
                result.warnings.append('Candidate has no CourtListener opinion ID.')
                return result
            opinion = client.fetch_url(
                f'/api/rest/v4/opinions/{opinion_id}/', kind='opinions', refresh=refresh,
            )
        except (CourtListenerError, OSError, HTTPException, ValueError):
            result.warnings.append('Could not retrieve all target candidates for comparison.')
            return result
        candidate_text = opinion_display_text(opinion).text
        if str(opinion.get('id')) != opinion_id or not candidate_text.strip():
            result.warnings.append('Candidate opinion missing or inconsistent.')
            return result
        if _same_opinion(text, candidate_text):
            matches.append(cluster)
    if len(matches) == 1:
        result.cluster = matches[0]
    else:
        result.warnings.append('Saved opinion did not establish a unique CourtListener match.')
    return result
