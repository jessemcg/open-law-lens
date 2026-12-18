"""Synthetic GTK acceptance. --hold leaves the real composer available for keyboard checks."""
import os
from pathlib import Path
import socket
import sys
import tempfile
from unittest.mock import patch

from open_law_lens import app as ui


def run(root):
    os.environ['OPEN_LAW_LENS_STORAGE'] = 'standalone'
    for key in ('CONFIG', 'DATA', 'STATE', 'CACHE'):
        os.environ[f'XDG_{key}_HOME'] = str(root / key)
    app = ui.OpenLawLensApp()
    app.set_application_id('com.mcglaw.OpenLawLens.SyntheticComposer')
    app.register()
    window = ui.OpenLawLensWindow(app)
    window.set_title('Synthetic Composer — isolated acceptance')
    window.set_default_size(900, 700)
    window.present()
    composer = window._composer_message_row.get_parent()
    follow = window._agent_followup_entry
    entry = window.agent_question_entry
    loop = ui.GLib.MainLoop()

    def settle():
        ui.GLib.timeout_add(400, loop.quit)
        loop.run()

    def block(*args):
        raise AssertionError('No agent allowed')

    window._begin_agent_request = block
    settle()
    badge = window._law_badge
    assert not badge.get_visible()
    height = window._agent_output_header.get_height()
    model = ui.PiModel('fixture', 'fast', 'Fast Reader')
    request = ui.AgentRequest(1, ui.AppConfig(), '', ui.PiAgentProfile('fixture', 'fast', 'low'), None,
                              ui.PiRuntimeCatalog((model,), model, 'medium'))
    style = ui.Adw.StyleManager.get_default()
    for scheme in (ui.Adw.ColorScheme.FORCE_LIGHT, ui.Adw.ColorScheme.FORCE_DARK):
        style.set_color_scheme(scheme)
        for task, (label, _) in ui.LAW_BADGES.items():
            window._set_law_badge(task, request)
            settle()
            assert badge.get_mapped() and badge.get_label() == label
            assert not badge.get_focusable() and badge.has_css_class(label.lower())
            assert window._agent_output_header.get_height() == height
            assert badge.get_prev_sibling() is window._agent_session_button
            assert 'Model: Fast Reader' in badge.get_tooltip_text()
            if f'--show-{label.lower()}' in sys.argv and style.get_dark() == ('--dark' in sys.argv):
                print('Showing', label, flush=True)
                ui.GLib.timeout_add_seconds(90, loop.quit)
                loop.run()
    window._set_law_badge(None, request)
    style.set_color_scheme(ui.Adw.ColorScheme.DEFAULT)
    assert not badge.get_visible()
    print('PASS all three badges, light/dark, unchanged header height', flush=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(root / 'bridge.sock'))
        (root / 'bridge.sock').chmod(0o600)
        server.listen()
        for width in (900, 1400, 900):
            window.set_default_size(width, 700)
            window._set_agent_mode('general')
            settle()
            assert not follow.get_visible() and not window._composer_message_row.get_visible()
            single = entry.get_width()
            print('idle', composer.get_width(), composer.get_height(), single, flush=True)
            window._agent_active = True
            window._agent_followup_endpoint = ui.FollowUpEndpoint(root / 'bridge.sock', 'a' * 64, 1)
            window._agent_mode = 'law_session'
            window._refresh_agent_followup_state()
            assert not follow.get_visible()
            window._agent_mode = 'brief'
            window._set_composer_busy('Synthetic work in progress…')
            window._refresh_agent_followup_state()
            settle()
            assert follow.get_mapped() and follow.get_sensitive()
            assert abs(entry.get_width() - follow.get_width()) <= 1 and single > entry.get_width()
            print('live', entry.get_width(), follow.get_width(), flush=True)
            window.activate_action('win.focus_brief_search', None)
            window._set_status('Match 1 of 2')
            settle()
            assert not follow.get_visible() and window._brief_search_summary_box.get_mapped()
            window._focus_agent_followup_entry()
            assert follow.get_visible() and window._agent_mode == 'brief'
            window._agent_active = False
            window._invalidate_agent_followup()
            window._focus_agent_followup_entry()
            assert window._composer_message_is_error and not follow.get_visible()
            window.activate_action('win.focus_law_question', None)
        print('PASS idle, selecting, live, search, explicit focus, ended and unavailable', flush=True)
        if '--hold' in sys.argv:
            ui.GLib.timeout_add_seconds(180, loop.quit)
            loop.run()
    window.destroy()


with tempfile.TemporaryDirectory(prefix='composer-', dir='/tmp') as directory, \
     patch.object(ui.OpenLawLensWindow, '_refresh_current_case_context'), \
     patch.object(ui.OpenLawLensWindow, '_refresh_case_suggestion_index_async'):
    run(Path(directory))
