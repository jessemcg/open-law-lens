# One Law input, two independent model assignments

**Law** (`Ctrl+Q`) sends a new question to **Skill Selection** and starts one answering conversation. A follow-up goes straight to the original answering session, even after changing settings or navigating the reader. Search Briefs remains local.

## Model settings

Choose Quick Review or Deep Review under Settings → Agent Model. Set its provider/model and optional thinking effort and check its tasks. A task belongs to at most one profile. Unassigned tasks and profiles set to Use app default inherit Default. The old `law` assignment now controls Law Question only. Previously saved `research_cache` and `prior_briefs` assignments become active again. No settings migration or automatic profile assignment occurs.

| Task | Stored task and metrics key | Role |
| --- | --- | --- |
| Skill Selection | `skill_selection` | Pick the single best fit, even on mixed or borderline questions. |
| This Document | `research_cache` | `this-authority`: interpret only the captured reader text, including an opinion, statute, rule, Statement of Case and Facts, report, brief or saved answer. |
| Law Question | `law` | `law-question` plus Legal Researcher: research governing law using CourtListener and scoped evidence. |
| Prior Briefs | `prior_briefs` | `prior-briefs`: search and compare the attorney’s own prior work in an indexed snapshot. |

## Submission and privacy

The window captures the original question, displayed document, source handles and settings before asynchronous work. One authorized model catalog is used to check the selector and then only the selected answering profile. A missing or unauthorized model stops the request; there is no silent substitution. Replacement, settings changes and window closure invalidate pending work. Reader navigation alone does not change the captured document.

The selector is an ephemeral Pi print process with no tools, MCP, live bridge, automatic extensions, skills, context files, prompt templates or saved session. It receives the literal question and the displayed public authority title/citation or a generic private document label, if available, via stdin. No document text, brief index, case facts or previous answers are attached. The question itself may contain private information. Both stages may incur charges and may use different providers. The selector has a 60-second deadline and is terminated on cancellation. Only a single normally completed assistant reply containing an exact supported skill ID is accepted. No model-supplied path, command, summary or transcript is forwarded.

The answering wrapper stages the shared system prompt and only the selected instructions. The mandatory extension authenticates to a per-launch socket (0700 directory, 0600 socket, random nonce, 64 KiB frames). The worker accepts only the preauthorized skill. Before the first answering request, it prepares only that source and supplies context and execution settings separately. The original question is sent literally; Law Question also gets reader metadata to resolve references such as “is this case still good law?” A null reader cannot identify a case or client. No question argument is supplied if the gate fails to load.

The reader uses only `read`. Research and prior briefs also have scoped `bash` via `law_command.py`, never arbitrary shell evaluation. Credentials do not enter the prompt. Document quote navigation stays pinned to the original edition. For private reader documents a saved quote can be revalidated by opening the identical document immediately before reopening its answer. No private document path or body is stored in the source identity. Brief links use the same frozen database as retrieval. Unbound or incomplete output cannot be saved. This is a tool boundary, not an OS sandbox.

The composer shows selection progress. Terminal shows the chosen workflow and live answering session; Answer opens on completion. Router failures leave the previous answer intact. The optional sibling PiRunMetrics observer records selection independently from answers and follow-ups. Historical `law_session` records are not rewritten.

## Offline checks

Use a tracked-source-only disposable checkout and paired disposable environment as described in AGENTS.md. `tests/test_law_session.py` tests validation, timeout, cancellation, binding and source boundaries. With installed Pi and a disposable sibling PiRunMetrics checkout, set `LENS_OFFLINE_PI=1` for `tests/test_law_session_pi.py`. Its scripted localhost providers exercise separate model identities, all three answers, denied calls, follow-ups and optional metrics. `tests/preview_settings.py --auto` and `tests/preview_this_authority.py` exercise synthetic native GTK settings, routing, reader navigation and follow-ups. No paid model judgment or latency is measured.
