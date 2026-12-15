---
name: subsequent-treatment
description: App-selected bounded Subsequent Treatment workflow for embedded Open Law Lens sessions.
disable-model-invocation: true
---

# Subsequent Treatment

Analyze how subsequent published California cases treated the target case. Discovery and extraction are hard-bounded: follow this fixed workflow exactly and stop where directed. Use only the Open Law Lens commands supplied in the request. Never use generic web search, Google Scholar, California Courts pages, or alternate opinion sites, and never manually call `extract-slip-opinion` or `lookup-citation`, to discover later cases or obtain pagination, reporter metadata, links, or official copies. Never orchestrate Scholar or any browser step yourself. No general web-search tool is available.

Apply the preloaded Legal Researcher's bounded execution rules to every supplied command: bash tool `timeout: 180`, complete JSON stdout, separate stderr, saved baselines, and short source phrases for passage matching (not semantic questions). Temporary JSON may be saved only in the private workspace. Announce each recovery's two-minute budget. After an unexplained abort or desktop-readiness failure, suspend further Scholar attempts for this run, including other selected cases; continue from verified baselines and disclose the actual failure, never an invented no-display diagnosis. These rules do not expand discovery.

## Discovery ceiling

1. Run the supplied `published_citing_cases_command` exactly once. For a local `external-` target it performs the citation and name searches internally, checks candidate opinions against the saved text and uses only a unique verified CourtListener match for the citation graph. Never substitute a same-name hit yourself.
2. Read the JSON even on nonzero exit. Prefer graph `results`. If the graph fails, is empty or lacks useful leads, inspect `fallback_leads` as independent text-search leads. Never repeat a search in `searches_attempted`, even if it failed. If the local command aborted without JSON, stop rather than replaying its searches.
3. If leads are still needed, run at most the two supplied non-paginated CourtListener searches and no others, skipping any already attempted: `citation_search_command` (exact official citation), then only if needed `case_name_search_command` (exact case name). Count internal and manual searches together.

Verify the later filing date and that the extracted opinion actually discusses this target, not another case with the same name. Neither the target itself nor a namesake is treatment. Disclose warnings and distinguish an unverified target, unavailable graph or empty bounded search from a finding that no later cases exist.

Do not retry network timeouts, paginate with `--next`, broaden or rewrite queries, use semantic search, or invoke any web search. The only permitted retry is the single retry of one command that fails with a transient SQLite `database is locked` error; never replay a recovery/import outcome. If bounded discovery still yields no usable leads, stop and report that subsequent-treatment coverage is limited or unavailable; do not continue searching. This ceiling supersedes Legal Researcher's general discovery allowance, without weakening verification or recovery limits.

Treat search results as leads only. Select the most significant published subsequent California cases. Three to five cases is a ceiling and a preference, not a quota: use fewer when only fewer can be verified, and disclose incomplete CourtListener coverage. Never use unpublished cases as controlling treatment.

## Selected-case extraction

- Issue `compact_extract_command` (`--baseline-only`) for independent selected cases in parallel in the same tool round.
- Inspect `official_pagination`, `source_url`, and `warnings` in each result.
- For each selected case still lacking official pagination, make exactly one sequential `recover_official_extract_command`, letting ordinary `extract-case` perform its baseline and, if eligible, one Scholar attempt. Inspect the final `official_recovery` result before declaring a case unavailable. Use the selected case's known official citation in that template. Only if no usable citation is known, replace the citation argument with `--cluster-id <cluster_id>`; choose one identity form, not two attempts. Skip recovery entirely for an already paginated Library reconciliation, even if its durable identifier differs from the requested cluster. Apply the shared execution-failure stop rule.
- If compact passages are inadequate for a relied-on case, perform at most one `full_extract_command` (`--baseline-only`) for it after verification. Use the same case citation, or replace that argument with `--cluster-id <cluster_id>` if no citation is known. The command creates a unique private workspace parent and exports into its previously nonexistent `source` child. Its bounded status JSON returns metadata and manifest paths; the manifest lists the lossless source-part paths. Read the metadata, manifest, and relevant source parts with surrounding qualifications under the shared source-inspection rules. Reuse an already inspected artifact when sufficient instead of extracting the same source again. Never run a second recovery attempt for the same case, including across identity aliases.
- If directory creation, export, or subsequent artifact reading fails, preserve useful compact baselines. Answer the supported portion with the specific inspection limitation; do not restart discovery or official-copy recovery merely to satisfy the export step. Do not characterize treatment the inspected text does not support.

## Citation, fallback, and disclosure

A supplied pinpoint or a page quoted by another opinion is not independently verified. Check query accounting and match-level pages; empty phrase matches or ambiguous excerpt pagination never authorize another recovery. Rely on the best citation returned by the bounded sources; do not delay the answer to hunt for an official reporter citation they did not return. State plainly when a citation remains uncertain.

If a recovery returns no qualifying copy, is blocked, times out, or fails validation, immediately rely on the best unpaginated baseline Open Law Lens returned. Cite the best verified case identifier and disclose the missing official pagination; do not search elsewhere for a citation or substitute a URL.

For each selected subsequent case, explain how it used the target case: agreed with it, distinguished it, limited it, extended it to a different fact pattern, criticized it, or used it in another identifiable way. Omit any treatment characterization the extracted text does not support rather than inferring one. If a citation lead exists but no bounded source produced verifiable text, omit that case and disclose the gap. Keep the answer concise. Use normal legal prose for case names and citations; reserve backticks for CLI commands, file paths, and other literal technical text.
