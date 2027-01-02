# Open Law Lens Companion for Zen

Zen Companion is the only automated browser backend for Google Scholar and LegInfo verification. It is optional, even if you install Pi. It uses a dedicated extension popup in the paired Zen profile, outside Zen’s workspace sidebar. It does not take over an existing personal tab, Essential or pinned tab. Cookies, history, account state and other extensions belong to that profile. Direct LegInfo retrieval still runs first. The Companion does not change the system browser, manual links or clipboard commands. It does not require a Mozilla account, submission, or a signing service for the local installation described here.

## Decide on the profile first

**Zen 1.28b Flatpak rejects unsigned extensions by default.** It supports changing `xpinstall.signatures.required` to `false` in `about:config`. This weakens a protection for **every add-on in that profile**, not just this package. Lens never changes the preference. If you do not accept that trade-off, leave signature enforcement enabled. CourtListener, direct LegInfo requests, saved opinions, manual Scholar links and manual imports do not require pairing. There is no desktop fallback. Temporary installation through `about:debugging#/runtime/this-firefox` is another option for development; it ends at browser exit. A separate research profile limits the impact but does not inherit your regular profile’s website sessions. Do not share a live profile directory between browsers. Recheck support after Zen upgrades.

Use only one paired Zen profile per login. Lens starts the normal `app.zen_browser.zen` Flatpak if it isn't already running, not a specific profile. If using a nondefault profile, open that profile yourself first. If you want your daily Zen session available for research, that is the profile to pair. Zen need not be the system default.

## Local installation

Install [Open Law Lens](../README.md#install) first. If `open-law-lens` isn't on PATH, use `"$HOME/.local/bin/open-law-lens"` instead. Use a normal user terminal, never sudo. Install [Zen Browser from Flathub](https://flathub.org/apps/app.zen_browser.zen) and open the profile you want to pair. Zen need not be your default browser.

1. Locate `~/OpenLawLens/extensions/open-law-lens-zen.xpi` (or `extensions/open-law-lens-zen.xpi` in a custom checkout). The same file is available [directly from GitHub main](https://github.com/jessemcg/open-law-lens/raw/refs/heads/main/extensions/open-law-lens-zen.xpi). If using an older Lens release, prefer the package in its checkout. No build tools or Pi account are needed.

2. Run `open-law-lens zen-companion prepare`. It prints the **path**, not the contents, of the private `pair.key`. Never share this file, put it in the extension, or sync it.
3. If you accept the profile-wide trade-off above, open `about:config` in the chosen profile, search for `xpinstall.signatures.required` and set it to `false`. If your build or policy does not support this, stop here. Open `about:addons` → gear menu → **Install Add-on From File…**. Select the Zen XPI and review its permissions. This is a local installation, not a temporary debugging install. No remote debugging port or new Flatpak filesystem override is required.
4. On the Companion options page choose the private file identified in step 2. Use Ctrl+L in the file chooser to enter its path. This reads the file locally, not through a website. Reopen the options via `about:addons` if needed.
5. Run `open-law-lens zen-companion enable` with Zen open. Activation requires an authenticated response. Restart Lens. Use `open-law-lens zen-companion check` to ping without launching a browser or visiting a website. Expect `Zen Companion connected; enabled`. The general `doctor` command is passive. If the check fails, verify the selected profile, key and available ports below. Close any competing recovery job and try the check again.

### Updates and removal

Updating Lens updates its checkout, not the extension installed in Zen. For a newer extension version, repeat **Install Add-on From File…** with the updated XPI without uninstalling first. Run `open-law-lens zen-companion check` again. Existing 1.0.5 installations need no reinstall for the desktop backend retirement.

To inspect or reproduce the package, review `open_law_lens/zen/` and run the following with a new output filename from the matching checkout. Maintainers: bump `zen/manifest.json` for extension changes, keep the same add-on ID, and commit the regenerated XPI with the source. The package contains only the seven extension files, never the pairing key.

```bash
open-law-lens zen-companion build --output "$HOME/Downloads/zen-companion-local.xpi"
cmp extensions/open-law-lens-zen.xpi "$HOME/Downloads/zen-companion-local.xpi"
```

To revert, run `open-law-lens zen-companion disable`, restart Lens, select **Forget pairing** in the extension, remove it from Zen and restore the original signing preference if you changed it for this purpose. Disabling does not delete the pairing key. To rotate the key, disable, forget, remove only your private `pair.key` and repeat preparation and pairing. Enabled installations **never silently retry using desktop automation** if the extension fails or access is blocked.

## Runtime and privacy

* Companion 1.0.3 uses only a popup for research, whether Zen is already running or not. On cold start, Lens first opens a temporary normal window on a static loopback page. This can briefly appear in the sidebar. The fresh random URL fragment contains no pairing key or case data. The Companion receives the marker from the authenticated lease or job. Only after a separate popup loads does the Companion close the uniquely identified startup window, rechecking that its sole tab is still active, unchanged, unpinned and nonprivate. A changed or unverified window stays open. No research is sent to the startup tab. Zen may independently restore personal windows or tabs.
* Companion 1.0.5 requests a minimized popup at creation and verifies its unique packaged page without waiting for Zen’s window-state acknowledgement. If Zen reports a different state, it requests minimization again. The popup returns to the packaged page between jobs. Creation may briefly affect focus. If the popup is visible, use **Minimize window** on its idle page (Companion 1.0.4 or later). Retrieval continues while minimized. A changed or shared window may require manual cleanup. Lease expiry normally takes 8–11 seconds after Lens exits. Standalone CLI recovery uses a short idle period instead. Removing the popup can exit Zen when it is the last window. Lens never kills the browser process.
* IPv4 loopback ports 37843 (GUI lease) and 37844 (job or check) must be available. The extension polls while paired. No persistent daemon is installed. HMAC-SHA256 authenticates requests and responses with fresh challenges, nonces and single-use tickets. Loopback is not encrypted and does not protect against someone controlling the user account. The machine-local key and enable marker live in `$XDG_STATE_HOME/open-law-lens-zen` (default `~/.local/state/open-law-lens-zen`), not Lens settings. Zen stores its key in extension-local storage, not Sync.
* The extension requests storage and access to loopback, Scholar and LegInfo only. It accepts no caller-supplied JavaScript. Only use public authority queries: Scholar receives citations or case names and identifiers; LegInfo receives section requests. Sites may see account cookies. Rendered legal text is returned to Lens. Existing Python recovery locking, validation, pagination checks, import and readback remain in place. Browser results use `retrieval_mode: zen_companion`.
* Unexpected redirects and verification barriers stop retrieval and release the window for review. The compositor may refuse to raise it. No CAPTCHA interaction, consent action, login, or automatic retry occurs. Cancellation prevents later stages and persistence, not an already dispatched page load. Missing markup, ambiguous results and invalid identities do not authorize import.

## Validation

Run `python -m unittest discover -s tests -p 'test_zen_companion.py'` in a disposable managed checkout. With Node 22 this also exercises the packaged background script using real loopback messages and synthetic browser tabs. The normal suite requires no live sites.

Local Zen 1.28b Flatpak tests used an isolated profile. Default signature enforcement rejected the unsigned XPI. With the preference disabled, a local test add-on updated to the production XPI with the same ID, stayed active after a normal restart, and authenticated with Lens. GNOME reported a hidden, unfocused research popup. In the 1.0.3 cold-start test using isolated bridge ports, only the minimized extension popup remained after startup. It retrieved Penal Code § 187 and Zen exited after lease expiry. Penal Code § 187 passed validation with six subdivision locations. Version 1.0.0 treated any changed Scholar URL as a block. Version 1.0.1 accepts equivalent parameter encoding/order and a single `sgst` parameter (optionally accompanied by one empty `ntpr` flag) on the same Scholar endpoint, with unchanged search or case identity. Other redirects stop as unverified, not confirmed challenges. Success in a signed-in Zen session is not yet established.
