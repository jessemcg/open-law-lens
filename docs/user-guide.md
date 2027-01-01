# Open Law Lens user guide

[Install and remove](source-install.md) · [Development](development.md)

This guide describes public standalone use. Public preferences and durable research
use XDG locations listed in [portability](portability.md#storage-and-privacy).
Checkout-relative storage and Current Case/metrics sections are explicitly
maintained-mode integrations, not public defaults. Current Case is opt-in publicly;
manual fact-pattern and prior-brief folder selection do not require it.

## CourtListener and Free Law Project

Open Law Lens relies on [CourtListener](https://www.courtlistener.com/) for case
law search, citation lookup, opinion metadata, opinion text, and citation graph
data. CourtListener is a project of [Free Law Project](https://free.law/about/),
a 501(c)(3) nonprofit that uses technology, data, and advocacy to make the legal
ecosystem more open, and equitable.

CourtListener provides legal APIs for developers and researchers. Some API
endpoints can be explored without authentication, but Open Law Lens users should
create a CourtListener account and use an API token for regular use. The token
improves reliability, makes throttling more predictable, and is required for
some workflows.

Get your token from your CourtListener profile:

https://www.courtlistener.com/profile/api-token/

Then either export it before running Open Law Lens:

```bash
export COURTLISTENER_TOKEN="your-token"
```

Or save it in the app menu under Settings. The Settings path writes a local
`config.json` file in the project root in maintained mode, or
`$XDG_CONFIG_HOME/open-law-lens/config.json` in standalone mode. This normally
means `~/.config/open-law-lens/config.json`.

## Features

- GTK4/Libadwaita desktop app with a quiet reader-focused interface.
- Citation lookup for California cases through CourtListener. Concordance
  autocomplete appears before the slower saved-case index finishes loading;
  submitting a statute never synchronously scans the case library on GTK.
- California statute and California Rules of Court lookup.
- Pinned Current Case SOCF and historical suggested-argument Markdown reports above the Research Cache.
- Research Cache sidebar grouped as **Statutes**, **Case Law**, **Prior Briefing**,
  **Saved Answers**, and **Scrutinize Arguments**, in that order. Statutes includes all supported court
  rules; saved answers from every workflow remain answers, not legal authority.
  Statute rows match the reader masthead: full code name with just `§ number`
  beneath it, rather than repeating the code in an abbreviated citation.
  Empty groups are hidden. Tinted item rows, stronger counted heading bands, and
  4-pixel teal/blue/bronze/violet edges identify categories in light and dark
  appearances. Text and controls stay neutral; persistent selection outlines and
  stronger keyboard-focus outlines distinguish state from category. Research
  Cache subtitles have stronger contrast without changing other secondary text.
  High contrast replaces category fills with neutral edges and outlined headings.
  Color does not indicate authority quality, confidence, or agent inclusion.
  This is presentation-only: rule types, citations, readers, cached data and
  existing Research Sets remain unchanged; no migration is required.
- Durable SQLite library under `$XDG_DATA_HOME/open-law-lens/library/` for saved
  authority data, display text, and reporter page-marker metadata.
- Research and answers under `$XDG_DATA_HOME/open-law-lens/research/`; maintained
  mode retains historical checkout `library/` and `cache/` locations.
- Bounded subsequent-treatment agent workflow using Open Law Lens CLI citation-graph
  leads, two exact CourtListener searches, and one-attempt official-copy recovery.
- CourtListener-first baseline with a single confined default-browser Google
  Scholar recovery for official reporter text and pagination gaps.
- Reader links for cited cases, statutes, and rules.
- To rename a saved Research Cache, open **Open Research Set**, click the pencil
  beside the set, edit its name, and choose **Rename**. You don’t need to load
  the set first; renaming leaves its saved items and any unsaved changes alone.
- Exact-phrase search across the indexed prior-brief archive, with newest-first
  reader navigation through matches. Settings → Highlights offers one
  color picker for all search matches in the reader Find bar and Search Briefs;
  the current match is additionally bold. A separate Linked Text Color picker
  controls the reader highlight for phrases opened from the upper answer panel.
  Saved manual highlights retain their own color.
- Selected-text launcher through `open-law-lens open-selected`.
- Embedded Pi-only Agent workflow for legal research questions, selected-cache
  questions, and neutral legal question assessment.
- Assess a typed Case Question against the current-case SOCF or another ODT/PDF
  fact pattern.

## Setup and optional Pi

See [source installation](source-install.md) and [portability](portability.md)
for native dependencies and private storage. Public installation completes before
optional Pi is offered. No model/account is required
for core reading. Run `/login` in Pi separately and select available models in
Open Law Lens Settings; public installations do not use checkout model defaults.
Browser recovery uses the native executable from Pi’s general Linux Computer Use package directly, without starting a model. See [browser setup and diagnostics](source-install.md#standalone-computer-use).

## Run the App

Launch the GTK app:

```bash
open-law-lens app
```

Open an authority directly:

```bash
open-law-lens open "In re Caden C. (2021) 11 Cal.5th 614"
```

Open the first authority found in the current OS selection or clipboard:

```bash
open-law-lens open-selected
```

## CLI Commands

Open Law Lens exposes its research tools through the `open-law-lens` command.
The CLI is meant to be useful both to humans in a terminal and to coding agents
that need predictable JSON/text outputs.

Show the full command surface:

```bash
open-law-lens --help
```

Show the agent-oriented command list with examples:

```bash
open-law-lens --list-cli-commands
```

Common California-focused examples:

```bash
open-law-lens lookup-citation "11 Cal.5th 614"
open-law-lens lookup-citation "11 Cal.5th 614" --text
open-law-lens extract-case "13 Cal.4th 952"
open-law-lens extract-case "13 Cal.4th 952" --find "presumed father"
open-law-lens case-search "beneficial relationship exception" --limit 5 --compact
open-law-lens extract-statute "Welf. & Inst. Code, § 300"
open-law-lens extract-rule "Cal. Rules of Court, rule 8.1115"
open-law-lens published-citing-cases --cluster-id 6240402 --limit 10 --json
```

`extract-case` supplies the Library/CourtListener/slip baseline. Its JSON
includes `official_pagination` and `pagination_marker_count`; use `--refresh`
to bypass saved Library/CourtListener/slip lookup data:

```bash
open-law-lens extract-case "20 Cal.4th 1135" --refresh
```

For narrow verified propositions and quotations, `--find` (repeatable) returns
bounded exact source passages instead of the full opinion. The compact payload
omits the full `text` field, keeps citation, source, warnings, `text_length`,
and pagination metadata, and returns every passage with its original offsets,
matched query names, and conservatively attributed reporter pages:

```bash
open-law-lens extract-case "13 Cal.4th 952" --find "presumed father" --find "biological father"
```

`--find` is mutually exclusive with `--text`. Passing no `--find` keeps the
ordinary full-JSON `extract-case` output unchanged. Whole-match windows are
allocated in query rounds (one match per query before second occurrences),
within two matches per query, six passages, 2,000 characters per passage and
12,000 passage characters total. `query_accounting` distinguishes source totals,
returned matches, and omissions; `unmatched_queries` means genuinely absent,
not omitted by output limits. `match_count` counts only contained verified
matches. Oversized matches are omitted, never advertised partially.

For full-case or prior-brief inspection, export lossless bounded source artifacts:

```bash
open-law-lens extract-case "13 Cal.4th 952" --output-dir /absolute/new/case-source
open-law-lens extract-brief <brief_id> --output-dir /absolute/new/brief-source
```

The absolute destination must be new, with existing parents and no symlink
traversal. Embedded runs confine it to the declared private agent workspace.
Exports create private `metadata.json`, `manifest.json`, and ordered
`part-0001.txt` files (at most 32 KiB UTF-8 / 1,500 lines each). Concatenation
exactly reproduces the source, including whitespace and late exceptions. Stdout
returns complete bounded status/location/count JSON without the body. Metadata
retains all provenance, warnings and pagination; chunk numbers are never legal
pinpoints. Failures return nonzero structured JSON without leaving incomplete
artifacts or overwriting existing files. `--output-dir` is mutually exclusive
with `--text` and `--find`; existing default JSON/text/passage modes are unchanged.
Keep compact `--find` preferred for narrow propositions.

`pinpoint_status` is `available`, `ambiguous`, or `unavailable`. Only a single
coherent official reporter sequence supplies pages; mixed/descending markers
leave page fields empty. The opinion-level `official_pagination` flag does not
prove that every marker belongs to that reporter. Passage `page` describes the
passage start; matches have their own `start_page`/`end_page`. Ambiguity does not
trigger another Scholar recovery or rewrite stored markers. Use the verified
citation and source URL without guessing a pinpoint.

Lexical and semantic searches validate delivered court IDs and publication
status locally. Scoped searches exclude unknown/mismatched courts; published
status is required unless `--include-unpublished` is specified. `--court` and
`--all-courts` retain their overrides. `total_count` remains the upstream count,
labeled `total_count_scope: upstream_unverified`; `result_count` counts delivered
rows. Exclusion reasons and coverage warnings disclose incomplete coverage;
no replacement pages are fetched. Opt-in `--compact` limits each snippet to
1,200 characters with truncation diagnostics; default snippets are unchanged.
Keep complete JSON: use CLI bounds, never `head`/`tail` on research results.

Statute parsing recognizes all 29 California LegInfo codes, their California
Style Manual abbreviations, uppercase identifiers, and common aliases including
`Educ. Code`, `Gov’t Code`, `Cal. Civ. Proc. Code`, and `W&I`.
Bare lookup inputs such as `300`, `section 300`, and `§ 300` do not default
to any code. Specify the code explicitly. The old bare-number code preference
has been retired; legacy configuration values are ignored. Unsupported, conflicting, or malformed qualified
citations fail closed. LegInfo extraction
requires a matching section body and rejects conflicting identity or navigation
alone before authority caching. Failures retain nonzero CLI exit and `ok: false`.
Previously cached bad authorities are not deleted or migrated; handle those
manually rather than assuming this update repairs existing saved research.

When LegInfo blocks direct retrieval with HTTP 403 or its browser-verification
page, statute lookup makes one bounded attempt in the **current default HTTPS
browser**, resolved through the same Gio launcher as Scholar recovery. It opens
only the requested official section, verifies the exact browser window, selected
document, code and section, and copies and validates the substantive text before
Research Cache insertion. No model, alternate source, browser executable/profile,
or durable case-library import is involved. This temporarily uses the browser and
regular clipboard. Scholar and statute recovery share a nonblocking desktop lock.
Human-verification controls are left untouched; complete a displayed challenge
and retry if instructed. Missing desktop support, changed tabs, incomplete copies,
and mismatched statutes fail with an explanation and no authority-cache write.
Other HTTP/network errors do not trigger browser retries. Restart the GUI to load
the update. See [LegInfo browser acceptance](leginfo-browser-validation.md).

Uncited `--cluster-id` extraction reconciles against the durable Library before
any fallback. When the requested CourtListener cluster is unpaginated, Open Law
Lens first checks for one unambiguous, officially paginated durable Library
case that is the same opinion stored under a different cluster identity (for
example a validated Scholar import). Reconciliation uses the exact official
citation when the incoming cluster carries one, or otherwise an exact
normalized case title plus an equal filing year; conflicting years, differing
titles, missing years, duplicate candidates, or copies without qualifying
reporter markers reject the match rather than guess. A successful
reconciliation returns `source: "Library"`, keeps the requested cluster ID in
`resolved_input` and the durable case ID in `identifier`, reports the durable
case's citation, text, marker count, and stored provenance URL, suppresses any
Scholar recovery suggestion, and is a read-time alias decision only — stored
IDs are never merged, reparented, or rewritten. `--refresh` bypasses
reconciliation and follows the requested CourtListener cluster directly.

Maintenance and inspection commands:

```bash
open-law-lens show-library
open-law-lens show-cache
open-law-lens show-research-sets
open-law-lens save-research-set "Case Name_research"
open-law-lens load-research-set "Case Name_research"
open-law-lens cache-dir
open-law-lens library-db
open-law-lens clear-cache
open-law-lens prune-library
```

## Agent Queries

Open Law Lens uses only the Pi coding agent for Agent queries. It launches Pi in
an embedded terminal and directs it to use the project-local legal-researcher
skill and Open Law Lens CLI commands for CourtListener-backed research.
Public installations use the user's Pi defaults or explicitly saved XDG app
preferences; they ignore tracked personal model defaults. Maintained installations
retain their existing project fallback. Authorization stays in the user's Pi store.

This agent workflow does not rely on the CourtListener MCP server. That is an
intentional design choice. The CLI path keeps the app more responsive, easier to
install, and less dependent on extra runtime services while still tying legal
authority lookup to CourtListener APIs and the app's local cache/library model.

Use **Law** (`Ctrl+Q`) and press Enter. Each new question makes a separate **Skill Selection** request with your question and the displayed public authority’s **title and citation** or a generic label for a private document, if available. Even a question about your briefs discloses that metadata. The selector receives no document text, brief list, earlier answers or case facts beyond what you type. A separate answering session receives your original question and the chosen source context. Both requests can incur charges and may go to different providers. Follow-ups skip selection. For mixed or borderline questions, Pi chooses the single source that best fits your likely goal. Ask a separate question if you also need another source.

- “What law governs notice?” uses **Legal Researcher** for governing law, even with an opinion open.
- “What did this court hold?” or “In this case, what did the juvenile court find?” uses **This Document**. The answering model receives the full displayed opinion, statute, court rule, Statement of Case and Facts, report, prior brief or saved answer. Navigating away after Enter does not change it. To ask about a single brief, open it and ask “What did I argue here?”
- “Where did I last argue this?” uses **Prior Briefs**: a private snapshot of your indexed ODT archive, not the opinion. If the chosen source is unavailable, correct the problem and resubmit; Lens does not substitute a different source.

The arrow menu also offers **Search Briefs** (`Ctrl+S`), **Case Question** and **Scrutinize Arguments**. The last opens filing choices without changing the input mode or launching a model. Other targeted workflows remain separate:
- Case Question: type the precise neutral legal question against an ODT or PDF
  fact pattern. The app extracts the fact pattern into a temporary workspace,
  launches Pi in Appeal mode, and directs it to research California law through
  the preloaded Legal Researcher workflow.
- Subsequent Treatment: analyze verified later published cases treating the
  currently viewed case, within the fixed discovery and recovery ceilings below.

**This Document** leaves you where you were reading until you click a verified
quotation. Verified words appear in **bold** without surrounding quotation marks;
click them to jump to the passage. They use **Linked Text Color**. If the wording
occurs more than once, the reader shows a count and Previous/Next controls.
Unverified quotations keep their quotation marks and have no passage link. A new
question uses the authority open when you press Enter; follow-ups keep their
original source even if you browse elsewhere. The follow-up tooltip names it.

**Save** keeps the answer and its verified passage positions, not a second copy
of the document. For a case statement, report, brief or saved answer, open the
original document immediately before reopening its answer to restore quote links.
Reopened answers and restored Research Sets link only to the same edition. If it is missing or has changed, the answer remains readable
and Lens explains why the quote links are unavailable. Historical Research Cache
answers remain readable. Research Cache rows still open when selected and retain
their remove buttons; there are no row checkboxes.

While reading an opinion, click **Find in Prior Briefs** (the folder-search icon beside the case title). Lens updates the local brief index and opens the first matching passage. **Previous** and **Next** move between occurrences across briefs; **Back to case** returns to the opinion. The search recognizes full case names, known reporter citations, and supported `Name, supra` references after an identifying mention. It does not infer bare surnames, `Id.`, or `Ibid.` No AI query is sent.

The separate **Search Briefs** scope performs a local, non-LLM exact-phrase
search. It opens matching briefs newest-first in the main reader without adding
them to the Research Cache. Use `Ctrl+S` to activate this mode, then `Ctrl+G`
and `Ctrl+Shift+G` to move forward and backward through occurrences across
matching briefs. While a match is displayed, the reader toolbar's **Add prior
brief to Research Cache** button (bookmark icon) saves that brief to the
Research Cache without leaving the search; the button stays hidden once the
brief is in the cache. In this mode the follow-up field is hidden and the
local-search entry occupies the composer row; Enter runs the phrase search and
the shared submit button is gone.

### Live follow-ups

Law starts with one full-width question field. Once a live bridge and source are ready, **New question** and **Follow up…** share the row equally. Enter on the left starts a replacement after common checks; Enter on the right continues the same model and source without choosing again. Hover over Follow up to check the workflow. It disappears when the session ends or the bridge is unavailable. Search Briefs and Case Question always show one field. Focusing a live follow-up returns you to the Law row without changing what the conversation can use.

Follow-ups are delivered through an explicitly loaded, non-model-facing Pi
extension that listens on a private Unix-domain socket under the machine-local
runtime directory (`0700` directory, `0600` socket, random session token). The
bridge never registers tools, reads transcripts or prompts, expands slash
commands or control characters, or persists a prompt queue; dictation and typed
text are sent literally with prompt-template expansion disabled. Pi marks the
channel ready only after the initial run has settled and is idle. While the
agent is working, the field still accepts a draft but submission is rejected
inline without queueing or steering the current answer. The submitted question
stays in the field, like the new-question field, until a new question replaces
it; an ambiguous delivery is never replayed and instead tells you to inspect
**Terminal** before retrying. Starting a new question,
closing the window, or the session exiting invalidates the
channel and cleans up the application-owned runtime directory.

After selection, a badge beside **Answer / Terminal** shows the active skill: **Research** (Law Question), **Document** (This Document), or **Briefs** (Prior Briefs). Hover over it for the answering model, thinking effort and source scope. It stays with the conversation, even when you navigate to a different document.

New questions and follow-ups open **Terminal** so you can watch Pi work. When the formatted answer is ready, Lens switches to **Answer**. You can switch views at any time without interrupting Pi. If source selection fails, Pi stops but its terminal output stays available until a replacement session starts or you close the window.

Identical repeated final answers still complete follow-up activity
because turn identity is tracked independently of answer text.

The application-level D-Bus action `focus_agent_followup` reveals the composer
and focuses the follow-up field without submitting. `submit_speech_agent_followup`
reads `/dev/shm/speech.txt`, normalizes it, and submits it through the same
controller as Enter. Only `submit_speech_law_question` starts a new dictated question. It selects Law and uses the same submission path as Enter. `submit_speech_cache_question`, `submit_speech_brief_question`, and `Ctrl+Shift+Q` are retired.
A successful `gdbus` activation only means the app
received the action; the app reports delivery acceptance or failure.

### Quiet startup and task-time guidance

Launch opens only the main app, even without settings, CourtListener credentials,
Pi or model authorization. Saved material and local exact-phrase search do not
need Agent setup. There is no setup wizard or diagnostics item in the app menu.

Governing-law research, Case Question and Subsequent Treatment need a CourtListener API
token: add it in **Settings → General**, Save, then retry. This Document and
Prior Briefs questions do not require that token. All new Agent sessions need Pi,
GTK 4 VTE terminal support and an available authorized model. If prompted, open
Pi and use `/login`, or choose an available model in **Settings → Agent Model**.
A usable inherited Pi default needs no app-specific selection. The app reports
one missing requirement at a time without installing or authorizing anything.
Blocked requests preserve the question and current answer/session. Changing
settings during a pending request cancels that launch; submit again after Save.
Token presence and a listed model are not proof of valid credentials or paid
inference; subsequent service errors are still reported normally.

### Settings and app-owned instructions

Settings is one page with **one shared boxed list**, matching Focus: all four
independently expandable categories are rows within that list, not separate
cards. Categories are initially collapsed: **General** (masked CourtListener
token, concordance file, Prior Briefs Folder, and Case Question Fact Pattern),
**Display** (case font and size), **Highlights** (search-match and linked-text
colors), and **Agent Model**. New/default Display settings use **Linux Libertine O,
14 pt** (the letter O). Valid saved choices, including Noto Serif/11 pt, are
preserved. Missing or invalid values use the defaults without rewriting settings
on load. Font menus and existing Linux Libertine/serif fallbacks are unchanged;
no font is bundled, downloaded or installed by this preference change.
Multiple categories can remain open. There is one outer scrollbar, no sidebar,
and a flat **Save** button in the header with visible save/error feedback.
Persistent preferences are saved only explicitly; closing discards unsaved edits.
Expansion state is transient. Choosing/resetting a fact pattern still immediately
changes only the running window's session-local override, not `config.json`.
Case Question always includes the selected fact pattern. The General control explicitly identifies
this immediate, window-only behavior; moving it does not make it persistent.

**General → Prior Briefs Folder** is persistent: choose or type an existing,
readable absolute directory, then **Save**. Reset restores the displayed default
`$XDG_DATA_HOME/open-law-lens/prior_briefs` in public mode (also requiring Save). Closing without Save discards
folder edits. Use **Update Prior Brief Library** to index ODT files recursively;
existing Search Briefs/Prior Briefs query-time updates also remain available.
Saving a folder never indexes, moves, copies or deletes the original documents.
Each nondefault folder gets its own app-managed SQLite index and folder-scoped
brief IDs; switching back reuses that folder's index. The default directory keeps
its existing index and IDs. Old indexes are not migrated
or deleted. Missing/unreadable folders or incomplete directory scans fail without
clearing indexed entries or creating an unintended source directory.

The `OPEN_LAW_LENS_PRIOR_BRIEFS_DIR` environment override takes precedence over
the saved folder; `OPEN_LAW_LENS_PRIOR_BRIEFS_DB` still explicitly pins an index.
The GUI, CLI and newly prepared agent snapshots use the same resolver. Existing
agent sessions keep their original snapshot; changing Settings never retargets
follow-ups. See [source-location validation](settings-source-locations.md).

**Agent Model** uses **Default** for tasks without a configured override. Under **Edit profile**, choose **Quick Review** or **Deep Review**, select an authorized model and optionally an effort, check the tasks it should handle, then Save. For example, assign **Skill Selection** and **This Document** to Quick Review, and **Law Question** and **Prior Briefs** to Deep Review. Review existing assignments: the old Law setting now controls Law Question only, and previously stored This Authority and Prior Briefs assignments are active again. **Case Question**, **Scrutinize Arguments**, and **Subsequent Treatment** remain separate. If a task is assigned to the other profile, its name appears next
to the task. Checking it moves it to the profile you're editing. To return a
task to **Default**, uncheck it in the profile that owns it and save; this
keeps both model choices. To keep a profile's assignments but stop overriding
the model and effort, select **Use app default** and save.

Changes apply to new sessions. Live follow-ups keep their original model and,
for **This Document**, the document originally submitted. When
no Default profile has ever been saved, a valid saved legacy Law selection
supplies that starting pair. Otherwise a Default profile with no model uses Pi
defaults.

**Use Pi defaults** inherits both model and effort; the disabled effort row shows
the effective inherited effort when discovery succeeds. Explicit models expose
supported efforts, with visible feedback when an unsupported effort is adjusted.
Refresh is asynchronous and retains unsaved choices; unavailable models and
values during discovery failure remain visible and are preserved on Save.
The app saves only its own selection, not global Pi preferences. Legacy workflow
settings remain inactive compatibility data; loading/opening/launching never
migrates the settings file. **Search Briefs** remains local and launches no Pi.
See [shared-selection validation](shared-agent-model-validation.md).

There are **no prompt editors or skill pickers**. The selector uses a short tool-free prompt. The answering session gets `.pi/SYSTEM.md`, exactly one workflow skill and Legal Researcher if applicable. The first three rows below also remain supported fixed launches. Missing/empty instruction
files or an invalid workflow/mode pair produce a launch error, without disabling
ordinary settings or non-agent features. Request builders in
`open_law_lens/agent_prompts.py` supply only the literal question, exported
paths/counts/status, target identity, and shell-quoted command strings.

| Workflow key | Mode | Workflow skill | Legal Researcher |
|---|---|---|---|
| `law` | `general` | `law-question` | Yes |
| `research_cache` (compatibility key) | `authority` | `this-authority` | No |
| `prior_briefs` | `brief` | `prior-briefs` | No |
| `assess_argument` | `appeal` | `case-assessment` | Yes |
| `subsequent_treatment` | `general` | `subsequent-treatment` | Yes |

The five old prompt JSON keys and legacy `later_treatment_agent_prompt_template`
alias remain **opaque, inactive compatibility data**, including original key
presence, whitespace, non-string JSON and both treatment aliases. Former custom
prompts no longer influence new runs. Load is read-only; an explicit later
Settings save retains those values without normalization, interpolation, alias
selection, or historical-default upgrades. Fresh configurations acquire no prompt
keys. No deployment migration or private-settings cleanup occurs. Saved answers
and existing sessions are not rewritten or relabeled. Follow-ups keep their
original session instructions and corpus even if the composer scope changes.

All five AI workflows share the legal writing and citation conventions in
`.pi/SYSTEM.md`. For example, an answer puts a standalone record citation after
its supporting sentence, with the citation’s period inside the parentheses:
`The hearing ended at noon. (RT 8–9.)` These are writing instructions, not new
research requirements. The model can choose headings, paragraphs, and lists
that suit the question. Exact quotations and brief links keep their existing
requirements and behavior; local Search Briefs is unaffected.

Start a **new Agent question** to pick up the revised writing instructions; a
GUI restart is not needed. Existing follow-ups keep their original instructions.
No settings migration, dependency synchronization, or answer regeneration is
required. See [workflow instruction and Settings validation](workflow-instructions-validation.md)
for the shipped-prompt mapping, style references, isolated checks, and limitations.

Governing-law research, Subsequent Treatment, Case Question and filing review use Legal Researcher. The unified Law read includes it with `law-question`; fixed research workflows preload it. Automatic skill discovery stays off.
No general web-search tool is exposed. Agents route by source through
an explicit gate in that skill. There is a narrow enactment-only exception,
reserved for requests that remain entirely textual (current statutory or rule
text, a citation, or an effective date) with no further definition or
consequence; everything else takes the mandatory enactment-plus-case route.
Every definition or explanation of a legal status, doctrine, test, standard,
or term of art — and any question touching scope, application, biology, burdens,
rebuttal, conflicts, exceptions, rights, duties, or practical consequences —
requires successfully extracting and citing at least one leading published
California case. A "simple what is" question like "what is a presumed father"
shortens the answer length but never waives that published-case floor or lets
the agent silently treat statutes alone as sufficient. On the mandatory route,
a known material case is direct-extracted with `extract-case --find` for narrow
propositions in the same tool round as the statute extractions, and a focused
`case-search --limit 5 --compact` is run only when no reliable citation or name is
already known. Unresolved metadata or source gaps must be reported, not filled
by general web search. In Law, Case Assessment, Subsequent Treatment, and all
Scrutinize Arguments variants, selecting a case with `extract-case` (or `extract`
when it detects a case) automatically allows one Scholar recovery if the
Library/CourtListener/slip baseline has no text or lacks official reporter pages.
Search results alone never open a browser. This Document and Prior Briefs
remain closed-corpus, and statutes and rules do not gain Scholar recovery.

All research-capable modes also follow the skill's bounded execution contract:
180-second bash tool deadlines, sequential 120-second recovery with progress,
complete JSON stdout and separate stderr, preserved baselines, and one attempt
per authority across identity aliases. An unexplained abort or desktop-readiness
failure suspends further Scholar attempts for that run; agents report observed
failures rather than inventing a no-display explanation. Phrase-based `--find`
queries require match accounting and source review, not semantic paraphrases or
metadata-only summaries. These bounds do not weaken the mandatory case-law floor,
expand Subsequent Treatment discovery, or open closed-corpus modes. The system
prompt no longer advertises a retired agent-driven browser bridge.
See [research execution validation](research-execution-validation.md).

For an imported case, Subsequent Treatment searches CourtListener by official
citation and name and compares up to three candidate opinions with the saved
text. Only a unique verified match is used for the citation graph. If the graph
is unavailable or unhelpful, Lens can still check later opinions found by those
same searches. A coverage gap does not establish that no later cases exist.

Subsequent Treatment is hard-bounded. Internal searches count toward the same
two-search limit and must not be repeated. The runtime prompt supplies one
`published-citing-cases` command, at most two exact-phrase `case-search`
commands (official citation first, then case name), and ready-made
`extract-case` templates, and the prompt and preloaded skill forbid retrying
network timeouts, paginating, broadening queries, using semantic search, or
falling back to generic web search, manual `extract-slip-opinion`/`lookup-citation`
calls, Scholar orchestration, or alternate opinion sites. Three to five
verified later cases is a ceiling and a preference — fewer verified cases plus
a disclosed coverage caveat are preferable to open-ended searching. Compact
`extract-case --baseline-only --find` baselines run in parallel; each selected
case still lacking pagination gets sequential verification using normal
`extract-case`, subject to the stop rule above. It performs Lens's own single
Scholar attempt when eligible. Recovery templates prefer a known
official citation and use the cluster-ID alternative only if none is available;
the two fixed discovery searches now request compact results. An unpaginated
selected case that reconciles against a durable official copy (see
Official-Copy Source Order below) is returned immediately from the Library and
never launches Scholar. Unsuccessful Scholar recovery yields the linked
CourtListener/slip baseline with a disclosed pagination limitation — never
another source search — and unsupported treatment characterizations are
omitted rather than inferred.

The detailed Subsequent Treatment ceiling belongs to its preloaded workflow
skill; Legal Researcher delegates to it without a duplicate ceiling. Commands
remain Python-generated runtime inputs. Old prompt settings are retained but
inactive; none are upgraded in memory or rewritten during deployment.

The wrapper uses the absolute `OPEN_LAW_LENS_CLI_BIN` entry point supplied by
the app from its own Python environment. It fails before model work if that
executable is unavailable; embedded commands never run uv, provision dependencies,
or require a sibling environment helper. The maintained outer desktop launcher
still validates the runtime through UvEnvironments. Computer Use is optional
for recovery; its absence does not block baseline research.

Pi remains in a private disposable workspace rather than using the source tree
as its working directory. Agent-facing commands use the canonical prefix
`"$OPEN_LAW_LENS_CLI_BIN" ...`. This keeps command resolution deterministic,
including paths containing spaces, without exposing the project tree through
ordinary workspace discovery.

Final-answer completion keeps GTK responsive: session-log reading, source/quote
matching, and text/link preparation run in a background worker; GTK inserts and
formatting are applied in short main-loop batches. **Preparing final answer…**
keeps its spinner active after the agent exits until formatting and layout have
been handed back to GTK. Stale work from a replaced session or closed window is
ignored. Only assistant text ending with `stopReason: stop`, without tool calls,
is a completed answer for the current request. Cancellation, provider errors,
output limits and unknown/pending statuses retain Terminal output, never promote partial
text into Answer, and disable Save (also enforced in the save handler). Earlier
completed output remains labeled **Previous Answer** for reference; later success
restores normal Save. A zero process exit cannot override an incomplete response.
One cached streaming snapshot replaces independent answer/count log scans;
unchanged polls perform no JSON parsing and preserve Answer/Terminal navigation.
Failures leave the Terminal output available rather than keeping a spinner running
forever. See [completion validation](answer-completion-responsiveness.md) and
[run reliability/efficiency validation](run-efficiency-validation.md).

Live and saved answers render nested bold/italic Markdown (including italic
case names inside bold citations) without showing delimiter stars. Citation
links preserve explicit bold formatting. Markdown tables and copied Pi box tables
use the configured reader font, with bordered cells that wrap as the pane changes
width. Existing saved answers benefit when
reopened after restarting the app; no stored-answer migration is needed.

Saved agent answers begin with an issue-specific title and compact disposition
subtitle. Open Law Lens uses those fields in the Research Cache sidebar and
enforces short sidebar-friendly limits: at most eight title words and five
subtitle words, with a 40-character subtitle cap. If an older or nonconforming
answer omits this metadata, a newly saved answer uses the original question as
its title when available rather than treating prefatory model language as the
title.

The pinned Current Case section is separate from Research Set contents and
cannot be removed by clearing the Research Cache. Click its first row to open the
Statement of Case and Facts in the reader. **Case Question** uses these facts
unless you choose another fact pattern. **Law** can answer from the displayed
statement via **This Document**. Neither general legal research nor the prior
brief archive search automatically attaches the current case.

Choose **Scrutinize Arguments** from the composer’s arrow menu.
Lens lists verified appellate briefs and motions for the current case. Select
a filing, answer **Whose filing is this?** with **Mine** or **Opposing party’s**
for a brief, then click **Analyze selected filing**. Even a single match requires
selection. Opening the list is local and does not require a model or a CourtListener token.

An opening brief is analyzed on its own. For your respondent’s brief, select
the opposing party’s filed opening brief for comparison. For an opposing
respondent’s brief, select your filed opening brief. Lens reads both in full.
For a motion, confirm that the named filer is opposing; optionally include a
verified opening brief as context. Lens never substitutes a summary or draft for
a required filing.

Lens recognizes `_AOB_` or a spelled-out title such as `Appellants_Opening_Brief.pdf`
in the filename. It skips `POS` and `Proof of Service` filenames for opening briefs
and checks the title and appeal number on the cover. **Choose another PDF…** uses
the same filename, cover, and case checks. To try already
provisioned local LightOnOCR on scans, click **Check scanned PDFs with local
OCR**. It only reads staged copies. In standalone Lens, you can choose a case
folder for one run.

For an opposing brief or motion, **Answer** lists only material, verified
weaknesses, weakest argument first. Each has a descriptive heading and a
short narrative explanation, split into multiple paragraphs when helpful,
with supporting legal authority or record citations as applicable.
Supported points and unverified suspicions aren’t listed. For your own brief,
**Answer** still gives a filing-order review of each ground. The analysis does
not recommend arguments, concessions, or draft language. Verify it against the
sources. Filing text and record excerpts may be sent to the configured **Agent
Model** provider.

**Save** puts the completed answer in the **Scrutinize Arguments** Research Cache
group, labeled **My filing** or **Opposing filing**. Older recommendations in
that group are labeled **Legacy Brief Prep**.
**Save Research Set** retains a restorable copy. New runs do not export reports
or write to the case. Exit the previous session before opening a new picker.
Lens asks before replacing an unsaved answer. Busy requests aren’t queued or retried.

For historical reports, Open Law Lens still searches the selected case directory recursively for
`suggested_reply_arguments.md`,
`suggested_respondents_brief_arguments.md`, and
`suggested_opposition_arguments.md`. Every matching file appears below the
SOCF section, with its case-relative path shown so duplicate copies remain
distinguishable. The list refreshes when the app opens, regains focus, or the
Current Case refresh button is clicked. Legacy HTML reports and the separate
OmniVoice `.txt` companions are not listed.

Clicking a suggested-arguments row renders its Markdown in the main reader.
Recognized case citations, California statutes, and California Rules of Court
use the same automatic authority links as other reader content. These reports
are display-only and are not added to any agent corpus.

SOCF headings and subheadings appear in bold. Use **Outline ▾** in the reader
title bar to navigate them without taking space from the Research Cache.

### California statute and rule links

Case opinions, saved answers, cached enactments, prior briefs/search views,
Current Case documents, and live final answers share one pure authority-link
collector. It recognizes full/abbreviated code names, plural lists, written range
endpoints, subdivisions, reverse citations, and modern statewide rules including
`CRC 5.112.1`. Lists link only explicitly written sections/rules, never implied
sections. Clicking retrieves the whole current official section/rule, not a
historical version or a subdivision anchor. Rendering performs no retrieval or
cache writes; successful on-demand government retrieval goes to **Research
Cache**, never the durable case library. Research Set saving is unchanged.

Undesignated statutory references require an explicit, unquoted document
code declaration, a preceding same-section reference in the same paragraph
without conflicting authority, the displayed statute’s owning code, or verified
Juvenile Rule membership under rule 5.502(36). The active Division 3 membership
snapshot and official-source provenance are in `citation_context.py`; other
Title Five rules do not imply WIC. Conflicting declarations disable document
inference. Each separate opinion is scanned independently; answers and briefs
never inherit a source opinion’s declaration. Ambiguous, historical/renumbered,
foreign, federal, local, professional-conduct, and malformed citations remain
unlinked. This is conservative common-form recognition, not exhaustive citation
resolution; `id.`/`ibid.` and obsolete integer rule numbers are not converted.

Worker preparation and bounded link-tag batches reject superseded reader work,
including enactment lookups that finish after navigation or cache clearing.
Reader metadata shows the section or rule number without an extra current-text
notice. Invalid government bodies,
unrelated rule redirects, and timeouts produce errors before any authority write.
CourtListener sometimes supplies padding after opening parentheses in its HTML
(e.g., `( People v. …)`). Opinion display normalization removes that padding and
remaps page-marker, heading, and citation offsets. Restart and reopen existing
content to gain these display fixes; stored text and old cached records are not
rewritten or migrated.

`tests/preview_enactment_links.py` launches a separately identified synthetic
acceptance window with fresh temporary state. See
[enactment link validation](enactment-links-validation.md) for automated,
desktop, and official-source checks.

### Back and Forward

Use **Alt+Left** (Back) and **Alt+Right** (Forward), or the **‹ ›** buttons
beside Outline, to retrace documents in the main reader. For example, follow
a statute link in a case, go Back to the passage in the case, then go Forward
to where you left the statute. Mouse buttons mapped to those shortcuts work
the same way. Dimmed arrows mean there is nothing in that direction.

History keeps up to 50 visits in this window, including separate places for
repeat visits. It reopens the displayed edition without a new lookup or AI
request. Find, Outline, footnotes and other jumps within a document don't add
visits. **Back to case** still goes straight to the case that started a brief
search. Reopening a search hit doesn't restart that search.

If a lookup replaces the reader with a loading or error message, Back restores
the last document. After going Back, opening a different document successfully
replaces the forward path. The conversation and drafts don't change. Closing
the window, clearing Research Cache or loading another Research Set clears
history. Ordinary reopenings still use saved reading positions.

### Reader masthead

The reader keeps the title and citation/subtitle centered, with a small muted
source at the upper left and actions at the right. In a narrow pane the title
and subtitle move above the controls. Ordinary provider
names remain fully visible; long external-web descriptions are ellipsized, with
complete accessible text and a hover tooltip. Navigation clears source details.
The title remains 13 pt semibold; metadata is 10.5 pt and source text 9.5 pt.
No stored content or settings are changed.

`tests/preview_reader_masthead.py --auto` checks the production masthead in a
separately identified synthetic window with temporary state. See
[masthead validation](reader-masthead-validation.md) for coverage and limits.

### Reader outline

Choose **Outline ▾** at the upper left of the white reader. The list opens near
your reading position. It grows to fit its entries and scrolls only when the
list is taller than the available screen space. Click an entry or use the arrow keys and Enter to bring
it just below the title bar, as far as the end of the document allows. Escape
or a click outside closes the list without moving your place or closing Find.

Cases use opinion starts and bold headings. When a label and caption form one
heading, both stay on their printed lines and share one Outline entry. In statutes
and rules, bold marks printed subdivision labels and separate rule captions, not
parent labels added by Outline. In opinions, a space before `)` can look tighter
but remains in ordinary Copy and Find. Reopen the authority to see these changes.

The SOCF and prior briefs use
ODT heading levels; saved answers and Current Case reports use Markdown headings.
Statutes and rules list subdivisions and numbered paragraphs with short excerpts.
When a document or opinion lacks useful headings, Lens uses displayed pages or,
for long text without pages, up to five passages. Short unstructured documents
and the separate live Answer and Terminal panes have no outline. Reopen an older
document to use the outline; no resaving or indexing is required.

### Reader Copy Citation

With text selected, the reader’s **Copy Citation** button copies only the complete
citation with the selection’s page, page-range, or subdivision pinpoint—not the
selected prose. It preserves case-name italics for rich-text pasting and provides
a plain-text alternative, without adding quotation parentheses or a terminal
period. If no pinpoint can be determined, it warns and leaves the clipboard
untouched. Without a selection, it copies the full citation as before. Use
ordinary **Copy** to copy selected prose.

Click a linked footnote number to jump to its note. Click the number at the
start of the note to return. Lens highlights the destination without
selecting the text. You can still select the note’s prose or follow citations
inside it.

Current Case puts ODT notes at the end of the statement, leaving the
reference in its sentence. Prior Briefs, statutes, rules, reports, and live
and saved answers also link matching markers such as `Result.[1]` and
`[1] Details.` or Markdown `[^name]` and `[^name]: Details.` Unmatched or
ambiguous labels stay plain text.

In a paginated opinion, select text within one note, or just its inline number, to copy the complete
case citation with a footnote pinpoint. For example, if note 3 starts on page
617 and continues on 618, selecting only the continuation gives `618, fn. 3`;
selecting text across both pages gives `617–618, fn. 3`. Body text containing
a number still gets an ordinary page pinpoint. A link can work even when the
reporter page is uncertain. If Lens can’t verify the page or note number, or
the selection crosses notes, body and note, or opinions, it warns instead of
copying a guess.

### Operational metrics pilot

The following maintained-mode behavior is unchanged. Standalone collection is
**off by default** and has no sibling-project requirement. Explicit opt-in uses
an available sibling adapter and defaults its archive to XDG state; see
[portability](portability.md#optional-metrics-and-maintained-integrations).

The no-observer shell fallback now clears inherited build/capability tags too,
without claiming new OpenLawLens observations or loaded-code provenance. Existing
five-workflow wrapper/installed offline-SDK acceptance remains separate from the
[maintained metrics acceptance](run-metrics-acceptance.md).
No research/database/model/prompt behavior or private settings changes.

Copy Trace is removed. **Answer**, **Terminal**, and **Save** remain. Workspace-local
Pi JSONL remains the internal answer transport, with the existing session discovery,
background rendering, and generation guards; it is not exported to the metrics archive.
Old saved traces and private settings are untouched.

All Pi-backed modes explicitly load the sibling `../PiRunMetrics/run-collector.ts`
without changing models, prompts, web access, or tool restrictions. New Law questions record `skill_selection` separately from `law`, `research_cache` or `prior_briefs`. Follow-ups record only the answering workflow. Fixed workflows keep their own tags.
Local **Search Briefs** launches no Pi process and creates no metric record.

New sessions save content-free operational records inside this project:

```text
OpenLawLens/.run-metrics/runs/YYYY-MM-DD/<run-uuid>.jsonl
```

The entire `.run-metrics/` directory is Git-ignored. Directories/files remain private
(`0700`/`0600`), but Dropbox may sync them because the project is under Dropbox;
Git ignore is not a Dropbox exclusion. No prompts, answers, thinking, transcripts,
tool arguments/results, or error prose are stored there. Jesse alone assesses quality.

From the OpenLawLens directory, generate an on-demand batch report:

```sh
python3 ../PiRunMetrics/analyze_runs.py --root "$PWD/.run-metrics/runs" --app open-law-lens --days 14
```

Reports remain in private XDG state. An absolute `PI_RUN_METRICS_ROOT` overrides the
archive path; `PI_RUN_METRICS_COLLECTOR` overrides the collector file. Missing collector
code or telemetry failures warn without blocking research. Set `PI_RUN_METRICS_ENABLED=0`
to disable collection. Restart the app to remove the button; new embedded sessions
load the observer. This maintained-only integration needs the sibling project and
compatible Pi (historical offline tests use 0.87.1). Rollback never deletes archives. See
[acceptance notes](run-metrics-acceptance.md) and PiRunMetrics README for limits.

## Assess Legal Question

The Assess Legal Question workflow produces a neutral, decision-oriented
California appellate assessment of a supplied legal question — similar to a
bench memorandum written for the appellate court — rather than advocacy for
either side. Select **Case Question** beside **Search Briefs**, enter the precise
legal question in the composer box, and press Enter to assess it against the
current-case SOCF or a configured alternative fact pattern. Like Search Briefs,
this scope uses the full composer row rather than a follow-up box. There are no
preset questions or question editors; the typed question is used as entered.
Questions should be neutral, not claims or arguments. You can include
issue-specific focus, for example:

```text
Did the juvenile court abuse its discretion in finding that the child welfare
agency conducted an adequate Cal-ICWA inquiry under Welfare and Institutions
Code section 224.2? Address expressly the significance of the fact that no one
claims ancestry with a particular tribe.
```

By default, Open Law Lens tries to use the SOCF ODT for the currently selected
case. The Settings window can point the workflow at a different fact-pattern
ODT or PDF. ODT files are read directly; PDF extraction uses the system
`pdftotext` command.

When an assessment starts, the app copies the source fact pattern into a
temporary agent workspace, writes an extracted text file, and launches Pi in
the embedded terminal. The app-owned Case Assessment skill asks Pi to act as an
objective California appellate court deciding the supplied legal question, not
as an advocate for either side, and not to presume an answer from the
question's wording. It treats the selected fact pattern as the complete
factual record and prohibits speculation about a more complete record or a
generic record-completeness caveat. A concrete ambiguity, contradiction, or
missing record citation in the supplied text may still be addressed where it
affects the analysis. After the issue title and disposition subtitle, the body
can use traditional bench-memorandum sections when useful, choose issue-specific
headings, or answer a narrow question in a few paragraphs without headings.
Whatever the structure, the assessment applies the law neutrally and addresses
the strongest material reasoning supporting each possible answer. Preservation,
prejudice, harmless error, and remedy are addressed when legally material, not
as a mechanical checklist. The answer always ends with a direct conclusion and
a calibrated confidence line:

```text
Conclusion: <direct answer to the legal question>
Confidence: <High, Medium, or Low> — <brief basis tied to the law and record>
```

Confidence describes confidence in the stated conclusion — not argument
strength or a party's likelihood of success. High means controlling law and
the material record strongly point the same way with no meaningful unresolved
conflict; Medium means one conclusion is better supported but a substantial
counterargument, factual ambiguity, or authority tension remains; Low means
the issue is close or unsettled, or a material source or record ambiguity
prevents a firm conclusion.

The workflow is intentionally research-oriented. Pi follows the preloaded
Legal Researcher workflow, which directs Open Law Lens CLI commands such as
`extract-statute`, `extract-rule`, `extract-case` (including
`extract-case --find` for narrow propositions), and focused `case-search`
before relying on authority, with Scholar official-copy recovery when needed.

Open Law Lens does not override Pi's thinking level per prompt. Pi's normal
project or global default applies to every agent workflow.

## Library and Cache

Open Law Lens keeps a durable SQLite authority library at
`$XDG_DATA_HOME/open-law-lens/library/open_law_lens.sqlite3` in public mode. The library stores raw
CourtListener JSON plus display-ready opinion text. When CourtListener provides
explicit reporter page markers, the app preserves their canonical form, such as
`[*373]`, while rendering them as subtle `[373]` badges in the reader.

In public mode, `$XDG_DATA_HOME/open-law-lens/research/` contains durable research,
including saved answers; never treat it as disposable installer cache. Maintained
mode retains the historical checkout `cache/` path. Lookups check the library
first, then the JSON cache, then CourtListener. Cache or API hits are saved into
the library for faster future access.

The app sidebar is the Research Cache, not the full library. Clearing the
Research Cache removes those visible sidebar authorities while preserving the
durable library so future lookups can still be served without another API call.

For isolated test or smoke-run data, use:

```bash
OPEN_LAW_LENS_CACHE_DIR=/tmp/open-law-lens-cache \
OPEN_LAW_LENS_LIBRARY_DB=/tmp/open-law-lens-library.sqlite3 \
open-law-lens show-cache
```

## United States Supreme Court Citations

Open Law Lens treats the official United States Reports reporter (`U.S.`) as
an officially paginated reporter alongside the California reporters. A United
States Supreme Court decision is accepted in the California Style Manual form
`Case Name (Year) Volume U.S. Page`, for example
`Arizona v. Fulminante (1991) 499 U.S. 279`, and is resolved, validated, and
persisted to the durable library exactly like a California official reporter
citation (CourtListener first, then the deterministic Scholar recovery when no
qualifying copy exists).

```bash
open-law-lens extract-case "Arizona v. Fulminante (1991) 499 U.S. 279"
open-law-lens extract-case "499 U.S. 279"
open-law-lens lookup-citation "384 U.S. 436"
```

The parenthetical filing year is rendered in the California Style Manual
position (before the volume/page), and parallel reporters such as `S. Ct.` and
`L. Ed. 2d` are never substituted for the official `U.S.` citation.

## Official-Copy Source Order

CourtListener and the durable Library remain the primary case sources. Entering
a citation in the GUI, running `extract-case` (including `--cluster-id`), or
using `extract` for a detected case invokes the same resolver. When a published
California case lacks qualifying official reporter page markers, the source
order is:

1. Durable Library and CourtListener.
2. The California Courts slip-opinion display fallback when applicable.
3. One deterministic default-browser Google Scholar recovery.
4. Stop: the best CourtListener or slip text, with an explicit pagination
   warning, if no qualifying reporter copy is found.

Known unpublished cases skip Scholar, as do ambiguous or conflicting identities
and local storage failures. JSON reports `official_pagination` and
`pagination_marker_count`; usable unpaginated text may still return `ok: true`
with warnings. Native Tavily discovery and direct-HTTP Scholar search were
removed; the only non-baseline official-copy path is the deterministic
default-browser Scholar recovery described below.

Before any recovery is attempted, an unpaginated CourtListener cluster is
reconciled against the durable Library: one unambiguous, officially paginated
stored case may serve as the official copy under the CourtListener identity.
Reconciliation matches the exact normalized official citation when the
incoming cluster carries one, and otherwise requires an exact normalized
canonical case title plus an equal four-digit filing year on both records.
Missing or conflicting years, differing titles, stored copies without
qualifying reporter page markers, and multiple surviving candidates all reject
the match, and the bounded fallback continues unchanged. A successful
reconciliation is reported with `source: "Library"`, `official_pagination:
true`, the durable identifier, and the stored Scholar provenance URL when one
exists. It needs no recovery lock, browser, or progress output. A single official
citation, including a caption/year and optional pinpoint, resolves to its first
reporter page; the pinpoint is only a location to verify in the opinion. Reconciliation is a read-time alias decision
between existing records: it never merges, reparents, or rewrites stored
cluster IDs, and a future successful recovery for a genuinely unmatched case
still persists under that CourtListener identity.

A saved Scholar opinion records `source_provider: "google_scholar"` and
`retrieval_mode: "browser_clipboard"`, preserves its original `source_url`, and
becomes the preferred combined opinion of its CourtListener cluster when one
exists. The Python app—not the model—reads the regular clipboard and persists
through the shared validation/persistence service, which requires substantial
opinion text, a valid Scholar case URL, an official reporter citation
(California or `U.S.`), matching case identity, and qualifying reporter
markers. A mismatch,
snippet, stale clipboard, or missing markers performs no Library or Research
Cache write. No opinion or clipboard text is logged.

Validated external opinions receive conservative reader formatting: extracted
blocks are separated as paragraphs and recognized opinion headings are bold.
The original raw imported text remains durable. The reader names the actual
source from the preserved URL—for example,
`Source: Stanford Law School (scocal.stanford.edu)`—instead of presenting the
site merely as “External web.” Unknown qualifying sites are identified by their
hostname.

## Default-Browser Google Scholar Recovery

When a published California case still lacks qualifying official reporter
pagination after the deterministic cascade above, Open Law Lens can recover the
opinion through Google Scholar in the **current default HTTPS browser** using a
single deterministic, model-free sequence. This path never hardcodes Firefox,
Chrome, an app ID, an executable, or a profile: it resolves the default handler
through Gio at runtime and drives Linux Computer Use directly through a bounded
first-party MCP client (no Pi/model process and no `pi-mcp-adapter`).

Browser launch uses a bounded Gio helper with detached stdin/stdout/stderr, so
a cold-started browser cannot hold a piped CLI's JSON or stderr open after the
command finishes. Default HTTPS-handler selection is unchanged. When no
CourtListener cluster exists, the resolver preserves a supplied case name but
never treats a bare reporter citation as the expected Scholar case title.

Manual CLI calls are baseline-only unless you opt in with `--recover-official`.
`--baseline-only` explicitly turns recovery off, including in research sessions;
it cannot be combined with `--recover-official`. Research and recovery-enabled
JSON (including `--find` and export metadata) report `official_recovery`: whether
this call attempted recovery, its outcome, stage, and reason code. A busy desktop
lock defers an attempt; it does not count as an attempt. Actual attempts are not
replayed under another spelling or in a follow-up. A later reader import is still
available from the Library. Zero phrase matches does not mean the opinion was
unavailable. Check the final result and verify the relied-on passage directly.

Manual opt-in examples:

```bash
open-law-lens extract-case "11 Cal.5th 614" --recover-official
open-law-lens extract-case "11 Cal.5th 614" --recover-official --find "beneficial relationship"
open-law-lens extract-case --cluster-id 6240402 --recover-official
```

For a focused recovery attempt (including import), use the same service directly:

```bash
open-law-lens recover-scholar "11 Cal.5th 614" \
  --citation "11 Cal.5th 614" --case-name "In re Caden C."
```

`open-scholar-browser` and `import-scholar-clipboard` remain available for
manual clipboard workflows. `import-scholar-clipboard` reads only the regular
clipboard (preferring `wl-paste`, falling back to `xclip`/`xsel`, capped at
8 MiB, never printing its contents), cleans browser/account chrome, requires an
exact official-citation match and qualifying official pagination, and persists
with `source_provider: google_scholar` and `retrieval_mode: browser_clipboard`.

The deterministic sequence scopes the exact target frame and selected tab,
classifies the selected document contextually, matches exactly one corroborated
result, opens it with an exact semantic action, and uses targeted `Ctrl+A`/`Ctrl+C` on
the exact numeric `window_id`. The bounded MCP client can check readiness, list
windows, inspect the exact window and return focus to the originating window.
It reads all continuation pages of the same snapshot within fixed limits before
choosing a result. It does not follow spill-file paths; a stale, truncated or
incomplete tree fails as an inspection problem. Screenshots, pointer clicks,
typing, scrolling, dragging, setup operations, and other keys are denied.

### Contextual barrier classification

Barrier detection never scans the whole document for bare trigger words.
Instead, a pure classifier (`classify_page`) inspects only the selected
document's own structure and returns one of `search_results`, `opinion`,
`challenge`, `no_results`, `missing_page`, or `unknown` with a stable reason
code. A challenge (CAPTCHA, robot check, unusual-traffic check, required
sign-in, consent interstitial) is recognized only through bounded, coherent
evidence — a challenge-specific page title, heading, short notice, or visible
modal containing a complete challenge phrase, paired with a required control
(a checkbox or challenge-labeled button) in the same verified frame. Ordinary
opinion prose, quotations, footnotes, headings like `CONSENT`, search-result
snippets, and the optional signed-out `Sign in` link can therefore never block
a recovery, even when they contain trigger words such as `consent` or `sign
in`. A genuine challenge overlay takes precedence and is always left visible
and untouched. An incomplete or unrecognized tree keeps polling within the
deadline and then reports a load/inspection failure — never a claim that no
official copy exists.

### Truthful outcomes

Recovery outcomes carry the failed `stage` and a stable `reason_code`
(for example `challenge_captcha`, `challenge_traffic`, `challenge_login`,
`challenge_consent`, `no_matching_result`, `ambiguous_results`,
`identity_mismatch`, `inspection_incomplete`, `page_load_timeout`,
`copy_failed`, `validation_rejected`, `persistence_failed`,
`reextract_failed`, `cancelled`, `busy`) through the recovery result, service
result JSON, CLI warnings, and GUI status. A single presentation mapping
drives both surfaces, and the GUI modal distinguishes **Scholar Access
Blocked** (a real challenge was detected), **Scholar Copy Rejected** (a
candidate was copied but failed validation), **Scholar Recovery Failed**
(load, inspection, copy, storage, or unexpected failure), **No Matching
Scholar Copy Found** (the bounded search genuinely found no qualifying
match — not a claim of global nonexistence), and concise cancellation/busy
status without a false not-found warning. **Scholar Browser Recovery Unavailable**
identifies desktop prerequisites (such as GNOME exact-window focus, accessibility,
keyboard, browser, clipboard reader or runtime); it does not suggest reinstalling
an extension for later page, validation or storage failures. If the desktop check
fails, recovery opens no browser, sends no keys, and imports nothing. The baseline
reader remains offered whenever it is available.

Recovery queries carry an explicit identity. When the official citation is
known, the Scholar search and the opened-opinion corroboration use that exact
citation, unchanged. When no official citation is known (for example a recent
slip opinion), the free-form query is never treated as a citation: recovery
requires the exact normalized case name plus a docket/case number (preferred)
or a filing year, and builds exactly one search as the quoted exact case name
plus that discriminator. Before the search, a California appellate case
number is enriched from trusted cluster fields and from URL-like fields of the
already-fetched raw opinion metadata (for example `F084030` from a
court's `download_url`); opinion text is never scanned, and enrichment
failure degrades to the filing-year path without a second search. The
selected result must be unique and corroborated from its own primary
reporter/court metadata — never from a snippet, the search box, or another
result: for citation-less recovery that metadata must parse as an official
California reporter citation (which excludes same-title same-year results
from other states, such as an `In re E.C.` Ohio decision), and must carry the
docket or, when the metadata omits the docket, the filing year. Two
qualifying results are never resolved by guessing. A narrowly bounded exception
handles docket-specific searches when CourtListener dates a later order rather
than the original published opinion: after verifying the exact quoted-name-plus-
docket search URL, one unique exact-title official-reporter candidate may be
opened despite a missing/different metadata year. It must then confirm the exact
docket in the opened front matter before copying; a year match cannot substitute.
Conflicting metadata dockets and ambiguous candidates still stop recovery.

Result parsing uses only the first primary metadata text node, excluding title
link descendants and subsequent snippets even without a leading ellipsis.
Opened front matter is traversed in document reading order, not Firefox's
breadth-first snapshot order, so nested caption/docket links are inspected before
the body within the existing 48-node/600-character bounds. The opened opinion is then
revalidated against the same identity from bounded front-matter text — exact
normalized title, the official citation selected from the result metadata,
and the docket when the identity carries one, otherwise the filing year — and
the import validator requires the copied opinion's derived citation to equal
the selected citation before any Library or Research Cache write. Missing
identity data returns `not_found` without opening a browser at all. The
existing import validator remains the final gate; missing identity,
ambiguity, mismatch, or failed validation performs no Library or Research
Cache write.

Use `open-law-lens setup-browser-recovery --check` for read-only local readiness;
add `--json` for a shareable redacted report. On GNOME Wayland, run
`open-law-lens setup-browser-recovery` in the desktop session and consent if
needed. On GNOME Wayland the **Linux Computer Use Window Control** Shell extension
must be active; signing out and back in may be needed after installation. A later
copy may still need separate portal consent. See the
[browser recovery checklist](source-install.md#standalone-computer-use).

Recovery opens a **visible** default-browser window and leaves the browser open
on the imported opinion for transparency. If a CAPTCHA or robot check appears,
the command reports `blocked` and leaves the challenge visible rather than
attempting to solve it. A copied but invalid opinion is rejected without
touching the Library or Research Cache, and the CourtListener/slip baseline
remains available. The cross-process recovery lock is held from before the
browser job through clipboard capture, validation, and persistence, so a
concurrent recovery can never replace the clipboard mid-flight; around the
copy, the selected document and Scholar case URL are revalidated and the copy
target is confirmed to be document content rather than an editable
address/search field, failing safely otherwise. The clipboard read itself is
time- and size-bounded: a stalled reader is terminated at the deadline instead
of blocking forever. Cancellation is honored before persistence, and a
post-persistence Library readback failure reports that the copy was saved but
could not be re-verified — never not-found, and never a second search. External research writes to an isolated disposable cache —
under the private runtime workspace — so the next normal Open Law Lens launch
still shows your unchanged Research Cache sidebar, while validated official
opinions remain in the durable Library.

## Prior Brief quality and search coverage

Prior Brief answers locate or recommend documents, not independently verified current law.
The default distinguishes document lookup from research/comparison. For a request
such as “find the most recent brief arguing X,” it starts with a short substantive
newest-first search, verifies the newest plausible match, and stops once no
plausible newer retrieved candidate remains unresolved. Normally only one search
and up to two gap-driven refinements are needed; further searching requires a
specific uncertainty that could change the selected document. Exact wording is
required only when expressly requested. Different legal duties remain distinct.
The answer should be one linked title, document type/date, and a sentence or two
explaining the match—not a ranked survey or unsolicited current-case comparison.
Tied/uncertain dates may require limited alternatives; file-date fallbacks remain
explicit, never represented as filing dates. An attached fact pattern is read only
when needed for the requested lookup or comparison. Full-source verification is
still required; this is a prompt-level stopping rule, not a hard tool-call cap or
a guaranteed latency bound. No model/reasoning setting is changed.

For research/comparison, the default ranks direct briefing first, attributes advocacy, distinguishes
child/adult/nondependent contexts and trial burdens from appellate review, requires
complete selected-source inspection, and limits exact linked quotes to 2–10 words.
Temporary extractions are permitted only inside the disposable agent workspace.
The shipped Prior Brief default fetches each selected document once with
`extract-brief --output-dir`, then reads every source part in manifest order before
reliance; metadata and grep are not full inspection. Long-source delivery is
lossless and bounded, not an automatic summary or a claim of source-token savings.
Searches should be short and gap-driven; `--match any` ORs individual tokens,
including split citation numbers. Prefer `all` or a specific `phrase` search.

`search-briefs` retains its existing results and returned `count`, adding the
effective `limit` (clamped to 1–100) and `has_more`. An extra query row determines
coverage without being returned. `has_more: false` means all matches **for that
query**, not all relevant archive documents. No automatic pagination, reindexing,
ranking change, or schema migration is involved. Python callers can use
`PriorBriefLibrary.search_page()`; `search()` still returns the same list shape.

Prior Brief instructions now belong to `.pi/skills/prior-briefs/SKILL.md`.
No historical or customized prompt is upgraded or interpreted on load; all old
prompt values survive as inactive compatibility data. No deployment step rewrites
`config.json`. Reload application code and launch a new Agent session to receive
the app-owned instructions; existing sessions are unchanged. Instruction
requirements are not runtime enforcement: see
[Prior Brief acceptance results](prior-brief-quality-acceptance.md) for
observed behavioral failures and validation limits.

## General Law quality validation

The preloaded skill remains the single workflow authority. It requires
issue-specific, gap-driven research, independent verification of statutory
incorporation steps, explicit treatment of adverse passages and amendments,
and separation of express text/holdings from analogy and proposed inference.
The mandatory published-case floor and single Scholar recovery remain intact.
No model profile, launch interface, database schema, or private setting changes
are required. Newly launched Agent sessions receive the updated skill; existing
sessions do not. See [acceptance results](general-law-quality-acceptance.md)
for checks performed and remaining quality/efficiency validation.
