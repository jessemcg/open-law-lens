# Main reader: authority formatting

## Contract

The case worker resolves headings in each final opinion, after indexing notes. Intervals are half-open Unicode character offsets, not bytes. Matched source ranges are transient and tied to their display text. They do not select an edition or change paragraph breaks. No new inference runs on regrouped or flat sources, preformatted HTML, basic external HTML or slips. An existing heading can remain bold even where the evidence would not justify adding one.

For example, `B.` followed by a blank line, *The Next Issue* and substantive prose can become one `B. The Next Issue` entry. The label and title receive separate bold ranges. Only the interior separator shrinks. For `1. First Topic` and `2. Second Topic`, the resolver requires sibling and body evidence; a new parent between them breaks the run. Outline adds its opinion indentation only after resolution. Neither reporter tokens nor the gap in `(example )` is removed by a heading or spacing tag.

Subdivision publication uses the original marker match. Under `(a)`, a printed `(1)` gets three bold characters even when the menu shows `(a)(1) Example`. A rule heading like `(a) Notice` can include the caption when body text follows separately. The menu does not need to open.

## Local comparison against 5787f65

Two runs used the same unchanged database (SQLite read-only immutable URI, query-only connection, no access updates). Input was limited to cases, their opinion records and the statute/rule research-set payloads. No brief or answer payloads, replacement texts, network calls or slip fallback. The normal `reader_opinions` selection took 503 sections from 488 cases / 596 stored opinions before fallback. Counts below are presentation results, not a census of all true headings.

| Provider | Sections | Added level 1 | 2 | 3 | 4 | Joined level 1 | 2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CourtListener | 404 | 150 | 110 | 40 | 14 | 115 | 8 |
| Scholar | 99 | 48 | 41 | 12 | 0 | 32 | 0 |

- 3,585 → 3,864 case-heading rows. 415 additions; 155 joins, including 136 that combined two old headings and 19 that extended a label to a previously plain caption. All 3,598 original spans retained coverage, excluding reporter tokens. All heading rows landed on bold text. Review of additions by source and level found no obvious citations or ordinary body paragraphs; short names, sentence-like emphasized titles and ambiguous numbering remain judgment calls. No candidate-count target was used.
- Identical comparison digest across reader text, authority identity including edition fingerprint, section boundaries, reporter metadata, links, footnote indexes, italics, pagination mode and eligibility/reason, and enactment Outline labels, depths and destinations. All 165 single-space gaps in 39 sections received the spacing tag, without changing text. All 48 accepted subdivisions in two statutes and one rule retained printed `(` anchors. This is a small enactment sample, not independent verification against official editions.
- **Separate defect:** seven existing page-marker ranges in normalized quote stacks still do not match their printed tokens. The marker metadata and text were identical before and after, so there were no new mismatches. This change does not repair those offsets or rely on them to prove a heading.

## Checks

Tracked-source disposable checkout, paired `project-env` source/environment overrides, temporary HOME/XDG/application state, live local GNOME session. 241 focused unittest checks passed (199 formatting, extraction, outline, spacing, footnotes, citation, highlight, passage and This Document checks; 42 reader payload and integration checks). `git diff --check` passed.

`tests/preview_reader_navigation.py --auto` passed, including navigation across document types. `--authority --auto` and `--authority --auto --narrow` passed at reader widths 744 and 404 px. The native preview checked bold coverage, unchanged visible text, 26 literal Find hits including the space, gap width at most one pixel, no break before the closer, preserved selection, 8 px alignment or end clamp, rapid replacements and subdivision rebind. Linux Computer Use confirmed the displayed split heading and single menu row at normal and narrow widths. Jump measurements used GTK row activation; physical pointer/keyboard delivery was inconclusive. The narrow preview emitted a GTK snapshot warning about an unallocated GtkGizmo; its geometry and tag assertions passed.
