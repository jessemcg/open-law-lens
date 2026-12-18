# One Law conversation

Choose **Law** (Ctrl+Q) and ask a question. “What did this court hold?” uses the displayed edition. “Which cases establish the rule?” calls for research, even with an opinion open. “Where did I last argue this?” asks about prior advocacy. These are examples for the answering model, not keyword rules. For a different source, start a new question. A live follow-up stays with the same source and model. Search Briefs is still local search, not an Agent launch.

## Submission and binding

The window captures the literal question, successfully displayed authority if any, library handles, settings and Law assignment before asynchronous work. The authorized provider/model is pinned at preflight; absent effort inherits Pi's setting. The historical `research_cache` and `prior_briefs` assignments do not choose a model. A settings change while opening invalidates the request. Reader navigation alone does not. The brief index is synchronized and copied **at selection**, not at submission.

The wrapper accepts `law_session:law`. It stages the shared system prompt, three hidden skill files and Legal Researcher privately. There is no question argument for Pi to process if the gate fails to load. The extension verifies the staged choices using Pi's skill loader, completes a readiness handshake, then sends the question and limited reader metadata as data. Pi's `--tools read,bash` sets a ceiling, not the opening tool set: the gate activates only `read` before sending anything. General discovery, MCP, slash expansion and prompt templates are not selection mechanisms.

The first assistant message must contain exactly one tool call, a full `read` of an advertised path. The gate checks the call ID, arguments, actual file and complete native result before requesting preparation. A partial, missing, parallel or mismatched call fails the conversation. The returned tool result contains the chosen instructions and source context in the same Pi run. There is no fallback corpus, classifier or second answer process.

| Skill | Preparation and tools | Finished metrics selection |
| --- | --- | --- |
| `law-question` | Require the CourtListener token, include Legal Researcher, allow direct research commands and reads of staged results. | `law` |
| `this-authority` | Require the captured edition. Export only its manifest, metadata and text parts. Read only; no Bash. | `research_cache` |
| `prior-briefs` | Synchronize the captured library and back it up privately. Search, extraction and live source links use that snapshot. | `prior_briefs` |

## Boundaries and failure handling

`open_law_lens/law_session.py` owns a one-launch Unix socket (0700 directory, 0600 socket), separate from live follow-up. Versioned newline JSON requests require a random nonce; frames are limited to 64 KiB. Startup, selection and preparation have separate deadlines. Only the skill name is accepted for selection, never model-supplied paths or commands. The worker returns execution settings separately from model-visible context. Never log frames or include credentials in prompts, errors or metrics.

Publication checks the live controller identity and settings on GTK's thread. Replacement, close, disconnect and timeout invalidate pending work. Unbound output cannot become a saved answer. The established mode drives completion, provenance and navigation. The passive collector keeps `law_session` in both headers and records a validated selection only at finish, including subsequent live turns. Metrics availability is not a prerequisite.

The gate restricts reads to regular source-specific files, not the workspace generally. Bash uses a fixed spawn hook and `open_law_lens/law_command.py` to parse one direct CLI invocation. It never evaluates the model's shell text. Use new direct children of the workspace for `case-*` or `brief-*` exports and `research-*.json` captures. This is a tool boundary, not an OS sandbox against other processes running as the same user.

## Offline checks

Use the paired disposable project/environment overrides in the workspace instructions, temporary HOME/XDG and Pi directories, and synthetic inputs. Run `tests/test_law_session.py`, the wrapper and workflow contract tests, and the GTK composer and authority previews. Set `LENS_OFFLINE_PI=1` for `tests/test_law_session_pi.py` with installed Pi and the sibling metrics checkout. It uses a scripted localhost provider and a PTY to check provider-visible tools, selection, follow-ups, denied calls and optional metrics. It does not measure real-model judgment or latency.
