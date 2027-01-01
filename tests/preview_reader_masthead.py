"""Isolated native masthead acceptance: uv run python tests/preview_reader_masthead.py.

Fresh temporary state; no discovery, network or models. Uses the production
window's masthead, reparented into a narrow synthetic window. --auto runs the
layout matrix and exits; otherwise retains the last example for inspection.
Use ADW_DEBUG_HIGH_CONTRAST=1 for native high contrast, OLL_PREVIEW_LARGE=1
for process-local enlarged fonts, OLL_PREVIEW_DARK=1 for dark appearance.
"""
import os
from pathlib import Path
import socket
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(tempfile.mkdtemp(prefix="oll-masthead-preview-"))
for key, value in {
    "OPEN_LAW_LENS_CONFIG": "config.json",
    "OPEN_LAW_LENS_CACHE_DIR": "cache",
    "OPEN_LAW_LENS_LIBRARY_DB": "library.sqlite3",
    "OPEN_LAW_LENS_PRIOR_BRIEFS_DB": "briefs.sqlite3",
}.items():
    os.environ[key] = str(ROOT / value)
os.environ.pop("COURTLISTENER_TOKEN", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from open_law_lens import app as ui
from open_law_lens.storage import SOURCE_PROVIDER_LABELS
from gi.repository import Gio


def blocked(*args, **kwargs):
    raise AssertionError("Network/model work forbidden in synthetic preview")


class Preview(ui.OpenLawLensWindow):
    def _refresh_current_case_context(self):
        pass

    def _refresh_case_suggestion_index_async(self, *args, **kwargs):
        pass


class WidthProbe(ui.Gtk.Widget):
    """Allocate the requested reader width even if the compositor tiles the window."""
    def __init__(self, header):
        super().__init__()
        self.header = header
        self.test_width = 420
        header.set_parent(self)

    def do_measure(self, orientation, for_size):
        minimum = self.header.measure(ui.Gtk.Orientation.HORIZONTAL, -1).minimum
        actual = max(minimum, self.test_width)
        if orientation == ui.Gtk.Orientation.HORIZONTAL:
            return actual, actual, -1, -1
        return self.header.measure(orientation, actual)

    def do_size_allocate(self, width, height, baseline):
        minimum = self.header.measure(ui.Gtk.Orientation.HORIZONTAL, -1).minimum
        width = max(minimum, min(width, self.test_width))
        height = self.header.measure(ui.Gtk.Orientation.VERTICAL, width).natural
        self.header.allocate(width, height, -1, None)

    def do_snapshot(self, snapshot):
        self.snapshot_child(self.header, snapshot)


EXAMPLES = [
    ("In re Example", "(2026) 1 Cal.5th 2", provider)
    for provider in SOURCE_PROVIDER_LABELS
] + [
    ("Association of Synthetic Long Named Petitioners v. Department of Example Services",
     "(2026) 123 Cal.App.5th 456", "google_scholar"),
    ("Welfare and Institutions Code", "§ 300, subdivision (b)(1)", None),
    ("California Rules of Court", "Rule 8.1115", None),
    ("Saved answer", "Likely reversible error", None),
    ("Prior brief — synthetic appeal", "Opening brief", None),
    ("Title only", "", None),
    ("UnbrokenIdentifier" * 8, "LongIdentifier" * 8, None),
]


def set_preview_appearance(owner):
    manager = ui.Adw.StyleManager.get_default()
    manager.set_color_scheme(ui.Adw.ColorScheme.FORCE_DARK if os.getenv("OLL_PREVIEW_DARK")
                             else ui.Adw.ColorScheme.FORCE_LIGHT)
    if os.getenv("OLL_PREVIEW_LARGE"):
        css = ui.Gtk.CssProvider()
        css.load_from_data(b'''label.reader-masthead-title { font-size: 19.5pt; }
            label.reader-masthead-metadata { font-size: 15.75pt; }
            label.reader-masthead-source, menubutton.reader-outline label,
            popover.reader-outline label { font-size: 14.25pt; }''')
        ui.Gtk.StyleContext.add_provider_for_display(owner.get_display(), css, 801)
    return manager


def activate(app):
    owner = Preview(app)
    manager = set_preview_appearance(owner)
    header = owner.reader_header_box
    header.get_parent().remove(header)
    window = ui.Gtk.ApplicationWindow(application=app, title="Synthetic Masthead — isolated acceptance")
    window.set_decorated(False)
    box = ui.Gtk.Box(orientation=ui.Gtk.Orientation.VERTICAL)
    probe = WidthProbe(header)
    box.append(probe)
    box.append(ui.Gtk.Label(label="Synthetic reader — isolated acceptance"))
    window.set_child(box)
    assert not hasattr(owner, '_current_case_outline_box')
    actions = [owner.reader_clipboard_button, owner.case_briefs_button, owner.reader_subsequent_treatment_button,
               owner.reader_find_paginated_button, owner.reader_save_prior_brief_button,
               owner.reader_cache_prior_brief_button]
    matrix = iter((width, example, count, outline) for width in (360, 580, 1172)
                  for example in EXAMPLES
                  for count in ((0, 4) if width == 360 else (0, 1, 4, len(actions)))
                  for outline in (False, True))
    layouts = set()
    sizes = set()
    navigation_positions = {}
    total = 0
    current = None
    minimum_width_growth = set()

    def advance():
        nonlocal current
        try:
            current = next(matrix)
        except StopIteration:
            assert layouts == {False, True}
            assert not minimum_width_growth, minimum_width_growth
            print(f'Navigation sizes {sorted(sizes)}', flush=True)
            print(f"PASS {total} native layouts; dark={manager.get_dark()} high_contrast={manager.get_high_contrast()} large={bool(os.getenv('OLL_PREVIEW_LARGE'))}; minimum width growth={sorted(minimum_width_growth)}", flush=True)
            if "--auto" in sys.argv:
                app.quit()
            else:
                owner._set_reader_header("In re Example", subtitle="(2026) 1 Cal.5th 2")
                owner._set_reader_source_provider("google_scholar")
                for i, action in enumerate(actions):
                    action.set_visible(i < 2)
                    action.set_sensitive(True)
                window.set_default_size(580, 240)
            return False
        width, (title, metadata, provider), count, outline = current
        owner._set_reader_header(title, subtitle=metadata)
        owner._reader_outline.button.set_visible(outline)
        assert owner.reader_source_label.get_tooltip_text() is None
        assert owner.reader_source_label.get_visible()
        assert not owner.reader_source_label.get_text()
        if provider:
            owner._reader_source_url = "https://an-unusually-long-synthetic-external-source.example.org/opinion"
            owner._set_reader_source_provider(provider)
        for i, action in enumerate(actions):
            action.set_visible(i < count)
        probe.test_width = width
        probe.queue_resize()
        window.set_default_size(width, 300)
        window.present()
        ui.GLib.timeout_add(70, check)
        return False

    def check():
        nonlocal total
        width, (title, metadata, provider), count, outline = current
        layouts.add(owner._compact_header)
        center = owner.reader_header_center_box
        ok, bounds = center.compute_bounds(header)
        assert ok
        # compute_bounds is relative to the CSS content origin; include padding.
        ok, whole = header.compute_bounds(header)
        assert ok
        minimum = header.measure(ui.Gtk.Orientation.HORIZONTAL, -1).minimum
        assert abs(whole.get_width() - max(minimum, width)) <= 1, (current, whole.get_width(), minimum)
        if whole.get_width() > width + 1:
            minimum_width_growth.add((width, round(whole.get_width())))
        assert abs(bounds.get_x() + bounds.get_width() / 2 - (whole.get_x() + whole.get_width() / 2)) <= 1, (current, bounds.get_x(), bounds.get_width(), whole.get_x(), whole.get_width())
        for label in (owner.reader_header_label, owner.reader_header_metadata_label):
            if label.get_visible():
                assert not label.get_layout().is_ellipsized()
                assert label.get_layout().get_pixel_size()[0] <= label.get_width() + 1
        source = owner.reader_source_label
        if provider and provider != "external_web":
            assert not source.get_layout().is_ellipsized()
            assert source.get_layout().get_pixel_size()[0] <= source.get_width() + 1
        if provider == "external_web":
            assert source.get_tooltip_text() == source.get_text()
        ok, leading = owner.reader_header_leading_spacer.compute_bounds(header)
        assert ok
        ok, trailing = owner.reader_header_action_box.compute_bounds(header)
        assert ok and leading.get_x() + leading.get_width() <= trailing.get_x() + 1, current
        if owner._compact_header:
            assert bounds.get_y() + bounds.get_height() <= leading.get_y()
            assert bounds.get_y() + bounds.get_height() <= trailing.get_y()
        else:
            assert leading.get_x() + leading.get_width() <= bounds.get_x()
            assert bounds.get_x() + bounds.get_width() <= trailing.get_x() + 1
        if count:
            assert abs(trailing.get_x() + trailing.get_width() - (whole.get_x() + whole.get_width() - 12)) <= 1
        row = owner.reader_navigation_row
        ok, control = row.compute_bounds(header)
        assert ok and control.get_x() == leading.get_x()
        sizes.add((outline, row.get_width(), row.get_height()))
        back, forward, menu = list(row)
        assert not back.is_sensitive() and not forward.is_sensitive()
        assert menu.get_visible() == outline
        assert back.get_width() >= 24 and forward.get_width() >= 24
        assert back.get_child().get_pixel_size() == forward.get_child().get_pixel_size() == 16
        ok, label = source.compute_bounds(header)
        assert ok and label.get_height() > 0 and label.get_y() + label.get_height() <= control.get_y()
        if not owner._compact_header:
            position = (control.get_x(), control.get_y())
            assert position == navigation_positions.setdefault(width, position), (current, position)
        total += 1
        ui.GLib.idle_add(advance)
        return False

    advance()


if __name__ == '__main__':
    patch.object(socket.socket, 'connect', blocked).start()
    patch.object(socket, 'create_connection', blocked).start()
    app = ui.Adw.Application(application_id="com.mcglaw.OpenLawLens.MastheadPreview", flags=Gio.ApplicationFlags.NON_UNIQUE)
    failed = False

    def failure(kind, value, traceback):
        global failed
        failed = True
        sys.__excepthook__(kind, value, traceback)
        app.quit()

    sys.excepthook = failure
    app.connect("activate", activate)
    app.run([])
    sys.exit(1 if failed else 0)
