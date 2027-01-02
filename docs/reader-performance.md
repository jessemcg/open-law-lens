# Reader performance: text before formatting

Measured on `work`, 2027-01-01, GIL-enabled managed Python 3.13.12, native GTK on the local GNOME session. These are synthetic local measurements, not production percentiles, physical keyboard latency or retrieval performance.

## Reader contract

- Navigation owns Find. A guarded continuation (including synchronous sidebar selection) keeps the request; a new selection or traversal cancels it. The last insertion or stable shared document enables ordinary Find. An edition replacement discards the previous offsets. Delayed Find and painting have separate revision and buffer guards. Matches stay complete, but only the current hit and one screen of overscan around the viewport are tagged. The Find overlay keeps its position; its height is reserved while open so it cannot conceal the first line.
- `reader_opinion_displays()` extracts each candidate once in a selection. Library JSON readback, stored-display fallback, quality assessment, case identity and persistence remain independent of the reader. Only the chosen raw field and extraction flags go to the extraction worker. No read transaction is held across the call.
- The parent builds a stable case core, then overlaps 8,000-character GTK insertions with annotation. Opinion-local citation contexts and occupied note spans stay local; italics use the joined string. Only identical full-string scans share published-slip matches. The literal `___` guard does not alter the regex. Core styling and annotations join once before publication of history, pinpoints, This Document and quality status. A failed annotation preserves the core and indexed footnotes, with a warning. A failed extraction is not a verified display. Prepared case replay skips both jobs. Shared document annotation preserves the original declaration text and rendered offsets.
- Each window owns two lazy private pipe lanes, not a common FIFO. Threshold: 16,384 characters, or any annotation containing `___`. Each lane has one running job and one replaceable pending slot. Obsolete work has a 100 ms grace period before retirement. Startup handshake: 5 s; job: 30 s. Child termination and reaping stay off GTK. A broken transport retries just the pure job in a background thread; two consecutive failures disable that lane. A job timeout is not retried. The fallback does not isolate the GIL, and, unlike a child, Python thread work cannot be forcibly stopped. No new public command, configuration, cache format, credential or network access.

## Reproduction

Use disposable tracked-source trees, one at `ac6b2b7` plus the benchmark script and one with the changes. For each use the absolute `UvEnvironments/project-env` helper with `--project /absolute/temp/source --environment /absolute/temp/env` before `sync OpenLawLens` or `run OpenLawLens python ...`. Run the test interpreter with temporary HOME, XDG config/cache/data/state and synthetic Lens paths; retain the live GNOME display, session bus and runtime directory. Use `G_DEBUG=fatal-criticals`. Do not run in the installed checkout. No live site, Zen pairing, model, real library or other host is required.

Run `tests/preview_reader_performance.py --runs 20 --fixtures reference,long,short,medium,dense,placeholder,multi,statute,rule,delay,replay,switch`. Add `--baseline` only in the original tree or `--threads` to disable the CPU children in the new tree. `--manual` leaves the synthetic window open with Find closed for shortcut testing. `--no-paint` is a diagnostic for suspended frame delivery only; it measures tag presence and **must not** be reported as painted latency. Only the preview emits monotonic, content-free timings. The baseline reference was run separately from the rest of the baseline. Early interrupted runs during screen lock and diagnostic tag-only runs are excluded below. The displayed tables use completed frame-clock runs.

The reference reconstructs the planning dimensions (116,618 rendered characters, 15,184 `e` matches), not the unavailable original wording. The second long fixture has 116,232 characters and 21,239 matches. Short/medium use 3K/30K input slices, dense has 1,100 case citations, placeholder adds a real published-slip citation, and multi has two writings. Statute/rule use 58,256 characters each. Delay is a mocked 60 ms rule lookup. Replay starts the retained long payload. Switch selects long 20 ms after placeholder text is available; only the staged worker version consistently has a still-running scan then. The baseline and thread runs cannot always dispatch the switch while the old scan holds the GIL. Case inputs come from synthetic SQLite with a stubbed fetch; slip and external retrieval are excluded. The fixtures are repetitive: regex timing depends heavily on wording. Do not compare these absolute baseline values directly with earlier prototype timings.

## Results

Milliseconds, **median/p95** (nearest-rank p95, 20 warm samples per cell, run 0 excluded). Each cell below is **first paint · searchable · finished**, relative to selection. Paint is the first frame-clock `after-paint` with inserted text, not compositor scanout. Searchable means the full buffer is available, not that a query was retained on the baseline. Finished is the final case callback or shared annotation application, not later outline population. Paint can come after completion on short reads.

| Fixture | Original | Staged threads | Staged workers |
|---|---|---|---|
| Reference | 993.3/1020.0 · 1017.9/1042.1 · 1020.2/1044.3 | 83.5/93.4 · 101.8/104.3 · 107.3/112.7 | 54.4/55.8 · 72.6/73.8 · 78.1/79.6 |
| Long | 1463.2/1485.4 · 1479.4/1511.2 · 1481.5/1513.4 | 79.9/87.3 · 95.2/96.2 · 101.3/102.5 | 54.0/55.6 · 69.4/71.8 · 75.7/77.6 |
| Short | 47.1/59.8 · 39.9/42.1 · 41.3/43.5 | 8.1/21.9 · 4.6/5.3 · 6.1/7.0 | 19.9/20.9 · 4.5/5.3 · 6.3/7.2 |
| Medium | 389.8/398.7 · 382.0/389.1 · 384.1/392.2 | 34.0/38.8 · 26.0/28.2 · 30.3/32.4 | 20.2/31.7 · 20.2/22.1 · 25.4/26.9 |
| Dense | 359.5/371.2 · 376.0/397.0 · 456.9/482.7 | 100.7/110.0 · 119.5/121.6 · 206.4/213.2 | 58.1/65.2 · 81.0/83.6 · 179.6/181.7 |
| Placeholder | 1481.5/1520.1 · 1500.0/1545.1 · 1502.1/1547.3 | 757.7/769.3 · 771.5/790.1 · 778.7/796.7 | 54.8/59.9 · 70.1/72.7 · 756.5/789.5 |
| Multi | 1474.7/1494.6 · 1482.5/1510.2 · 1484.8/1512.3 | 77.8/86.7 · 94.2/96.4 · 101.2/102.9 | 52.9/54.5 · 68.9/72.5 · 75.3/78.7 |
| Statute | 699.6/718.1 · 697.8/716.5 · 808.4/822.5 | 18.4/20.7 · 2.7/3.1 · 33.6/37.4 | 14.8/17.8 · 2.9/3.5 · 20.9/22.5 |
| Rule | 695.8/706.9 · 693.8/704.9 · 803.9/814.0 | 18.8/22.0 · 2.8/3.2 · 33.7/37.9 | 13.3/17.9 · 2.8/3.1 · 20.6/22.5 |
| Delay | 104.8/107.2 · 102.4/105.0 · 108.0/110.9 | 71.6/79.3 · 63.2/64.0 · 74.3/76.1 | 71.1/73.9 · 63.0/65.2 · 73.4/75.4 |
| Replay | 10.6/17.3 · 36.6/39.3 · 38.8/41.5 | 16.8/19.3 · 29.7/31.2 · 36.5/39.0 | 16.1/19.7 · 30.5/32.5 · 37.7/40.4 |
| Switch | 1463.4/1479.3 · 1481.5/1493.4 · 1483.7/1495.5 | 84.4/87.0 · 94.6/98.3 · 101.2/105.9 | 50.3/56.1 · 67.6/70.4 · 190.8/198.9 |

Maximum gap per sample at a 5 ms GTK heartbeat. Last three columns are worker mode only: real Ctrl+F **handler** invocation to focused editable entry, later of edit start or buffer readiness to first frame with the current tag, and synchronous Next cost. The handler was scheduled after a 10 ms timeout following load dispatch. The reference reached focus at 12.0/12.4 ms from selection. The previous version lost the pending reference query on all 20 warm selections. Both staged modes retained queries throughout the matrix.

| Fixture | Original gap | Thread gap | Worker gap | Focus | Match frame | Next |
|---|---|---|---|---|---|---|
| Reference | 475.0/983.8 | 42.3/58.5 | 9.6/10.8 | 0.4/0.7 | 14.2/17.5 | 0.6/0.7 |
| Long | 748.3/1447.7 | 47.8/55.7 | 9.2/10.8 | 0.4/0.6 | 14.0/17.2 | 0.7/0.8 |
| Short | 21.2/37.9 | 5.5/6.4 | 5.7/6.2 | 0.4/0.6 | 9.0/12.3 | 0.8/1.0 |
| Medium | 362.7/373.6 | 10.7/20.9 | 5.8/6.8 | 0.4/0.6 | 15.0/17.0 | 0.7/1.0 |
| Dense | 138.4/284.8 | 55.0/66.3 | 7.7/9.7 | 0.4/0.7 | 11.9/17.5 | 0.3/0.5 |
| Placeholder | 725.2/1449.1 | 719.8/742.5 | 8.9/11.1 | 0.4/0.6 | 8.3/14.3 | 0.8/1.0 |
| Multi | 696.3/1040.9 | 40.8/49.4 | 8.5/11.2 | 0.4/0.6 | 13.0/16.9 | 0.8/1.0 |
| Statute | 698.3/716.9 | 17.1/19.6 | 6.0/6.7 | 0.2/0.5 | 3.2/15.1 | 0.7/1.0 |
| Rule | 694.4/705.6 | 17.6/20.6 | 5.5/6.9 | 0.3/0.4 | 4.1/15.1 | 0.7/0.8 |
| Delay | 44.8/47.6 | 9.4/12.1 | 7.9/11.4 | 0.4/0.7 | 7.6/11.0 | 0.1/0.2 |
| Replay | 5.4/5.9 | 5.9/7.5 | 5.8/7.7 | 0.2/0.5 | 5.9/16.1 | 0.7/1.0 |
| Switch | 750.4/1445.0 | 47.5/51.2 | 9.1/10.7 | 0.4/0.6 | 9.3/16.5 | 0.8/1.1 |

Cold reference samples (one per mode, not percentiles), paint / searchable / finish: original 1000.4 / 1031.4 / 1034.5 ms, threads 93.1 / 114.4 / 122.7 ms, workers 117.9 / 133.8 / 194.0 ms. Child launch through handshake was 59.9 ms extraction and 59.5 ms annotation; the second overlaps insertion. Warm reference extraction completed at 35.1/36.9 ms, core callback at 42.1/44.8 and annotations at 76.2/77.7. Median parent send / receive after readability was 0.070 / 0.084 ms for extraction, 0.112 / 0.029 ms for annotation, not total IPC wall time. One extraction per single opinion instead of two; two instead of four for multi. No extraction or annotation job on case replay. Combined child PSS sampled after each run peaked at 37,603 KiB, 36,082–36,280 KiB during switches, at most two children. Obsolete slow scans can cost a replacement startup in the **finish** column but not a shared-queue wait for text.

## Checks and limits

The warm searchable and match-frame targets were met on these fixtures with workers. The cold sample was below 250 ms; one sample cannot establish a cold p95. Threads alone missed the 100 ms searchable goal on reference, dense and placeholder. The real-placeholder regex can still dominate final decoration. Replay first paint was not consistently faster. GTK frame timings include scheduling and layout noise. Linux Computer Use confirmed the focused entry, counts, viewport highlights and first line below the overlay. Targeted ydotool Ctrl+F from the viewer did not visibly open the overlay despite a successful delivery report (Alt+F4 also had no visible effect). End-to-end physical shortcut delivery and its 50 ms target remain unverified; handler timing is not a substitute.

572 focused tests passed; changed Python files compiled and `git diff --check` passed. The focused run emits a pre-existing SQLite ResourceWarning traced to `tests/test_lookup_efficiency.py:61`. The native history, navigation and race previews exited successfully under fatal GTK criticals. The interactive footnote preview reached its READY assertions (replacement, Find, saved highlight and hidden stars) before intentional timeout; manual click/copy was not tested. No worker remained after shutdown. The live document portal retained mount ID 4736.

`test_reader_find` checks coalescing, buffer replacement, Escape, navigation and viewport deltas. `test_reader_processes` exercises private reuse, transport fallback, startup and job hangs, stale/queued cancellation, range rejection, close and reaping. `test_reader_staging` checks selection, stored fallback, scan counts, per-opinion offsets, typed links and completion order. A separate original-versus-new comparison matched all nine synthetic display/payload/pinpoint digests across single, multiple and malformed examples and CourtListener, Scholar and slip modes. `preview_reader_races.py` holds stages, tests A→B→A/C, typing, Escape, scrolling, edition replacement, guarded errors, clear, settings, update blocking and close. History, navigation and footnote previews cover retained payloads, positions, saved quotes, Markdown and markers. These tests use mocked retrieval and synthetic storage only. No live update/restart, installer, provider, production database or profile was exercised.
