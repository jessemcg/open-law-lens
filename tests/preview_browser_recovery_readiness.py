"""Local GTK/AT-SPI acceptance without browser, input, settings or case data.

Pass staged native server paths with --binary. Keep the notice open for a
read-only desktop observation with --hold SECONDS. Run from a disposable copy.
"""
from __future__ import annotations

import argparse
import json
import threading
import time

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from open_law_lens.app import OpenLawLensWindow
from open_law_lens.computer_use_mcp import ComputerUseMCPClient
from open_law_lens.scholar_recovery_service import recovery_presentation


class ObservingClient(ComputerUseMCPClient):
    inline_count = 0
    pages = 0

    def _invoke(self, name, *args, **kwargs):
        result = super()._invoke(name, *args, **kwargs)
        if name == 'get_app_state':
            self.inline_count = len(result['accessibility_tree'])
        elif name == 'get_tree_page':
            self.pages += 1
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', action='append', default=[])
    parser.add_argument('--hold', type=int, default=8)
    args = parser.parse_args()
    Gtk.init()
    loop = GLib.MainLoop()
    title = 'OLL synthetic browser readiness fixture'
    shell = Gtk.Window(title=title, default_width=590, default_height=450)
    scroller = Gtk.ScrolledWindow()
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    for i in range(235):
        content.append(Gtk.Button(label=f'Control {i:03}: ' + 'Synthetic accessibility content for bounded paging. ' * 3))
    content.append(Gtk.Button(label='FINAL SYNTHETIC CONTROL'))
    scroller.set_child(content)
    shell.set_child(scroller)
    shell.present()
    failures = []

    def notice():
        heading, message = recovery_presentation('failed', 'gnome_targeting_unavailable')
        OpenLawLensWindow._show_recovery_notice(shell, heading, message, can_view_current=True)
        windows = Gtk.Window.get_toplevels()
        window = next(windows.get_item(i) for i in range(windows.get_n_items()) if windows.get_item(i).get_title() == heading)
        label = window.get_child().get_first_child().get_next_sibling()
        assert label.get_selectable() and message in label.get_text()
        assert window.get_focus() == label.get_next_sibling() and not label.get_selection_bounds()[0]
        print('GTK notice verified: command selectable; current-copy and baseline guidance present.', flush=True)
        GLib.timeout_add_seconds(max(1, args.hold), loop.quit)
        return GLib.SOURCE_REMOVE

    def worker():
        try:
            time.sleep(1)  # let the local Shell and AT-SPI register the fixture
            for binary in args.binary:
                with ObservingClient(command=[binary]) as client:
                    windows = client.list_windows().get('windows', [])
                    window_id = next(w['window_id'] for w in windows if w.get('title') == title)
                    state = client.get_app_state(window_id=window_id)
                    tree = state['accessibility_tree']
                    assert any(node.get('name') == 'FINAL SYNTHETIC CONTROL' for node in tree)
                    print(json.dumps({'mcp': client.server_version, 'inline_nodes': client.inline_count,
                                      'pages': client.pages, 'verified_nodes': len(tree)}), flush=True)
        except Exception as exc:
            failures.append(exc)
        finally:
            GLib.idle_add(notice)

    threading.Thread(target=worker, daemon=True).start()
    loop.run()
    if failures:
        raise failures[0]
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
