# Scrutinize Arguments: workflow and acceptance

The AI-panel **Scrutinize Arguments** button sits beside **Case Question** and
uses a symbolic document with a magnifier. It opens one local filing picker,
not a workflow dropdown or a new question scope. Show actual verified filings,
deduplicate copies, and require an explicit selection even for a single match.
The analysis variant follows the selected filing. Browsing needs no provider
or research token. Current Case TUI does not launch this workflow.

| App selector | Embedded identity | Selected evidence |
|---|---|---|
| `rb` | `analyze_rb` | Own or opposing RB target; required AOB comparison from the other side |
| `aob` | `analyze_aob` | Own or opposing AOB target only |
| `motion` | `analyze_motion` | Explicitly selected motion with confirmed opposing filer; optional, explicitly selected AOB by an identified filer |

The inline picker requires an explicit brief-side choice and, for an RB, an
explicit choice of comparison even if only one AOB is listed. Changing sides
clears the comparison. Motion confirmation is unchanged. Saved provenance
labels both sides and distinguishes own reviews from opposing analyses without
changing historical opposing IDs.

For an opposing target, read the whole selected corpus but report only material,
verified weaknesses, weakest argument first. Each weakness has an unnumbered
heading and one or more short narrative paragraphs with the decisive authority
or record citation. Supported grounds and evidence gaps are not standalone items. The own-filing review retains its filing-order format.

Existing external callers can still use Lens’s `app --argument-analysis KIND --case-dir ABSOLUTE`.
The external selectors retain the original opposing-filing interpretation.
A `requested` receipt confirms dispatch, not a model launch or answer. The
hidden `--brief-prep` selector retains its own receipt and compatibility
mapping (`reply` → `rb`, `respondent` → `aob`, `opposition` → `motion` limited to
respondent motions to dismiss). Mixed selectors and authority launch options
are rejected before dispatch. Metrics receive the fixed new workflow identity
only, not the case, filer, title, fingerprint, request or answer. Old `prep_*`
identities and historical recommendations are not reclassified as analyses.

The private manifest distinguishes the target, comparison/context and partial
record availability. It marks each selected filing `own`, `opposing`, or
`unspecified` (optional motion context only). AOB verification requires `_AOB_`
or a spelled-out appellant’s opening brief title in the filename (case-insensitive)
and corroborating cover/case evidence, including for manual picks and OCR.
`POS` and `Proof of Service` tokens disqualify either filename form. Filing indexes resolve
beside their parts; record map
entries resolve from `record/`. Candidate discovery uses bounded cover matter
and does not export any candidate. Selected source files are re-opened through
the pinned case root and checked against the verified identity and SHA-256.
When a PDF cannot be verified or completely read, Lens stops before starting
Pi. An incomplete record is not fatal. OCR on a staged copy is opt-in from the
Lens filing picker. A title/cover format Lens cannot corroborate
may need a searchable copy; the manual picker does not bypass verification.

## Offline acceptance

Run from tracked-source-only disposable copies with paired UvEnvironments
source/runtime overrides, temporary HOME and XDG directories, and no real
cases, credentials or model calls. For a private desktop test bus use a distinct
`XDG_RUNTIME_DIR`; verify the live document-portal mount ID before and after.

- `tests/test_argument_analysis.py`: full selected-filing part transport,
  source immutability, a pinned root and re-opened files, missing/unreadable
  briefs, OCR opt-in/unavailable, explicit motion and filer checks, exclusions,
  multiple motions and co-parties, AOB marker, spelled-out titles and service exclusions,
  both brief-side choices and ID round-trips, display rank without dropping distinct motions,
  no unselected corpus leakage, mapping confidence/uniqueness and exact labels,
  CLI compatibility and diagnostics resources, and legacy/new cache IDs and
  Research Set restoration.
- `tests/fixtures/argument_analysis.json`: synthetic briefs, motion, mapped
  pages, authority passages and a five-ground weaknesses-only review rubric.
  It tests what should be ranked, omitted or qualified, including the distinction
  between a foundation objection and preservation of the AOB’s issue. Offline
  tests verify the contract and evidence delivery, not legal reasoning quality.
- `tests/test_workflow_skills.py` and `tests/test_run_metrics_sdk.py`: the real
  wrapper preloads the base prompt, Legal Researcher and the `argument-analysis`
  skill once, in order. The offline SDK fixture tests confinement, prompt/answer and
  follow-up transport with the observer enabled, disabled, missing and failing
  open, and checks metrics for content leaks. PiRunMetrics tests registry parity.
- `tests/preview_composer.py --auto` and `tests/preview_argument_analysis.py`:
  responsive composer placement and real GTK/Vte with fake Pi for cold/warm
  compatibility dispatch, the mixed and single-filing catalog, own and opposing
  brief selections, motion selection/confirmation, busy/unsaved guards, cancellation,
  pinned follow-ups, interrupted-answer refusal, Save and mixed Research Sets.
- Current Case TUI’s synthetic mouse/PTY checks use the existing Calendar Due
  Dates submenu; the obsolete Lens dispatcher and shortcut test were removed.

Local acceptance passed the focused Lens unit, wrapper/SDK, diagnostics,
sidebar and composer checks, native GTK dispatch and picker scenarios, and
metrics-registry parity. The Current Case binary unit and synthetic PTY checks
passed after removing the shortcut. The live document-portal mount ID was
unchanged. Broader model-prerequisite tests have pre-existing failures on both
revisions because their mock windows do not implement `_update_thread`.

A real-model quality run remains a separate approval decision. No paid model
or real case was used for these checks. The older
[Brief Prep validation](brief-prep-validation.md) describes historical behavior,
not the current analytical contract.
