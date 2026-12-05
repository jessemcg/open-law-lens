# Source installation

[User guide](user-guide.md) · [Development](development.md) ·
[Storage contract](portability.md) · [Current validation/publication status](source-install-validation.md)

## Install

Run as the normal desktop user, never root:

```bash
curl -fsSL https://raw.githubusercontent.com/jessemcg/open-law-lens/main/scripts/install-bootstrap.sh | bash
```

The command becomes usable with these files only after publication to the public
repository's `main` branch. This initial `curl | bash` trusts streamed repository
code. Subsequent installer/Pi files are downloaded completely before execution;
a failed or partial download is never executed. Download-first avoids executing
the initial stream (it still trusts repository code):

```bash
python3 scripts/print-install-command.py --download-first
python3 scripts/print-install-command.py --downloader wget
python3 scripts/print-install-command.py --download-first --downloader wget
```

Those commands print, but do not execute, the alternative one-line commands.
For a locally downloaded complete checkout, `bash install.sh` runs the same engine.
No Focus, RecordPrep, UvEnvironments or other sibling checkout is required.

## Platforms and native dependencies

Initial platform policy: mutable Ubuntu 24.04/26.04 or compatible Ubuntu bases,
conventional Fedora 43/44 or compatible bases, x86_64/aarch64. Immutable/rpm-ostree
systems and unsupported bases/architectures are rejected before application changes.
This is a support target, not a claim of full graphical certification on every base.

The engine previews apt/dnf transactions and asks before sudo. It refuses package
removals/unavailable dependencies, adds no repositories and does no blanket OS
upgrade. Native tools include Git, curl, system Python (maintenance only), C
compiler/build tools, pkg-config, Cairo/GObject/GLib/libffi development packages,
GTK/Adwaita/GdkPixbuf, GTK4 VTE, desktop-file/icon/XDG utilities, pandoc,
poppler-utils (`pdftotext`), wl-clipboard and xclip. Fedora requires both
`cairo-devel` **and** `cairo-gobject-devel`. Exact package sets are in
`scripts/open_law_lens_maintenance.py`.

Actual ABI/API checks require GLib/girepository 2.80+, GTK 4.10+, Libadwaita 1.4+,
`Gtk.FileDialog`, `Adw.SpinRow`, and `Adw.ToolbarView`. The unchanged `uv.lock`
provides the managed-Python PyGObject/pycairo stack, not distro Python GI alone.
Missing official repository components must be enabled explicitly by the user;
then uninstall and reinstall. No GPU is required.

## Terminal flow

Eight append-only stages: platform/destinations; change/path approval; native
packages; editable Git source; uv/managed Python; locked editable dependencies; desktop/icons/commands; final runtime/launcher checks. The progress bar counts
completed stages, not elapsed time. Redirected output, `NO_COLOR`, and `TERM=dumb`
are plain; other terminals use Unicode or ASCII fallback. Native package output
and errors remain visible. Prompts read the controlling `/dev/tty`, not the script
stream. Run from an interactive terminal.

Ordinary path and native approvals use **Enter to continue / Ctrl+C to cancel**.
Exceptional bootstrap prerequisites (a missing downloader/system Python) require
explicit `yes`; destructive actions have separate confirmation. There is no
source viewer, authentication wizard, extra execution prompt or new-terminal handoff.

After all application checks, the engine atomically records `phase=complete`,
fills the bar, and prints **Open Law Lens is installed. Open it from your
applications menu.** Only then does it offer Pi. With Pi available, in an interactive terminal
it asks **Set up Google Scholar browser recovery?** Type `yes` to consent or
press Enter to skip. This can enable desktop accessibility and lets local
software target windows. Only missing recovery packages are previewed separately
and require their own approval before sudo. Accepting installs or reuses the user-wide
Pi package; GNOME setup runs only on a local GNOME Wayland desktop. Skip, cancellation, denial or a pending sign-out never makes
Lens incomplete. The installer never signs you out.

## Destinations and ownership

| Component | Default |
| --- | --- |
| Editable source | `~/OpenLawLens` (`--source-dir` overrides) |
| Environment | `~/.local/share/uv/project-envs/OpenLawLens` |
| Private managed Python | `~/.local/share/uv/project-python/OpenLawLens` |
| Private uv fallback | `~/.local/share/open-law-lens/tools` |
| Optional Linux Computer Use | General Pi package under `${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/npm` (Pi-owned) |
| App settings/token | `$XDG_CONFIG_HOME/open-law-lens/config.json` |
| Explicit app Pi preferences | `$XDG_CONFIG_HOME/open-law-lens/pi/settings.json` |
| Durable library/research/prior-brief indexes | Existing `$XDG_DATA_HOME/open-law-lens/` paths |
| Maintenance engine | `$XDG_DATA_HOME/open-law-lens/installer/` |
| Receipt/log/lock | `$XDG_STATE_HOME/open-law-lens/installer/` |
| Disposable installer/uv cache | `$XDG_CACHE_HOME/open-law-lens/installer/` |
| Commands | `~/.local/bin/open-law-lens`, `~/.local/bin/open-law-lens-uninstall` |
| Desktop identity | `com.mcglaw.OpenLawLens` |

XDG variables normally mean `~/.config`, `~/.local/share`, `~/.local/state`, and
`~/.cache`. Installer ownership roots must be absolute, machine-local under HOME
(except configurable source), non-overlapping, with trusted non-symlink ancestors.
Runtime stores must never be synchronized. An existing unowned source checkout,
environment, tool store, command, desktop entry or icon blocks installation.
This includes Jesse's identically named maintained environment: **no adoption,
repair, deletion or relocation**. Choose a separate user for public acceptance
when its default environment is already maintained.

Existing XDG settings/data may be reused but are not installer-owned. Installation
does not create/seed `config.json`, copy a CourtListener token or personal model
fallback, select models, migrate research, or follow referenced document locations.
Explicit documented app data overrides retain priority. Private ownership receipts,
resource markers, locks and installed-file hashes prevent blind takeover/removal.
The standalone dependency/source receipt (`.open-law-lens-runtime.json`) is
separate from the installer's ownership receipt.

Neither standalone installs nor clean source checkouts ship personal Pi settings
or model/reasoning/general preference seeds. Missing app overrides inherit live
user Pi settings/native behavior. Reads, refresh and unrelated saves never create
Pi preferences; selecting only a model keeps effort inherited. Existing standalone
XDG preferences are unaffected. Before updating an older Git checkout, preserve
any personal selection from the formerly tracked `.pi/settings.json` outside the
checkout, then restore it to that ignored path if desired. Git removal may delete
a downstream checkout's unmodified tracked file; it cannot automatically preserve
every existing selection. There is no automatic migration/reset. Workflow prompts,
skills, tool restrictions and session safeguards remain app-owned.

A suitable uv is reused; otherwise private uv **0.11.8** is downloaded from Astral.
Managed Python 3.13 and `uv sync --locked` explicitly provision an editable project
outside source. No checkout `.venv`, system pip, sudo npm, launch-time install,
Git update, lock rewrite or Python download occurs during ordinary launch.

## Update the public installation

In **Settings → App updates**, choose **Update**. Checking does not close the
app or save your drafts. When offered, **Update and restart** prepares the
approved commit before closing. Finish any active work first. A session-only fact-pattern selection is not restored on restart.

If you installed before this button existed, close the app and its children,
then run the public bootstrap with `--update`:

```bash
curl -fsSL https://raw.githubusercontent.com/jessemcg/open-law-lens/main/scripts/install-bootstrap.sh | bash -s -- --update
```

This verifies the original receipt and uses its checkout location, including
custom source directories and XDG roots. Use the same account and XDG paths as
at installation. It does not run normal install, sudo, Pi setup, or browser
setup. `--repair` does not update source.

The installer accepts only clean fast-forwards on its own branch following
public `main`. Pins, forks, local commits, staged/unstaged edits, ordinary
untracked files, or modified installed launch/maintenance files stop it. It
leaves noncolliding ignored files alone and refuses an incoming path that
would overwrite one (including historical checkout settings). Preserve your
work and update manually if you are maintaining a custom checkout. An update
never stashes, resets, cleans, or changes your branch.

Changed locked dependencies are built and tested in a separate environment
first, then synced offline at the original environment path. If preparation
fails, the app stays open. Correct missing build prerequisites or incompatible
`uv` and try again. If the launcher reports an interrupted update, retry **only**
with `--resume-update`, either through the same public bootstrap:

```bash
curl -fsSL https://raw.githubusercontent.com/jessemcg/open-law-lens/main/scripts/install-bootstrap.sh | bash -s -- --resume-update
```

or, without downloading a new maintenance engine:

```bash
/usr/bin/python3 -I "${XDG_DATA_HOME:-$HOME/.local/share}/open-law-lens/installer/open_law_lens_maintenance.py" resume-update
```

The journal binds recovery to the approved revision and recognized on-disk
state. It is not a rollback. If it reports unexpected edits, leave the files
in place and inspect them before continuing. Ordinary launch, repair, and
uninstall do not clear a pending update. Once resumed, reopen the app normally.

## Repair

```bash
bash install.sh --dry-run --source-dir "$HOME/another source"
bash install.sh --repair
```

Repair without a source argument uses the receipt-bound source. Fresh source uses
`open-law-lens-install` based on latest `origin/main`, recording its actual commit.
Repair rechecks native dependencies, source, runtime and integration without fetching, resetting, cleaning, stashing, rewriting the lock, or discarding local edits. Repair is
not an update command. Changed installed command/icon/desktop files block repair
or removal rather than being overwritten silently.

A failed stage retains attributable resources and prints the removal command to run before reinstalling.
Durable maintenance plus the uninstall command are installed before source cloning
or dependency builds, so even those failures are removable. Native additions are
recorded, not silently rolled back. Concurrent maintenance is rejected. Close the
app/embedded sessions before removal; the engine reports active use and never kills it.

## Optional Pi

Existing Pi is retained, not upgraded. If absent, **Enter installs / `skip` declines**.
The official `https://pi.dev/install.sh` is fully downloaded, then runs in the same
controlling terminal. Pi is rediscovered immediately, including
`$PI_CODING_AGENT_DIR/bin/pi`; no shell restart is needed. The effective Pi directory
defaults to `~/.pi/agent`. Node discovery supports official
`$XDG_DATA_HOME/pi-node/current/bin` and the standard HOME fallback plus legacy
version stores. Official shell launchers run directly; only JavaScript entrypoints
use bundled Node argv. Explicit executable overrides and PATH installations remain.

The only supporting package offer is the general Pi Linux Computer Use package for automated browser recovery. Skip, EOF,
Ctrl+C or discovery/network failure never changes application completion or its
success exit status. Ctrl+C ends optional setup. Lens never updates or removes an existing Pi package.

Run `/login` in Pi separately, then select available models in Open Law Lens
Settings. No login, model prompt or paid test runs automatically. All five
embedded workflows use `read,bash,grep,find,ls`, with only the app-owned follow-up
bridge and optional passive metrics observer explicitly loaded. No general
web-search tool or model-facing desktop control is exposed. Unresolved source or
identity gaps are reported, not filled through general web search.

<a id="standalone-computer-use"></a>

## Pi-managed Linux Computer Use

### Browser recovery checklist

1. In a terminal **inside your local desktop session**, as your normal user,
   check readiness. No CourtListener token is required. If `~/.local/bin` is not
   on PATH yet, use the absolute commands:

   ```bash
   open-law-lens setup-browser-recovery --check
   "$HOME/.local/bin/open-law-lens" setup-browser-recovery --check --json
   ```

   `--check` is read-only and checks the selected native runtime, the default
   HTTPS handler, a regular clipboard reader, AT-SPI, window listing, exact-window
   focus, and keyboard input. It exits zero only when those prerequisites pass.
   It does not open a browser, take screenshots, or require a GPU or input daemon. The
   JSON contains only redacted readiness and next steps; ordinary `open-law-lens
   doctor` points to it without probing the desktop.
2. On GNOME Wayland, run `open-law-lens setup-browser-recovery` (or
   `"$HOME/.local/bin/open-law-lens" setup-browser-recovery`) and consent if needed.
   On GNOME Wayland the **Linux Computer Use Window Control** Shell extension
   (`computer-use-linux@avifenesh.dev`) must be enabled and active for Lens to
   focus the exact browser window. Window listing alone is not enough. The
   native server embeds the extension files; you do not need the graphical Extensions
   app, a browser add-on or a second Computer Use installation. Setup
   checks readback; it does not replace customized/shared copies or override GNOME
   policy. From X11, another desktop, SSH, or a headless shell, use the guidance
   in `--check` and the [upstream setup guide](https://github.com/agent-sh/computer-use-linux)
   for the actual desktop session; Lens does not run GNOME setup there.
3. If asked, **sign out of GNOME and sign back in**, then repeat `--check`.
   Restart an already-open browser if its contents are inaccessible. With the
   GNOME Remote Desktop portal, a later recovery may ask permission to control
   the keyboard; review and grant it only if you want to use that recovery. Lens
   does not store portal grants or change browser security. Ready prerequisites
   do not guarantee browser page accessibility, portal consent, or a qualifying
   Scholar opinion. CAPTCHA and other human challenges are left untouched.
4. If packages are missing, the installer can preview just those additions (with
   separate sudo approval), or the focused command prints the relevant apt/dnf
   command. On Ubuntu the possible packages are `at-spi2-core`, `libglib2.0-bin`,
   `xdg-desktop-portal`, `xdg-desktop-portal-gnome`, and `wl-clipboard`; on Fedora
   use `glib2` in place of `libglib2.0-bin`. The `gnome-extensions` CLI is part of
   `gnome-shell`. Only install missing packages on a GNOME desktop; installing a
   package will not override a denied portal grant or locked extension policy.
5. If setup cannot be completed, the current CourtListener/slip copy remains
   available. You can still [open Scholar and import a manually copied opinion](user-guide.md#default-browser-google-scholar-recovery)
   without automatic desktop control.

#### Package ownership and updates

Lens executes the native server in the general Pi installation of
`npm:@agent-sh/computer-use-linux` directly. Use Pi's package manager to install
or update it. No private Lens copy, PATH fallback, executable override or
launch-time download is supported. To change an installer opt-out, run
`bash ./install.sh --repair` in the receipt-bound checkout and accept recovery.
Lens uninstall does not remove the shared Pi package or GNOME extension.

## Development helper

```bash
scripts/open-law-lens-env check
scripts/open-law-lens-env sync
scripts/open-law-lens-env run open-law-lens doctor --json
scripts/open-law-lens-env run python -m unittest discover -s tests
```

`check` validates receipt/source/native resources/dependency binding. Only `sync`
provisions. `run` verifies and directly executes an installed environment command,
with isolated runtime identity, private permissions and bytecode suppression.
Ordinary source edits are immediately visible. Moving source or changing the
build/lock contract requires explicit sync; never move/copy the environment.
The manually provisioned `scripts/open-law-lens-standalone.sh` keeps its original
`OPEN_LAW_LENS_ENVIRONMENT` override/default; public installation binds its chosen
environment explicitly. Maintained callers still default to legacy storage and
UvEnvironments; no maintained desktop/XREMAP contract is changed.

## Removal

For a fresh reinstall, use `open-law-lens-uninstall --purge` and press **Enter** once after the preview (or **Ctrl+C** to cancel). If an earlier uninstall already removed that command, finish with the retained engine:

```sh
/usr/bin/python3 -I "${XDG_DATA_HOME:-$HOME/.local/share}/open-law-lens/installer/open_law_lens_maintenance.py" uninstall --purge
```

Then rerun the ordinary install command.

Close the application and embedded sessions:

```bash
"$HOME/.local/bin/open-law-lens-uninstall" --dry-run
"$HOME/.local/bin/open-law-lens-uninstall"
"$HOME/.local/bin/open-law-lens-uninstall" --dry-run --purge
"$HOME/.local/bin/open-law-lens-uninstall" --purge
```

Normal removal requires one Enter confirmation and deletes only receipt-owned environment, private
Python/tools, commands, desktop/icons and disposable installer cache. Source,
settings, library/research/answers/highlights, research sets, prior-brief indexes,
agent sessions, external legal documents and Pi remain. Maintenance is retained
for later purge; it can also be invoked directly with `/usr/bin/python3 -I`.

Purge includes eligible installer-created source and maintenance records in the
same Enter confirmation. No paths need to be typed. It reports source edits, ignored files, local
branches and commits not represented by remote refs. Recognized runtime/research
or legal-document content blocks source purge. Pre-existing/unowned or modified
installed files block deletion. This installer does not seed/own settings, so
settings remain even with purge. It never recursively deletes the general
`open-law-lens` data/state roots or follows document references.

`--purge --cleanup-packages` optionally previews only recorded introduced native
packages with separate `yes` approvals and conservative removal-set checks; no
autoremove. Shared Pi, Node, packages, credentials and sessions are never removed.
To remove Pi separately, follow its official installer menu:

```bash
curl -fsSL https://pi.dev/install.sh | sh
```

Choose **Uninstall Pi** only after considering other apps that use it. Its
credentials/sessions remain; no app installer should delete them automatically.
