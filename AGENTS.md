# Repository Guidelines

## Test scope

Run only tests that exercise the changed behavior or plausibly affected downstream integrations; start with focused cases selected from the actual diff. Use Linux Computer Use for relevant GUI behavior, not a whole-app walkthrough by default. For SKILL/prompt/docs-only edits, prefer relevant content, contract, loading, or audit checks; skip unrelated GUI tests. Expand coverage only for an identified dependency, regression risk, or failure, and briefly explain why before a broad run. Full suites require relevant breadth or an explicit user request. This scope rule qualifies all validation checklists below. Report checks actually run and remaining relevant gaps; preserve existing safety/isolation requirements.

## Synchronized settings permissions

Settings, containing directories and adjacent writer locks accept group/other
write bits (Dropbox 0664/0666 and 0775/0777 directories). Never reject or chmod
ordinary settings solely for these bits. Keep ownership, no-link, JSON, CAS,
writer exclusion and sync-conflict checks. Explicit saves still publish 0600;
machine-local recovery state retains its separate private-storage policy.
Test only synthetic files; never rewrite private settings for validation.

## Application-owned model maintenance

Keep `model-settings --stdin` before GUI/backend/Pi imports. Singular profile
presence blocks legacy Law resurrection. Vendored schema/store are app-owned,
not sibling runtime imports. Each loaded AppConfig owns its revision; Settings
holds that snapshot through Save, advances only after publication, and never
reloads a fresh baseline underneath an older draft. Reconcile/Retain are
receipt-only and cannot authorize later-edit rollback. Synthetic tests only;
see SkillsMenu's `replace-workhorse-model/references/protocol-v1.md` package.

## Settings interaction contract
Preserve the General/Display/Highlights/Agent Model boxed expandable home; do not restore retired prompt editors. Save stays open, gives local feedback, and accepts the literal draft only after successful persistence. Close offers Keep Editing / Discard Unsaved Changes and cannot undo the immediate session-only fact-pattern action. Accepted closure alone releases window ownership. See `docs/unified-settings-validation.md`.
New Law questions use a tool-free Skill Selection request, then a separate answering session assigned by task (This Document, Law Question, Prior Briefs). Do not infer assignments or migrate settings. Check both stages against the same authorized catalog. Follow-ups never reroute or change models. Use app default keeps assignments while inheriting Default's pair; do not promise provider latency.

Public source installation is standalone: see `docs/source-install.md`. Complete
installation, atomically save the completed receipt and show success before any
optional setup. Print Zen Companion instructions independently of the optional Pi offer. Never install or remove desktop automation, change browser preferences or silently pair an add-on. Login, model selection, browser permissions
and paid verification are separate. Preserve maintained UvEnvironments installs;
never adopt, relocate, migrate or repair their resources through the installer.
Installer tests use disposable HOME/XDG/Pi/source/runtime paths and synthetic
executables, never real settings, credentials, documents or host provisioning.

## README style

Keep `README.md` minimalistic and streamlined. Add only important user-facing
information, with explanations that are short and to the point. Put detailed
technical explanations, implementation notes and validation reports in `docs/`,
not the README.

## Machine-local runtime

Read ../UvEnvironments/README.md. Provision `../UvEnvironments/project-env sync OpenLawLens`
(managed Python 3.13, all hosts); execute `../UvEnvironments/project-env run OpenLawLens COMMAND`.
Before uv examples below, source `../UvEnvironments/terminal.sh OpenLawLens` in a
dedicated project subshell and stop on failure; it disables automatic sync/downloads.
Cross-project commands must select the callee identity explicitly. Maintained
entry still uses the helper; embedded same-environment commands instead use the
absolute installed executable exported as OPEN_LAW_LENS_CLI_BIN. Retired prompt JSON is opaque compatibility data, never
command-normalized or fingerprint-upgraded. Never rewrite private settings as a migration step.

## Pi inheritance

Ship no personal `.pi/settings.json` or model/reasoning/general Pi seeds. Missing
preferences in checkout or standalone mode inherit live user Pi/native settings.
Reads, catalog refresh and unrelated saves must not create Pi preferences. A new
model-only `agent_runtime_profile` stores provider/model without `thinking`;
explicit efforts remain authoritative and deliberate model changes still clamp
unsupported effort. Display/capability fallback alone is never a saved edit.
The wrapper accepts provider/model with optional thinking, while rejecting partial
model identities; all fixed workflows retain the same tool confinement regardless of model choice.
See `docs/pi-inheritance-validation.md` and older-checkout preservation guidance in
`docs/source-install.md`. No settings/data migration or reset.

## Standalone portability

Read `docs/portability.md` before changing storage or public launch behavior.
Existing maintained callers retain legacy defaults; only the standalone launcher
selects `OPEN_LAW_LENS_STORAGE=standalone`. Public source installs use XDG
config/data/state, never personal checkout config/model defaults or implicit case
paths. Preserve all explicit data overrides and never migrate private files.
Research Cache contains durable user work and belongs in XDG data, not cache.
`paths.py` resolves paths without creating them; runtime creation rejects unsafe
owned/private-directory violations. `diagnostics.py` exposes explicit non-GUI
CLI checks, redacted per capability, no network/Pi by default and opt-in bounded
probes. Startup is quiet; task_prerequisites.py owns short task-time messages.
Never restore a GUI diagnostics window, first-run wizard or automatic repair.
Missing optional capabilities do not block core reading. Source installs require
the complete editable checkout; the public bootstrap and independent maintenance
engine are documented in `docs/source-install.md`.
`standalone-runtime.py --record` is explicit post-provisioning receipt creation;
launch checks only, never syncs/downloads. Test from disposable source/environment.
Standalone clearing preserves saved answers and annotations. GPL v3 is in LICENSE.
Installer resources own only dedicated installer subdirectories of XDG data/state/
cache, never durable research/session roots. Publication and clean-distro acceptance
status must be reported truthfully in `docs/source-install-validation.md`.

## Project Structure & Module Organization
- `open_law_lens/` is the Python package.
- `open_law_lens/app.py` is the GTK/Libadwaita desktop app, including the citation lookup UI, cached-case browser, opinion reader, settings dialog, and embedded Pi terminal workflow. Use one flat arrow menu and an expanding question entry. Law (Ctrl+Q) is the only new-question dictation target. Split the Law row equally only for a live bridge with a bound source. A follow-up stays in its original Pi session; never reselect. Hide the idle status row. Local Search Briefs hides the follow-up field and uses the row for its non-agentic exact-phrase search; the shared Ask/Search button is removed in favor of Enter. Case Question is likewise a single-entry composer scope: Enter assesses the typed legal question against the configured fact pattern. Preset selection and question editors are retired; legacy preset config is retained only for inert round trips.
- This Document captures only a successful, displayed case/statute/rule, SOCF, report, brief or saved answer snapshot on submission, before model checks; no sidebar marks, fresh fetch, or implicit current case. Private documents expose only a generic kind label to selection and use exact rendered text for the selected reader workflow. Reader navigation and session ownership are independent. Quote verification is per-opinion and off GTK; repeated matches use reader navigation. Explicit Save stores versioned `authority_qa` source identity, edition fingerprint and ranges, not authority text or a workspace path. Validate the exact local edition on restore and again on link click. Never fall back to lookup. Research Cache rows have no checkboxes; old selection flags are inert round-trip data. The Current Case row opens the SOCF without a checkbox. All three unified sources ignore legacy selections; Case Question still uses its fact pattern.
- `open_law_lens/agent_followup.py` is the GTK-independent client and protocol types for the bounded Unix-socket follow-up bridge. It owns the application side of protocol v1, validates path/token/type, bounds text to 64 KiB and frames to 128 KiB, raises typed busy/unavailable/uncertain/protocol failures, and never queues, persists, or automatically replays a prompt.
- `open_law_lens/cli.py` defines the `open-law-lens` command. Keep GUI and CLI behavior routed through this module rather than adding ad hoc entry scripts.
- `open_law_lens/source_artifacts.py` owns additive full-source `--output-dir` exports for extract-case/extract-brief. Preserve exact Unicode-character offsets and source text; parts must fit 32 KiB UTF-8 and 1,500 LF-delimited lines including Pi's trailing empty line. Metadata preserves all warnings/provenance/pagination without body; bounded stdout contains no chunk list. Require an absolute new destination, no symlink traversal and embedded private-workspace containment; exclusive descriptor-relative writes/cleanup must never overwrite/remove user files. Full-source delivery is not authority verification or token reduction. See docs/run-efficiency-validation.md and tests/run_efficiency_harness.py / tests/source_transport.mjs.
- `open_law_lens/agent.py` owns typed completion snapshots: only stop-with-text/no-tools for the latest request authorizes completion. Use one window-generation-owned cached streaming pass; never resume independent latest-answer/count whole-file scans. Retry partial newline-incomplete records on file change; reset on replacement/truncation/session invalidation. Previous output stays reference-only on incomplete turns. Enforce Save in its handler as well as sensitivity, including a cheap current-file signature guard; zero shell exit is not completion. Open Terminal during execution, then Answer on completion. Unchanged polls must preserve explicit Answer/Terminal navigation. Tests/preview_run_reliability.py is the isolated native GUI harness; never use production sessions for acceptance.
- `open_law_lens/authority_passages.py` owns bounded, verified `extract-case --find` passage output and must never re-introduce the full opinion text it exists to omit. Allocate whole-match windows in query rounds, within 2 matches/query, 6 passages, 2,000 chars/passage and 12,000 total. Advertised matches must fit final source slices and normalize back to their query; distinguish absent queries from output omissions. Pinpoints require a coherent body sequence consistent with the official citation/range, not merely opinion-level `official_pagination`. Treat only HTML-identified footnotes separately: use local coherent anchors within that body series, never carry pages across note boundaries or infer footnote structure from backward markers alone. Ambiguous markers yield empty pages and must not trigger another recovery or stored-text rewrite.
- `open_law_lens/california_codes.py` owns all 29 LegInfo identifiers, CSM labels, and aliases. `statutes.py` derives its public tables from it; do not add independent alias lists. Bare lookup inputs never default to WIC or another code. The old bare-number preference is retired (config field retained only for inert compatibility); neither parsing nor lookup dispatch nor reader linking may use it.
- `citation_links.collect_authority_links` is the widget/network/cache-free common collector. Its immutable `CitationContext` and enactment recognition live in `citation_context.py`. Compute offsets on rendered text, independently per opinion before translating offsets; never leak separate-opinion declarations into another opinion or into an answer. Protect occupied quote/prior-brief/external navigation spans. Inferred/list targets must be fully qualified. Keep the explicit active Juvenile Division 3 membership snapshot and rule 5.502(36) source provenance together; never expand inference to all Title Five rules or by subject matter.
- `statutes.py` and `rules.py` must reject unsupported/conflicting citations, truncated numbers, and government pages without matching substantive bodies before authority-cache writes. Rule slugs replace every dot. Enactment fetches remain bounded, on demand, and transient: no durable library imports, historical conversion, prefetch, alternate sources, or cleanup of old cached records. Reader metadata keeps only the section/rule label, without the retired current-official-text notice.
- `leginfo_browser.py` owns one Zen Companion attempt for LegInfo HTTP 403/browser verification only, sharing `RecoveryLock`. Require the exact section URL, title, code, heading, substantive body and enactment end note. Never bypass human verification, use alternate sources or write a durable opinion. Use `retrieval_mode: zen_companion` and empty `source_html`. Preserve GUI generation checks and temporary acceptance state.
- Case/answer preparation and shared-reader link scans run in workers; GTK tag application uses bounded idle batches. The reader generation invalidates pending work at navigation/lookup start and window close; check it before publishing fetched enactments, separately from the Research Cache generation. Keep typed link maps cleared on content replacement and Markdown emphasis intact. `tests/preview_enactment_links.py` is an isolated synthetic desktop acceptance harness with on-click government fetches; never point it at production state.
- `open_law_lens/client.py` owns CourtListener API access and opinion-text extraction. Lexical and semantic search rows must pass local court/publication checks with exclusions and non-exhaustiveness diagnostics. Upstream totals are not delivered/in-scope counts. Do not fetch replacement pages automatically. `case-search --compact` is opt-in and caps snippets at 1,200 characters; retain complete JSON and default snippet compatibility.
- `open_law_lens/cache.py` owns local JSON cache layout and citation normalization.
- `open_law_lens/library.py` owns the durable SQLite case library, display-text extraction, reporter page-marker offsets, and official-copy outcome cache. Normalize CourtListener padding after opening parentheses only in display text, translating page-marker/style offsets before citation scans; never rewrite stored opinions to repair typography. `CaseLibrary.ensure()` must stay read-only whenever the stored schema version and every one-time migration marker are current, so concurrent CLI process startups cannot collide on the SQLite write lock; any new migration must bump `SCHEMA_VERSION` or introduce a fresh marker key rather than relying on `ensure()` re-running unconditionally.
- Bare supported official citations must take the whole-input canonical fast path in authority_resolver without building suggestions. Mixed/name/placeholder/malformed inputs retain fallback. Suggestion enumeration uses touch_access=False on library getters; ordinary caller defaults still touch. None is an absent optional concordance. Never weaken pagination eligibility or add a schema migration for suggestion performance.
- `open_law_lens/official_import.py` is the single external-opinion persistence service. `open_law_lens/authority_resolver.py` supplies the CourtListener/slip baseline and never performs direct HTTP Scholar or Tavily discovery.
- `open_law_lens/browser_recovery.py` owns the recovery lock, types and deterministic identity rules. Only `zen_recovery.py` and the authenticated `zen_bridge.py` use `zen/` for automated browser recovery. No desktop or clipboard fallback. Require one unique corroborated result from title and primary reporter/court metadata, never snippets. For citation-less queries require exact normalized title, official California citation, and trusted docket or filing year. For an exact quoted-name-plus-docket search a missing/different metadata year may permit inspection, but the opened opinion must confirm that docket. Reject conflicting dockets and ambiguity. Verify opened title and bounded front matter (48 lines, 600 characters). Stop on challenges, unexpected redirects and incomplete pages. Keep the local XPI in `extensions/` reproducible and synchronized with source; test only with synthetic pairing and separate profiles/ports.
- `scholar_recovery_service.py` holds the lock through retrieval, validation, persistence and re-extraction. Preserve cancellation before persistence, saved-but-unverified readback failures, typed stage/reason codes and shared presentation. `scholar_browser.py` retains explicit manual clipboard imports and shared validation.
- `open_law_lens/config.py` owns active settings and opaque inactive `retired_prompt_settings` (`repr=False`). Preserve presence and original JSON values for all five retired prompt keys plus the legacy treatment alias, including both aliases, whitespace and malformed/non-string values. No normalization, interpolation, alias selection, default insertion or prompt upgrades; load is read-only. Explicit Settings saves carry these values forward. The singular `agent_runtime_profile` is the default for new Pi sessions; only assigned tasks with a configured Quick Review or Deep Review model override it. Normalize stored review task lists against the seven visible tasks (Skill Selection, This Document, Law Question, Prior Briefs, Case Question, Scrutinize Arguments and Subsequent Treatment), retain Deep on overlap, treat explicit empty or malformed Quick task lists as no assignments, and publish disjoint lists only on explicit revision-checked Settings Save. Only when absent, use a valid legacy Law triple in memory; explicit null/malformed singular data inherits defaults without resurrecting legacy overrides. Preserve legacy profile JSON/version values and presence as opaque inactive compatibility data; no Law-to-Treatment migration. Preserve unrelated JSON and retired preset compatibility; do not reactivate preset questions.
- `prior_briefs.py` resolves `OPEN_LAW_LENS_PRIOR_BRIEFS_DIR` → saved `prior_briefs_folder` → default, shared by GUI/CLI/new snapshots. Each nondefault archive has a deterministic folder-scoped index/IDs; default DB/IDs stay compatible, explicit DB overrides and workspace snapshots retain priority. Never repoint/delete another folder's index or create missing custom source folders. Abort failed/unreadable scans before index changes. Settings reload swaps the active library and invalidates phrase-search results; workers retain one library reference and old update callbacks cannot report on a new folder. See docs/settings-source-locations.md.
- `open_law_lens/agent_prompts.py` owns GTK/config/resource-independent request builders: literal questions/issues, exported paths/counts/context status, target identity and shell-quoted Python-generated commands only. Never format skill files or retired settings. Existing `_compose_*_agent_prompt` methods delegate here; shared current-case interpretation belongs to the system/workflow instructions.
- Settings remains `SettingsWindow` in `app.py`: one outer scroller containing ONE shared `Adw.PreferencesGroup` boxed list with General, Display, Highlights and Agent Model `Adw.ExpanderRow` rows, initially collapsed and independently expandable. Match Focus's single-list structure; never wrap each category in a separate PreferencesGroup/card. No sidebar/stack, prompt editor/buffer, skill picker or nested workflow expanders. Header Save is explicit, with visible feedback. General owns the token, concordance, persistent Prior Briefs Folder choose/reset and session-only Case Question Fact Pattern choose/reset; no separate Case Question settings category. Folder edits apply only on Save and must not index or move/copy/delete source files. Use one profile editor for Default, Quick Review and Deep Review, one shared catalog refresh, and one owner per assignable task. Keep editor navigation outside dirty-state tracking and preserve all drafts during loading or failure. Preserve async refresh, unsaved/unavailable-value retention (including Save during loading/failure), close generation guards, inherited disabled effort, supported-effort clamping feedback, token masking and color fallbacks. The saved Law pair is the initial read-only fallback, not unsaved window edits. Settings changes apply to new sessions only; fixed workflow skills/metrics and live follow-ups remain independent. Sanitize the provider/model/thinking environment triple in both the builder and final parent-environment merge. Fact-pattern choose/reset still immediately changes only the parent window's session override, including when Settings closes without Save; never persist it.
- `open_law_lens/dbus_commands.py` owns the documented application action list, including the live follow-up actions; keep it in sync when actions are added.
- `open_law_lens/pi_runtime.py` owns Pi runtime discovery, authenticated model enumeration, and atomic updates to the selected app Pi preferences. Standalone RPC discovery uses a private cwd without the tracked personal model fallback.
- `open_law_lens/agent_commands.py` owns the canonical workspace-safe Open Law Lens command prefix used in agent prompts and CLI suggestions.
- `scripts/open-law-lens-agent-vte.sh` launches Pi from the embedded terminal. It must discover the Node runtime shipped beside the selected Pi executable or in the official managed `pi-node/current/bin` layout so desktop PATH differences cannot fall back to an incompatible system Node. Execute official shell launchers directly; use bundled Node only for JavaScript entrypoints, not as a universal Pi prefix. Embedded commands use the absolute same-environment `OPEN_LAW_LENS_CLI_BIN`, validated executable before model work; they never invoke uv or depend on UvEnvironments. The maintained outer launcher still selects/validates that app environment. Preserve its temporary-workspace and cache-directory behavior unless the task explicitly changes agent launch semantics. It stages and explicitly loads `.pi/extensions/open-law-lens-followup-bridge.ts` when present in all Pi workflows without widening the tool allowlist or the `--no-extensions` confinement.
- In maintained mode every Pi-backed mode explicitly loads sibling `PiRunMetrics/run-collector.ts` as a passive observer (absolute `PI_RUN_METRICS_COLLECTOR` override; missing code warns without blocking). Preserve model/tool/skill/web restrictions. `profile_key` must travel through launch metadata so Subsequent Treatment is not mislabeled as Law. Metrics default to Git-ignored `.run-metrics/runs/` in this project, may sync through Dropbox, and contain no content. Preserve absolute `PI_RUN_METRICS_ROOT` overrides and old archives. Copy Trace exports are removed, but workspace Pi session persistence/discovery, final-answer parsing, background rendering, generation guards, and Session/Save views must remain. Local Search Briefs launches no Pi run. See `docs/run-metrics-acceptance.md`.
- `research_observation.py` is a standard-library-only optional producer for registered Pi subprocesses. Keep its context session-keyed and runtime-only, independent of sibling code and of Bash tool-call identity. Honor the derived-field allowlist in `docs/research-observation-contract.md`. Instrument existing CourtListener attempts and typed CLI results without changing research, CLI output/exit, retries, or authority handling. Desktop and manual CLI work have no receipt context.
- Standalone metrics are off by default; explicit opt-in uses an available sibling adapter and XDG state unless overridden, always fail-open. Standalone model discovery/launch must not inherit tracked personal model defaults; validate the user's selected/default authorized model before model work. Optional Zen Companion must not block baseline research.
- No general web-search extension or external desktop-control extension is loaded into embedded Agent runs. Keep `--no-extensions` and the exact `read,bash,grep,find,ls` tool allowlist for all fixed workflows. Explicit extensions are the app-owned follow-up bridge, optional passive metrics observer, and only for `law_session` answering launches the mandatory `.pi/extensions/open-law-lens-law-session.ts` gate. See `docs/law-session.md`. Do not fall back to a CLI question, enable MCP, permit arbitrary Bash, or prepare any corpus before a single validated skill ID and answering profile are authorized. Keep selection independent of metrics and the consumed preflight generation. Browser recovery requires the optional Zen Companion, not Pi packages or desktop grants. Preserve old receipt ownership validation for safe removal only.
- `.pi/SYSTEM.md` is the replacement legal-knowledge-work prompt copied into every private embedded Pi workspace and passed explicitly at launch.
- `.pi/extensions/open-law-lens-followup-bridge.ts` is the explicitly loaded, non-model-facing live follow-up bridge. It starts a private Unix-domain socket on `session_start`, closes/unlinks it idempotently on `session_shutdown`, tracks starting/busy/ready/closed from `agent_start`/`agent_settled`, rejects concurrent or non-idle submissions, and forwards literal user text with `pi.sendUserMessage(text, { expandPromptTemplates: false })`. It registers no tools and never reads transcripts, prompts, or credentials. The wrapper rebuilds `.pi/SYSTEM.md` from the tracked shared base every launch. Answering launches append Legal Researcher where applicable then exactly one workflow skill. Skill Selection uses a separate minimal prompt with no model tools, saved session or bridge. Unified Law supplies source context through the authenticated gate; no `--skill`, general discovery or slash expansion. Preserve `--no-skills`, `--no-prompt-templates`, `--no-context-files` and unrelated-extension confinement.
- `.pi/skills/legal-researcher/SKILL.md` is the single source of truth for the legal-research routing rule, and that rule is a repository invariant. The skill routes every question through exactly two paths: a narrow enactment-only exception reserved for requests that remain entirely textual (current text/citation/effective-date and no more), and a mandatory enactment-plus-case route for any definition or explanation of a legal status, doctrine, test, standard, or term of art and for scope, application, biology, burdens, rebuttal, conflicts, exceptions, rights, duties, or practical consequences. A "simple what is" question shortens the answer but never waives this case floor. Future efficiency work must not weaken this explicit gate back into a discretionary "ask whether"; if so" recommendation, must not let legal-status questions cite no case, and must keep the bounded direct `--find` extraction and same-round parallelism preferred over broad `case-search` discovery. Do not duplicate the full routing workflow in `.pi/SYSTEM.md` or law-question; the preloaded skill remains authoritative. Detailed treatment discovery ceilings belong only to subsequent-treatment; assessment structure and complete-record rules belong to case-assessment. All titles obey the shared stricter 3–8 words/64 characters and subtitles 2–5 words/40 characters.
- Fixed workflow mapping: `general/law` → law-question (+ Legal Researcher); `authority/research_cache` → this-authority (stable task and metrics key; historical `case` answers remain Research Cache answers); `brief/prior_briefs` → prior-briefs; `appeal/assess_argument` → case-assessment (+ Legal Researcher); `general/subsequent_treatment` → subsequent-treatment (+ Legal Researcher). Skills live at `.pi/skills/<name>/SKILL.md`, match their directory/name and use `disable-model-invocation: true`. Profile key wins over mode-derived legacy defaults; invalid pairs or unreadable/empty required resources fail before Pi, never fall back to Law/old prompts. Follow-ups remain bound to the original session/corpus, not the current composer scope. No general web-search tool is available; Subsequent Treatment's discovery boundaries remain unchanged.
- Scrutinize Arguments uses fixed `general/analyze_rb`, `general/analyze_aob`, and `general/analyze_motion` identities (Legal Researcher then argument-analysis). `argument_analysis.py` pins the case root, verifies covers and filer identity, binds selections to file signatures/digests, and snapshots only selected filings. Read required filings in full; for opposing filings report only material verified weaknesses, weakest argument first. Keep the own-filing review in filing order. Record gaps are not weaknesses. Do not write to cases, export reports, add model tools or suggest strategy. The Scrutinize Arguments menu action opens one local inline catalog of verified filings; it must not require a provider or launch until the attorney chooses a filing and starts. For AOB classification require `_AOB_` or a spelled-out appellant’s opening brief title in the filename, exclude service filings, and verify the cover and appeal number. Require Mine/Opposing for briefs and explicit other-side AOB comparison for RBs in the catalog; CLI selectors retain opposing semantics. Lens alone offers opt-in staged-copy LightOnOCR. `app --argument-analysis {rb,aob,motion} --case-dir ABSOLUTE` and hidden `--brief-prep` use GTK single-instance dispatch. Legacy `opposition` remains restricted to respondent motions to dismiss; all motions require explicit filing and opposing-filer confirmation. Busy and unsaved guarded requests are never queued. See `docs/argument-analysis-validation.md`.
- See `docs/workflow-instructions-validation.md` for the shipped-prompt requirement mapping and results. `tests/preview_settings.py` exercises the actual SettingsWindow using only temporary config, synthetic paths and a mock model catalog (`--auto` for state assertions). Run all write-producing checks from a tracked-source-only disposable copy with paired absolute UvEnvironments `--project`/`--environment` overrides; never copy `.venv`, private config/cache/library/session directories, or synchronize tests into production. No paid quality runs without separate authorization.
- `open-law-lens-icon.png` is the transparent 512×512 project icon used by the desktop launcher. Its editable 128×128 vector master is `open-law-lens-icon.svg`; `open-law-lens-icon-symbolic.svg` is the separate 16×16 monochrome companion. The California law-book metaphor keeps the red and charcoal bands on the spine, not the front cover. Render PNG updates from the vector master.
- `pyproject.toml` and `uv.lock` define the Python 3.13 uv environment. Keep them synchronized when changing dependencies.

## Build, Test, and Development Commands
- `../UvEnvironments/project-env sync OpenLawLens`: explicitly provision locked local dependencies.
- `uv run open-law-lens app`: launch the GTK app.
- `uv run open-law-lens lookup-citation "576 U.S. 644"`: exercise the citation lookup CLI.
- `uv run open-law-lens show-library`: inspect saved library cases.
- `uv run open-law-lens show-cache`: inspect Research Cache cases listed in the sidebar.
- `uv run open-law-lens library-db`: print the durable SQLite library path.
- `uv run open-law-lens clear-cache`: clear only Research Cache data.
- `uv run python -m unittest discover -s tests`: run the test suite.
- `uv run python -m py_compile open_law_lens/*.py`: quick syntax/import-adjacent check for package modules.
- `git diff --check`: check whitespace before committing.

## Coding Style & Naming Conventions
- Python 3.13+ only.
- Follow PEP 8: 4-space indentation, `snake_case` for functions and variables, `PascalCase` for classes, uppercase constants.
- Prefer small modules with clear boundaries: UI in `app.py`, API calls in `client.py`, disposable JSON cache logic in `cache.py`, durable library logic in `library.py`, user config in `config.py`.
- Keep GTK/Libadwaita changes consistent with the existing quiet utility-app style. Use modern Adwaita widgets where the app already uses them.
- Preserve type hints on public helpers and callbacks; add focused tests when changing parsing, caching, config, or CLI behavior.

## Testing Guidelines
- Use `uv run python -m unittest` for normal validation.
- For library, cache, config, and client changes, add or update tests under `tests/` using `unittest` unless the project intentionally migrates to another test runner.
- For CourtListener API changes, keep tests network-free by using cached fixtures, temporary directories, or mocks. Do not make routine tests depend on live network access or real credentials.
- For GUI changes, run the app when a display is available and manually exercise the affected flow: citation lookup, cached-case selection, opinion text display, settings save/load, and embedded Pi agent launch if touched.
- When sandbox-only checks cannot reproduce a reported desktop/runtime issue, perform appropriate live host testing outside the sandbox after approval: verify running Open Law Lens processes, active launcher/cache paths, and the exact user-facing workflow before declaring the issue fixed.

## Configuration, Cache, and Security Notes
- `config.json` is local runtime state and may contain a CourtListener token. Do not commit it.
- `library/` contains the durable SQLite case library. It stores raw CourtListener JSON plus display-ready text and page-marker metadata. Do not commit it.
- `cache/` contains disposable local CourtListener lookup, cluster, opinion, and case-index data. Do not commit generated cache data unless a task explicitly asks for a fixture, and then place it under an intentional test fixture path.
- Research Cache presentation groups are defined once in `app.py`: Statutes
  (statute + all supported rule types), Case Law (case), Prior Briefing
  (prior_brief), Saved Answers (ordinary agent_answer), Scrutinize Arguments (agent_answer with validated analysis or legacy provenance; label old rows Legacy Brief Prep). Hide empty
  groups; count rendered items after existing client deduplication. This is
  presentation-only: never change a rule's stored type or dispatch to statute,
  migrate storage, or dirty a Research Set because of grouping. Scope category
  CSS to `list.research-cache`, not the shared pinned Current Case list. Style
  notifications must only change appearance classes, not rebuild rows or reload
  settings. `tests/preview_research_cache.py` provides an isolated synthetic
  full-window preview with process-local appearance controls.
- The app sidebar is the Research Cache, not the full library. Clearing Research Cache should hide sidebar cases while preserving the durable library database.
- `.venv/`, `__pycache__/`, `.pytest_cache/`, and `.mypy_cache/` are generated and should stay out of diffs.
- `.pi/npm/` is a legacy generated cache, not an application dependency; it should stay out of diffs. Do not uninstall shared agent packages when changing this app.
- Prefer `OPEN_LAW_LENS_CACHE_DIR` for isolated test or smoke-run caches instead of using or clearing the user’s default cache.
- Prefer `OPEN_LAW_LENS_LIBRARY_DB` for isolated tests or experiments that should not touch the user’s durable library.
- `COURTLISTENER_TOKEN` may be used by the app/client, but credentials should remain in environment variables or local config only.
- Automated Scholar recovery never launches a model, drives the desktop, reads the clipboard or logs opinion text. Parallel baseline checks use `--baseline-only`; manual calls opt in with `--recover-official`. Keep per-run claims private and limited to canonical identity aliases and controlled outcomes. Always check the durable Library before consulting a claim.

## Desktop Launcher Notes
- Shared desktop files live outside this repo in `/home/jesse/Dropbox/MCGLAW/config_files/Desktop_Files`.
- The current launcher pair is `com.mcglaw.OpenLawLens.desktop` and `launch-open-law-lens.sh`.
- Keep the launcher using `UvEnvironments/project-env run OpenLawLens open-law-lens app`, without dependency synchronization.
- If launcher behavior changes, validate the desktop file with `desktop-file-validate` and the script with `bash -n`.

## Commit & Pull Request Guidelines
- Use concise, imperative commit subjects, for example `Add cache refresh option`.
- Keep one logical change per commit. Separate source changes from shared `Desktop_Files` commits because that directory is a separate repository.
- Call out dependency, config, cache-layout, and desktop-launcher changes explicitly in PR or commit notes.
