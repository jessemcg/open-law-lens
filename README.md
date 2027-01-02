# Open Law Lens

<img src="open-law-lens-icon.svg" alt="Open Law Lens icon" width="128" align="right">

A Linux desktop app for reading and researching California legal authority.
Uses [CourtListener](https://www.courtlistener.com/), a project of
[Free Law Project](https://free.law/about/), for case lookup and research,
and the [Pi coding agent](https://pi.dev/) for optional AI questions.

- Look up California cases, statutes, and Rules of Court in a focused reader.
- Keep authorities, highlights, saved answers, and named research sets locally.
- Search your own prior briefs and read linked quotations in context.
- Ask AI research questions, assess supplied facts, or check opposing appellate arguments against authority and the available record.

## Install

Open Law Lens is intentionally distributed as source rather than a Flatpak or Debian package so that it can be easily modified by a coding agent.
The installer has been tested with Ubuntu and Fedora.

With `curl` installed, run as your normal user—not with sudo:

```bash
curl -fsSL https://raw.githubusercontent.com/jessemcg/open-law-lens/main/scripts/install-bootstrap.sh | bash
```

Installs the latest `main` code into `~/OpenLawLens` and asks before installing
missing dependencies. Settings and research use per-user XDG storage, outside the
editable checkout. Open Law Lens installs fully without Pi or an AI account.

### Optional: Zen Companion

For automatic Google Scholar and LegInfo recovery, follow the [Zen setup guide](docs/zen-companion.md). The installer includes `~/OpenLawLens/extensions/open-law-lens-zen.xpi`, also available as a [direct download](https://github.com/jessemcg/open-law-lens/raw/refs/heads/main/extensions/open-law-lens-zen.xpi). No Pi or desktop-control tools are required.

**The add-on is unsigned.** Allowing unsigned add-ons affects the entire Zen profile. Consider a dedicated research profile. CourtListener, saved opinions, direct statute lookup and manual imports work without the add-on.

[Installation options, troubleshooting, and removal](docs/source-install.md)

## Update

In **Settings → App updates**, choose **Update** to check GitHub without closing the app. If a compatible update is available, choose **Update and restart** after finishing your work. For older installations and interrupted updates, see [source installation](docs/source-install.md#update-the-public-installation).

## Uninstall

### Uninstall Open Law Lens

Close the application and embedded sessions, then run:

```bash
"$HOME/.local/bin/open-law-lens-uninstall" --purge
```

Review what will be deleted, then press **Enter** once to uninstall (or **Ctrl+C** to cancel). No paths to type. Settings, library, research, prior briefs, saved answers, sessions, Pi and shared packages stay. Then use **Install** to fetch the current `main`. For an earlier partial removal, see [removal](docs/source-install.md#removal).

### Uninstall Pi

Run its official installer and choose **Uninstall Pi**:

```bash
curl -fsSL https://pi.dev/install.sh | sh
```

Pi may also serve other apps; removing it disables their Pi features, including
Open Law Lens's AI questions. Pi credentials and saved sessions are retained.

## Get started

Launch **Open Law Lens** from your applications menu or run `open-law-lens app`.

Get a [CourtListener API token](https://www.courtlistener.com/profile/api-token/)
and save it in the app menu under **Settings**. Enter a case citation such as
`11 Cal.5th 614`, a qualified statute such as `Welf. & Inst. Code, § 300`, or
`Cal. Rules of Court, rule 8.1115` to look up authority.

For optional AI features, open Pi and use `/login` to enter an API key or sign in.
In **Settings → Agent Model**, choose a default model and thinking effort for
new sessions. In **Law** (`Ctrl+Q`), ask about governing law, the displayed
document, or your own prior arguments. **Skill Selection** receives your question
and a public title/citation or generic document label. **This Document** sends the
full displayed text, including a displayed Statement of Case and Facts or brief,
to the answering model. **Law Question** researches law; **Prior Briefs** searches
your archive. Each task can use a different
profile. Follow-ups stay with the answering model. **Search Briefs** (`Ctrl+S`) stays local.
See the [user guide](docs/user-guide.md) for research, prior briefs, and reader tools.

AI questions may send selected facts and research to your chosen provider and
may incur charges. Check confidentiality terms before using sensitive material;
verify answers, quotations, and current law against the sources.

## License

See [LICENSE](LICENSE).
