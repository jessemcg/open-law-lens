from __future__ import annotations

import json
import os
import shlex
import tempfile
import unittest
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from open_law_lens.app import (
    AGENT_ANSWER_HEIGHT_PADDING,
    AGENT_ANSWER_MIN_HEIGHT,
    AGENT_MODE_APPEAL,
    AGENT_MODE_BRIEF,
    AGENT_MODE_CASE,
    AGENT_MODE_GENERAL,
    AGENT_MODE_ICONS,
    AGENT_PROFILE_BY_MODE,
    AGENT_SUBVIEW_ANSWER,
    AGENT_SUBVIEW_SESSION,
    ComposerControls,
    QUERY_MODE_BRIEF_SEARCH,
    QUERY_MODE_LABELS,
    QUERY_MODE_PRESENTATION,
    READER_CLIPBOARD_ICON,
    Gdk,
    GLib,
    Gtk,
    Pango,
    LinkPressState,
    OpenLawLensApp,
    OpenLawLensWindow,
    SettingsWindow,
    shared_agent_profile,
    build_agent_launch_env,
    build_case_reader_payload,
    case_reader_masthead,
    current_case_reader_masthead,
    reader_masthead,
    rule_reader_masthead,
    saved_answer_reader_masthead,
    statute_reader_masthead,
    _normalize_current_case_document,
    _current_case_style_spans,
    strip_agent_legal_authority_backticks,
)
from open_law_lens.browser_recovery import ScholarRecoveryOutcome
from open_law_lens.scholar_browser import ScholarClipboardImport
from open_law_lens.scholar_recovery_service import ScholarRecoveryServiceResult
from open_law_lens.agent import CaseTextSource, QuoteTarget
from open_law_lens.cache import JsonCache
from open_law_lens.citation_links import CitedCaseLink
from open_law_lens.client import CourtListenerClient, FormattedCitation
from open_law_lens.config import (
    AGENT_PROFILE_ASSESS_ARGUMENT,
    AGENT_PROFILE_LAW,
    AGENT_PROFILE_PRIOR_BRIEFS,
    AGENT_PROFILE_RESEARCH_CACHE,
    AGENT_PROFILE_SUBSEQUENT_TREATMENT,
    AppConfig,
    PiAgentProfile,
)
from open_law_lens.current_case import (
    CurrentCaseDocument,
    CurrentCaseError,
    CurrentCaseSocf,
)
from open_law_lens.fact_patterns import (
    FactPatternDocument,
    FactPatternExport,
    FactPatternHeading,
)
from open_law_lens.library import CaseLibrary, DisplayText, PageMarker, ResearchSet
from open_law_lens.opinion_formatting import DisplayStyleSpan
from open_law_lens.reader_highlights import ReaderHighlight
from open_law_lens.slip_opinions import SlipOpinionResult
from open_law_lens.web_import import ExtractedWebpage
from open_law_lens import app as ui


class AppReaderPayloadTests(unittest.TestCase):
    def test_search_color_picker_and_live_tag_refresh(self) -> None:
        row, control = SettingsWindow._build_search_color_row(
            "Search Match Color", "#1280ab"
        )
        self.assertIsNotNone(row)
        self.assertEqual(
            SettingsWindow._search_color_value(control, "#fff3b0"), "#1280ab"
        )
        linked_row, linked_control = SettingsWindow._build_search_color_row(
            "Linked Text Color", "#aa4433"
        )
        self.assertIsNotNone(linked_row)
        self.assertEqual(
            SettingsWindow._search_color_value(linked_control, "#fff0a6"), "#aa4433"
        )
        tags = [Mock() for _ in range(5)]
        window = SimpleNamespace(
            _research_cache_generation=0, _case_load_generation=0,
            _reader_find_tag=tags[0], _reader_brief_search_tag=tags[1],
            _reader_find_current_tag=tags[2], _reader_brief_search_current_tag=tags[3],
            _reader_highlight_tag=tags[4],
            _install_css=Mock(), _refresh_current_case_context=Mock(),
            _load_cached_cases=Mock(), _refresh_case_suggestion_index_async=Mock(),
            _set_status=Mock(),
        )
        with (
            patch("open_law_lens.app.load_config", return_value=AppConfig(
                search_match_color="#1280ab", linked_text_color="#aa4433"
            )),
            patch("open_law_lens.app.CourtListenerClient.default", return_value=Mock()),
        ):
            OpenLawLensWindow.reload_settings(window)  # type: ignore[arg-type]
        for tag in tags[:4]:
            tag.set_property.assert_called_once_with("background", "#1280ab")
        tags[4].set_property.assert_called_once_with("background", "#aa4433")

    def test_settings_reload_switches_brief_folder_and_invalidates_phrase_results(self) -> None:
        old = SimpleNamespace(source_dir=Path('/tmp/old-archive'))
        new = SimpleNamespace(source_dir=Path('/tmp/new-archive'))
        window = SimpleNamespace(
            prior_briefs=old, _clear_brief_search_session=Mock(),
            _research_cache_generation=0, _case_load_generation=0,
            _reader_find_tag=None, _reader_brief_search_tag=None,
            _reader_find_current_tag=None, _reader_brief_search_current_tag=None,
            _reader_highlight_tag=None,
            _install_css=Mock(), _refresh_current_case_context=Mock(),
            _load_cached_cases=Mock(), _refresh_case_suggestion_index_async=Mock(),
            _set_status=Mock(),
        )
        with (
            patch('open_law_lens.app.prior_briefs_dir', return_value=new.source_dir),
            patch('open_law_lens.app.PriorBriefLibrary.default', return_value=new) as factory,
            patch('open_law_lens.app.CourtListenerClient.default'),
            patch('open_law_lens.app.load_config', return_value=AppConfig()),
        ):
            OpenLawLensWindow.reload_settings(window)
            self.assertIs(window.prior_briefs, new)
            window._clear_brief_search_session.assert_called_once()
            self.assertIn('Update Prior Brief Library', window._set_status.call_args.args[0])
            OpenLawLensWindow.reload_settings(window)
            factory.assert_called_once()
            window._clear_brief_search_session.assert_called_once()
            window.prior_briefs = old
            window._agent_request_pending = True
            generation = window._agent_request_generation
            OpenLawLensWindow.reload_settings(window)
            self.assertGreater(window._agent_request_generation, generation)
            self.assertFalse(window._agent_request_pending)
            window._set_status.assert_called_with('Settings changed. Submit the question again.')

    def test_old_folder_update_callbacks_do_not_report_on_new_folder(self) -> None:
        library = Mock()
        window = SimpleNamespace(prior_briefs=library, _set_status=Mock(),
            _start_background_worker=Mock(), _finish_prior_brief_library_update=Mock())
        OpenLawLensWindow._on_update_brief_library(window, None, None)
        args, callbacks = window._start_background_worker.call_args
        self.assertEqual(args, (library.sync,))
        window.prior_briefs = Mock()
        callbacks['on_success'](Mock())
        callbacks['on_error'](OSError('Synthetic old-folder error'))
        window._finish_prior_brief_library_update.assert_not_called()
        window._set_status.assert_called_once_with('Updating Prior Brief Library...')

    def test_phrase_worker_keeps_one_library_when_settings_change_mid_search(self) -> None:
        old, new = Mock(), Mock()
        old.sync.return_value = SimpleNamespace(errors=())
        old.search_phrase_briefs.return_value = []
        window = SimpleNamespace(prior_briefs=old, _finish_brief_phrase_search=Mock(),
                                 _finish_brief_phrase_search_error=Mock())
        old.sync.side_effect = lambda: (
            setattr(window, 'prior_briefs', new), SimpleNamespace(errors=()))[1]
        with patch('open_law_lens.app.GLib.idle_add'):
            OpenLawLensWindow._brief_phrase_search_worker(window, 'phrase', 1)
        old.search_phrase_briefs.assert_called_once_with('phrase')
        new.search_phrase_briefs.assert_not_called()

    def test_brief_agent_preparation_keeps_one_library_during_folder_change(self) -> None:
        old, new = Mock(), Mock()
        brief = SimpleNamespace(title='Old brief', document_date='', source_path='/tmp/old.odt',
                                text='Pinned old corpus', brief_id='a' * 64)
        old.count.return_value = 1
        old.list_briefs.return_value = [brief]
        old.backup.return_value = Path('/tmp/workspace/prior_briefs.sqlite3')
        window = SimpleNamespace(prior_briefs=old,
            _create_agent_workspace=Mock(return_value=Path('/tmp/workspace')),
            _compose_brief_agent_prompt=Mock(return_value='literal question'),
            _write_prompt_file=Mock(return_value=Path('/tmp/prompt.txt')),
            _finish_brief_agent_prepare=Mock(), _set_status=Mock())
        old.sync.side_effect = lambda: (
            setattr(window, 'prior_briefs', new), SimpleNamespace(errors=()))[1]
        with patch('open_law_lens.app.GLib.idle_add') as publish:
            window._agent_prepare_idle = ui.GLib.idle_add
            OpenLawLensWindow._prepare_brief_agent_worker(window, 'Question?', None, False, '')
        old.backup.assert_called_once()
        old.list_briefs.assert_called_once()
        new.backup.assert_not_called()
        self.assertEqual(publish.call_args.args[3][0].text, 'Pinned old corpus')

    def test_application_registers_brief_search_shortcut(self) -> None:
        app = OpenLawLensApp()

        self.assertEqual(
            app.get_accels_for_action("win.focus_brief_search"),
            ["<Control>s"],
        )

    def test_agent_modes_keep_workflow_identity_independent_of_shared_selection(self) -> None:
        self.assertEqual(AGENT_PROFILE_BY_MODE["general"], AGENT_PROFILE_LAW)
        self.assertEqual(
            AGENT_PROFILE_BY_MODE["case"],
            AGENT_PROFILE_RESEARCH_CACHE,
        )
        self.assertEqual(
            AGENT_PROFILE_BY_MODE["brief"],
            AGENT_PROFILE_PRIOR_BRIEFS,
        )
        self.assertEqual(
            AGENT_PROFILE_BY_MODE["appeal"],
            AGENT_PROFILE_ASSESS_ARGUMENT,
        )

        profile = PiAgentProfile('shared', 'chosen', 'high')
        config = AppConfig(agent_runtime_profile=profile)
        self.assertEqual(shared_agent_profile(config), profile)
        self.assertIsNone(shared_agent_profile(AppConfig()))

    def test_all_workflows_share_selection_without_changing_identity(self) -> None:
        from open_law_lens.app import PI_SELECTION_ENV_KEYS
        profile = PiAgentProfile('shared', 'chosen', 'high')
        for mode, key in (*AGENT_PROFILE_BY_MODE.items(), ('general', 'subsequent_treatment')):
            with self.subTest(workflow=key), \
                 patch('open_law_lens.app.find_pi_executable', return_value='/fake/pi'), \
                 patch('open_law_lens.app.find_pi_node_executable', return_value=''), \
                 patch.dict(os.environ, dict.fromkeys(PI_SELECTION_ENV_KEYS, 'stale')):
                env = build_agent_launch_env(SimpleNamespace(), Path('/prompt'), Path('/workspace'),
                                             mode, profile, key)
                self.assertEqual([env[name] for name in PI_SELECTION_ENV_KEYS], ['shared', 'chosen', 'high'])
                self.assertEqual(env['OPEN_LAW_LENS_AGENT_MODE'], mode)
                self.assertEqual(env['OPEN_LAW_LENS_AGENT_PROFILE_KEY'], key)
                defaults = build_agent_launch_env(SimpleNamespace(), Path('/prompt'), Path('/workspace'), mode, None, key)
                self.assertFalse(set(PI_SELECTION_ENV_KEYS) & defaults.keys())

    def test_agent_failure_keeps_session_output_visible(self) -> None:
        class DummyWidget:
            def __init__(self) -> None:
                self.visible = False
                self.sensitive = False
                self.icon_name = ""
                self.tooltip = ""
                self.size_request = (0, 0)

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

            def set_sensitive(self, sensitive: bool) -> None:
                self.sensitive = sensitive

            def set_icon_name(self, icon_name: str) -> None:
                self.icon_name = icon_name

            def set_tooltip_text(self, tooltip: str) -> None:
                self.tooltip = tooltip

            def set_size_request(self, width: int, height: int) -> None:
                self.size_request = (width, height)

        session_widget = DummyWidget()
        subview_strip = DummyWidget()
        output_header = DummyWidget()
        output_toggle = DummyWidget()
        window = SimpleNamespace(
            _agent_active=False,
            _agent_failure_visible=True,
            _agent_last_answer_text="",
            _agent_search_output_visible=False,
            _agent_output_collapsed=False,
            _agent_output_toggle_button=output_toggle,
            _agent_output_header=output_header,
            _agent_subview_strip=subview_strip,
            _agent_save_answer_button=DummyWidget(),
            _agent_session_log_path=None,
            _agent_answer_scroller=DummyWidget(),
            _agent_session_widget=session_widget,
            _agent_subview_name="session",
            _agent_panel_height=240,
            _update_agent_panel_height=lambda **_kwargs: None,
        )

        OpenLawLensWindow._sync_agent_subviews(window)  # type: ignore[arg-type]

        self.assertTrue(output_toggle.visible)
        self.assertTrue(output_header.visible)
        self.assertTrue(subview_strip.visible)
        self.assertTrue(session_widget.visible)
        self.assertEqual(session_widget.size_request, (-1, 240))

        window._agent_output_collapsed = True
        OpenLawLensWindow._sync_agent_subviews(window)  # type: ignore[arg-type]
        self.assertTrue(output_header.visible)
        self.assertTrue(subview_strip.visible)
        self.assertFalse(session_widget.visible)

    def test_agent_answer_uses_measured_height_with_session_height_cap(self) -> None:
        class DummyScroller:
            def __init__(self) -> None:
                self.propagate_natural_height = False
                self.size_request = (0, 0)
                self.min_content_height = 0
                self.max_content_height = 0
                self.height_calls: list[tuple[str, int]] = []

            def set_propagate_natural_height(self, propagate: bool) -> None:
                self.propagate_natural_height = propagate

            def set_size_request(self, width: int, height: int) -> None:
                self.size_request = (width, height)

            def set_min_content_height(self, height: int) -> None:
                self.min_content_height = height
                self.height_calls.append(("min", height))

            def set_max_content_height(self, height: int) -> None:
                self.max_content_height = height
                self.height_calls.append(("max", height))

        class DummySession:
            def __init__(self) -> None:
                self.size_request = (0, 0)

            def set_size_request(self, width: int, height: int) -> None:
                self.size_request = (width, height)

        answer_scroller = DummyScroller()
        session_widget = DummySession()
        window = SimpleNamespace(
            get_allocated_height=lambda: 1200,
            _agent_panel_height=260,
            _agent_answer_content_height=108,
            _agent_answer_scroller=answer_scroller,
            _agent_session_widget=session_widget,
            _agent_subview_name="answer",
        )

        OpenLawLensWindow._update_agent_panel_height(  # type: ignore[arg-type]
            window,
            force=True,
        )

        self.assertEqual(window._agent_panel_height, 300)
        self.assertFalse(answer_scroller.propagate_natural_height)
        self.assertEqual(answer_scroller.size_request, (-1, 108))
        self.assertEqual(answer_scroller.min_content_height, 108)
        self.assertEqual(answer_scroller.max_content_height, 108)
        self.assertEqual(
            answer_scroller.height_calls,
            [("min", -1), ("max", 108), ("min", 108)],
        )
        self.assertEqual(session_widget.size_request, (-1, -1))

        window._agent_answer_content_height = 500
        OpenLawLensWindow._update_agent_panel_height(  # type: ignore[arg-type]
            window,
            force=True,
        )
        self.assertEqual(answer_scroller.size_request, (-1, 300))

        window._agent_subview_name = "session"
        OpenLawLensWindow._update_agent_panel_height(  # type: ignore[arg-type]
            window,
            force=True,
        )

        self.assertEqual(session_widget.size_request, (-1, 300))

    def test_agent_answer_height_measurement_includes_wrapping_and_margins(self) -> None:
        class DummyBuffer:
            @staticmethod
            def get_char_count() -> int:
                return 25

            @staticmethod
            def get_end_iter() -> object:
                return object()

        class DummyView:
            @staticmethod
            def get_line_yrange(_text_iter: object) -> tuple[int, int]:
                return 40, 48

            @staticmethod
            def get_top_margin() -> int:
                return 10

            @staticmethod
            def get_bottom_margin() -> int:
                return 10

        window = SimpleNamespace(
            _agent_answer_view=DummyView(),
            _agent_answer_buffer=DummyBuffer(),
        )

        height = OpenLawLensWindow._measure_agent_answer_content_height(  # type: ignore[arg-type]
            window
        )

        self.assertEqual(height, 40 + 48 + 10 + 10 + AGENT_ANSWER_HEIGHT_PADDING)

    def test_agent_nonzero_exit_reports_failure_and_selects_session(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._agent_pid = 42
                self._agent_active = True
                self._agent_failure_visible = False
                self.status = ""
                self.subview = ""

            def _poll_agent_answer(self) -> bool:
                return False

            def _invalidate_agent_followup(self) -> None:
                return None

            def _set_agent_subview(self, subview: str) -> None:
                self.subview = subview

            def _set_status(self, status: str) -> None:
                self.status = status

        window = DummyWindow()

        OpenLawLensWindow._on_agent_exited(  # type: ignore[arg-type]
            window,
            object(),
            2 << 8,
        )

        self.assertIsNone(window._agent_pid)
        self.assertFalse(window._agent_active)
        self.assertTrue(window._agent_failure_visible)
        self.assertEqual(window.subview, "session")
        self.assertEqual(
            window.status,
            "Embedded agent failed with exit code 2. Review the Session output.",
        )

    def test_zero_exit_does_not_clear_incomplete_response_failure(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._agent_pid = 42
                self._agent_active = True
                self._agent_failure_visible = True
                self.status = ""
                self.sync_count = 0

            def _poll_agent_answer(self) -> bool:
                return False

            def _invalidate_agent_followup(self) -> None:
                return None

            def _sync_agent_subviews(self) -> None:
                self.sync_count += 1

            def _set_status(self, status: str) -> None:
                self.status = status

        window = DummyWindow()

        OpenLawLensWindow._on_agent_exited(  # type: ignore[arg-type]
            window,
            object(),
            0,
        )

        self.assertIsNone(window._agent_pid)
        self.assertFalse(window._agent_active)
        self.assertTrue(window._agent_failure_visible)
        self.assertEqual(window.sync_count, 1)
        self.assertEqual(window.status, "")

    def _make_session_sync_window(
        self,
        session_log: object = None,
        **extra: object,
    ) -> SimpleNamespace:
        class SessionWidget:
            def __init__(self) -> None:
                self.visible = False
                self.sensitive = False
                self.icon_name = ""
                self.tooltip = ""
                self.size_request = (0, 0)

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

            def set_sensitive(self, sensitive: bool) -> None:
                self.sensitive = sensitive

            def set_icon_name(self, icon_name: str) -> None:
                self.icon_name = icon_name

            def set_tooltip_text(self, tooltip: str) -> None:
                self.tooltip = tooltip

            def set_size_request(self, width: int, height: int) -> None:
                self.size_request = (width, height)

        window = SimpleNamespace(
            _agent_active=False,
            _agent_failure_visible=False,
            _agent_last_answer_text="",
            _agent_search_output_visible=False,
            _agent_output_collapsed=False,
            _agent_output_toggle_button=SessionWidget(),
            _agent_output_header=SessionWidget(),
            _agent_subview_strip=SessionWidget(),
            _agent_save_answer_button=SessionWidget(),
            _agent_session_log_path=session_log,
            _agent_answer_scroller=SessionWidget(),
            _agent_session_widget=SessionWidget(),
            _agent_subview_name="session",
            _agent_panel_height=240,
            _agent_answer_turn_count=0,
            _update_agent_panel_height=lambda **_kwargs: None,
        )
        for key, value in extra.items():
            setattr(window, key, value)
        return window

    def test_session_and_save_controls_without_trace_export(self) -> None:
        window = self._make_session_sync_window(_agent_active=True)
        OpenLawLensWindow._sync_agent_subviews(window)
        self.assertTrue(window._agent_session_widget.visible)
        self.assertFalse(window._agent_save_answer_button.sensitive)
        window._agent_last_answer_text = "Synthetic answer"
        OpenLawLensWindow._sync_agent_subviews(window)
        self.assertFalse(window._agent_save_answer_button.sensitive)
        window._agent_answer_eligible = True
        OpenLawLensWindow._sync_agent_subviews(window)
        self.assertTrue(window._agent_save_answer_button.sensitive)

    def test_poll_agent_answer_retains_session_discovery_for_failed_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir) / "workspace"
            session_log = workspace / "pi-sessions" / "session.jsonl"
            session_log.parent.mkdir(parents=True)
            session_log.write_text(
                json.dumps({"type": "session", "cwd": str(workspace)}) + "\n"
                + json.dumps(
                    {
                        "type": "message",
                        "message": {
                            "role": "assistant",
                            "stopReason": "toolUse",
                            "content": [{"type": "text", "text": "working"}],
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            window = self._make_session_sync_window(
                _agent_workspace_path=workspace,
                _agent_answer_poll_id=7,
            )
            window._sync_agent_subviews = (  # type: ignore[method-assign]
                lambda: OpenLawLensWindow._sync_agent_subviews(window)
            )

            window._agent_mode = AGENT_MODE_GENERAL
            window._case_agent_text_sources = []
            window._set_composer_idle = lambda: None
            window._set_agent_subview = lambda name: None
            window._set_status = lambda text: None
            window._agent_answer_prepared = lambda *args: OpenLawLensWindow._agent_answer_prepared(window, *args)
            window._finish_agent_answer_work = lambda *args: OpenLawLensWindow._finish_agent_answer_work(window, *args)
            with patch("open_law_lens.app.threading.Thread") as thread, patch(
                "open_law_lens.app.GLib.idle_add", side_effect=lambda callback, *args: callback(*args),
            ):
                result = OpenLawLensWindow._poll_agent_answer(window)
                thread.call_args.kwargs["target"]()

            self.assertFalse(result)
            self.assertIsNone(window._agent_answer_poll_id)
            self.assertEqual(window._agent_session_log_path, session_log)

    def test_reader_source_provider_uses_dim_header_label(self) -> None:
        class DummyLabel:
            def __init__(self, text: str = "") -> None:
                self.text = text
                self.visible = False

            def set_text(self, text: str) -> None:
                self.text = text

            def get_text(self) -> str:
                return self.text

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

        DummyLabel.set_tooltip_text = lambda self, value: setattr(self, "tooltip", value)
        DummyLabel.set_ellipsize = lambda self, value: setattr(self, "ellipsize", value)
        DummyLabel.set_max_width_chars = lambda self, value: setattr(self, "max_width", value)
        window = SimpleNamespace(
            reader_header_label=DummyLabel("In re Example (2026) 1 Cal.5th 2"),
            reader_source_label=DummyLabel(),
        )

        OpenLawLensWindow._set_reader_source_provider(  # type: ignore[arg-type]
            window,
            "google_scholar",
        )

        self.assertEqual(window.reader_source_label.text, "Source: Google Scholar")
        self.assertTrue(window.reader_source_label.visible)
        self.assertIsNone(window.reader_source_label.tooltip)
        self.assertEqual(window.reader_source_label.max_width, -1)

        window._reader_source_url = "https://scocal.stanford.edu/opinion/example"
        OpenLawLensWindow._set_reader_source_provider(window, "external_web")
        source = window.reader_source_label
        self.assertEqual(source.text, "Source: Stanford Law School (scocal.stanford.edu)")
        self.assertEqual(source.tooltip, source.text)
        self.assertEqual(source.max_width, 24)
        self.assertEqual(source.ellipsize.value_nick, "end")
        for provider in ("courtlistener", "google_scholar", "california_courts",
                         "manual_import", "unknown"):
            OpenLawLensWindow._set_reader_source_provider(window, provider)
            self.assertIsNone(source.tooltip)
            self.assertEqual(source.max_width, -1)
            self.assertEqual(source.ellipsize.value_nick, "none")

    def test_reader_masthead_clears_metadata_source_and_formatted_citation(self) -> None:
        class DummyLabel:
            def __init__(self) -> None:
                self.text = ""
                self.visible = False

            def set_text(self, text: str) -> None:
                self.text = text

            def get_text(self) -> str:
                return self.text

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

        class DummyBox:
            def __init__(self) -> None:
                self.visible = False

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

        DummyLabel.set_tooltip_text = lambda self, value: setattr(self, "tooltip", value)
        DummyLabel.set_ellipsize = lambda self, value: setattr(self, "ellipsize", value)
        DummyLabel.set_max_width_chars = lambda self, value: setattr(self, "max_width", value)
        formatted = FormattedCitation(
            plain_text="Example v. State (2020) 1 Cal.5th 1",
            html_text="<i>Example v. State</i> (2020) 1 Cal.5th 1",
        )
        window = SimpleNamespace(
            reader_header_label=DummyLabel(),
            reader_header_metadata_label=DummyLabel(),
            reader_source_label=DummyLabel(),
            reader_header_box=DummyBox(),
            reader_clipboard_button=None,
            reader_subsequent_treatment_button=None,
        )

        OpenLawLensWindow._set_reader_header(  # type: ignore[arg-type]
            window,
            "Example v. State",
            formatted,
            {"id": 42},
            "(2020) 1 Cal.5th 1",
        )
        OpenLawLensWindow._set_reader_source_provider(  # type: ignore[arg-type]
            window,
            "google_scholar",
        )

        self.assertIs(window._reader_header_citation, formatted)
        self.assertEqual(window.reader_header_metadata_label.text, "(2020) 1 Cal.5th 1")
        self.assertTrue(window.reader_header_metadata_label.visible)
        self.assertTrue(window.reader_source_label.visible)
        self.assertTrue(window.reader_header_box.visible)

        window._reader_source_url = "https://scocal.stanford.edu/opinion/example"
        OpenLawLensWindow._set_reader_source_provider(window, "external_web")
        self.assertIsNotNone(window.reader_source_label.tooltip)
        OpenLawLensWindow._set_reader_header(window, "")  # type: ignore[arg-type]

        self.assertIsNone(window.reader_source_label.tooltip)
        self.assertEqual(window.reader_source_label.max_width, -1)
        self.assertEqual(window.reader_source_label.ellipsize.value_nick, "none")
        self.assertIsNone(window._reader_header_citation)
        self.assertEqual(window.reader_header_label.text, "")
        self.assertEqual(window.reader_header_metadata_label.text, "")
        self.assertFalse(window.reader_header_metadata_label.visible)
        self.assertEqual(window.reader_source_label.text, "")
        self.assertFalse(window.reader_source_label.visible)
        self.assertFalse(window.reader_header_box.visible)

    def test_prior_brief_agent_uses_bundled_library_icon(self) -> None:
        icon_ref = resources.files("open_law_lens").joinpath(
            "icons",
            "hicolor",
            "scalable",
            "actions",
            "library-symbolic.svg",
        )

        self.assertEqual(AGENT_MODE_ICONS[AGENT_MODE_BRIEF], "library-symbolic")
        self.assertTrue(icon_ref.is_file())
        self.assertIn("<svg", icon_ref.read_text(encoding="utf-8"))

    def test_query_mode_presentation_centralizes_composer_copy(self) -> None:
        self.assertEqual(
            QUERY_MODE_PRESENTATION[AGENT_MODE_GENERAL],
            {
                "placeholder": "Ask a California law question",
                "description": "Research California law; includes the checked Current Case.",
                "submit": "Ask",
            },
        )
        self.assertEqual(
            QUERY_MODE_PRESENTATION[AGENT_MODE_CASE]["description"],
            "Uses marked cache items and the checked Current Case.",
        )
        self.assertEqual(
            QUERY_MODE_PRESENTATION[AGENT_MODE_BRIEF]["description"],
            "Uses indexed prior briefs and the checked Current Case.",
        )
        self.assertEqual(
            QUERY_MODE_PRESENTATION[QUERY_MODE_BRIEF_SEARCH],
            {
                "placeholder": "Search an exact phrase across prior briefs",
                "description": "Exact-phrase local search; does not use the Agent.",
                "submit": "Search",
            },
        )

    def test_query_mode_labels_include_local_brief_search(self) -> None:
        self.assertEqual(
            [
                QUERY_MODE_LABELS[AGENT_MODE_GENERAL],
                QUERY_MODE_LABELS[AGENT_MODE_CASE],
                QUERY_MODE_LABELS[AGENT_MODE_BRIEF],
                QUERY_MODE_LABELS[QUERY_MODE_BRIEF_SEARCH],
            ],
            [
                "Law",
                "Research Cache",
                "Prior Briefs",
                "Search Briefs",
            ],
        )
        self.assertEqual(
            AGENT_MODE_ICONS[QUERY_MODE_BRIEF_SEARCH],
            "system-search-symbolic",
        )

    def test_query_scope_strip_has_four_consecutive_modes(self) -> None:
        class DummyWindow:
            def _build_agent_mode_button(self, mode: str) -> Gtk.ToggleButton:
                return Gtk.ToggleButton(label=mode)

        strip = OpenLawLensWindow._build_query_action_strip(  # type: ignore[arg-type]
            DummyWindow()
        )
        children: list[Gtk.Widget] = []
        child = strip.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()

        self.assertEqual(
            [button.get_label() for button in children],
            [AGENT_MODE_GENERAL, AGENT_MODE_CASE, AGENT_MODE_BRIEF,
             QUERY_MODE_BRIEF_SEARCH],
        )
        self.assertEqual(len(children), 4)
        self.assertTrue(all(isinstance(child, Gtk.ToggleButton) for child in children))

    def test_composer_places_case_question_and_argument_analysis_after_intact_scope_strip(self) -> None:
        class DummyWindow:
            def _build_query_action_strip(self) -> Gtk.Widget:
                return OpenLawLensWindow._build_query_action_strip(self)  # type: ignore[arg-type]

            _build_agent_mode_button = OpenLawLensWindow._build_agent_mode_button
            _build_argument_analysis_button = OpenLawLensWindow._build_argument_analysis_button
            _on_argument_analysis_clicked = Mock()
            _build_labeled_icon = staticmethod(OpenLawLensWindow._build_labeled_icon)
            _on_agent_mode_button_toggled = OpenLawLensWindow._on_agent_mode_button_toggled
            _set_agent_mode = OpenLawLensWindow._set_agent_mode
            _scope_presentation = OpenLawLensWindow._scope_presentation
            _refresh_agent_followup_state = OpenLawLensWindow._refresh_agent_followup_state

            def __init__(self) -> None:
                self._agent_mode_buttons = {}
                self._selected_agent_mode = AGENT_MODE_GENERAL
                self._agent_mode_toggle_guard = False
                self._agent_followup_session_active = Mock(return_value=False)
                self._set_composer_idle = Mock()
                self._clear_brief_search_session = Mock()
                self._on_agent_launch = Mock()

            def _on_agent_question_changed(self, *_args: object) -> None:
                pass

            def _on_agent_followup_activate(self, *_args: object) -> None:
                pass

            def _on_agent_followup_changed(self, *_args: object) -> None:
                pass

        window = DummyWindow()
        composer = OpenLawLensWindow._build_agent_ask_bar(window)  # type: ignore[arg-type]
        controls = composer.get_first_child()
        self.assertIsInstance(controls, Gtk.FlowBox)
        self.assertTrue(controls.has_css_class("composer-controls"))
        self.assertFalse(controls.get_focusable())
        self.assertEqual(controls.get_selection_mode(), Gtk.SelectionMode.NONE)
        self.assertEqual(controls.get_min_children_per_line(), 1)
        self.assertEqual(controls.get_max_children_per_line(), 2)
        strip_wrapper = controls.get_child_at_index(0)
        question_wrapper = controls.get_child_at_index(1)
        self.assertIsNone(controls.get_child_at_index(2))
        self.assertFalse(strip_wrapper.get_focusable())
        self.assertFalse(question_wrapper.get_focusable())
        strip = strip_wrapper.get_child()
        case_workflows = question_wrapper.get_child()
        question_button = case_workflows.get_first_child()
        analysis_button = question_button.get_next_sibling()
        self.assertIsInstance(analysis_button, Gtk.Button)
        content = analysis_button.get_child()
        self.assertEqual(content.get_last_child().get_text(), 'Scrutinize Arguments')
        self.assertEqual(content.get_first_child().get_icon_name(), 'argument-analysis-symbolic')
        self.assertIsNone(analysis_button.get_next_sibling())
        analysis_button.emit('clicked')
        window._on_argument_analysis_clicked.assert_called_once_with(analysis_button)
        self.assertEqual(
            [strip.get_first_child().get_child().get_last_child().get_text(),
             strip.get_first_child().get_next_sibling().get_child().get_last_child().get_text()],
            ["Law", "Research Cache"],
        )
        self.assertEqual(strip.get_last_child().get_child().get_last_child().get_text(),
                         "Search Briefs")
        self.assertIsInstance(question_button, Gtk.ToggleButton)
        self.assertEqual(question_button.get_child().get_last_child().get_text(),
                         "Case Question")
        self.assertFalse(question_button.has_css_class("composer-case-question"))
        self.assertEqual(len(window._agent_mode_buttons), 5)
        for button in window._agent_mode_buttons.values():
            self.assertIsInstance(button, Gtk.ToggleButton)
            self.assertTrue(button.has_css_class("composer-scope-button"))
        status_row = controls.get_next_sibling()
        self.assertIsInstance(status_row, Gtk.Box)
        choice_slot = status_row.get_next_sibling()
        self.assertIs(choice_slot, window._argument_analysis_choice_slot)
        self.assertFalse(choice_slot.get_visible())
        self.assertIs(choice_slot.get_next_sibling(), window._agent_ask_row)
        self.assertEqual(window._selected_agent_mode, AGENT_MODE_GENERAL)
        for mode, button in window._agent_mode_buttons.items():
            with self.subTest(mode=mode):
                button.emit("clicked")
                self.assertEqual(window._selected_agent_mode, mode)
                self.assertEqual(
                    [name for name, item in window._agent_mode_buttons.items()
                     if item.get_active()],
                    [mode],
                )
                self.assertEqual(
                    [name for name, item in window._agent_mode_buttons.items()
                     if item.has_css_class("focus-ai-view-active")],
                    [mode],
                )
                self.assertEqual(
                    window._agent_followup_entry.get_visible(),
                    mode not in (QUERY_MODE_BRIEF_SEARCH, AGENT_MODE_APPEAL),
                )
                # Clicking the selected mode cannot leave all five inactive.
                button.emit("clicked")
                self.assertTrue(button.get_active())
                self.assertEqual(
                    sum(item.get_active() for item in window._agent_mode_buttons.values()),
                    1,
                )
                window._on_agent_launch.assert_not_called()

    def test_composer_css_scopes_wrapper_reset_and_uniform_button_states(self) -> None:
        import cairo
        from gi.repository import Adw

        Adw.init()

        def paint(widget: Gtk.Widget) -> bytes:
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 100, 40)
            Gtk.render_background(widget.get_style_context(), cairo.Context(surface),
                                  0, 0, 100, 40)
            surface.flush()
            offset = 20 * surface.get_stride() + 50 * 4
            return bytes(surface.get_data()[offset:offset + 4])

        controls = ComposerControls()
        controls.add_css_class("composer-controls")
        strip = Gtk.Box()
        controls.insert(strip, -1)
        buttons = []
        for index in range(5):
            button = Gtk.ToggleButton(label="Mode")
            button.add_css_class("flat")
            button.add_css_class("composer-scope-button")
            if index < 4:
                strip.append(button)
            else:
                controls.insert(button, -1)
            buttons.append(button)
        unrelated = Gtk.FlowBox()
        unrelated.insert(Gtk.Button(label="Unrelated"), -1)
        unrelated_wrapper = unrelated.get_child_at_index(0)
        unrelated_wrapper.set_state_flags(Gtk.StateFlags.PRELIGHT, True)
        original_hover = paint(unrelated_wrapper)
        original_padding = unrelated_wrapper.get_style_context().get_padding()
        owner = SimpleNamespace(_css_provider=None)
        try:
            with patch("open_law_lens.app.load_config", return_value=AppConfig()):
                OpenLawLensWindow._install_css(owner)  # type: ignore[arg-type]
            for index in range(2):
                wrapper = controls.get_child_at_index(index)
                for flags in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.PRELIGHT,
                              Gtk.StateFlags.ACTIVE, Gtk.StateFlags.SELECTED,
                              Gtk.StateFlags.SELECTED | Gtk.StateFlags.PRELIGHT):
                    wrapper.set_state_flags(flags, True)
                    self.assertEqual(paint(wrapper), bytes(4))
                    padding = wrapper.get_style_context().get_padding()
                    self.assertEqual((padding.left, padding.right), (0, 0))
                    self.assertEqual((padding.top, padding.bottom),
                                     (original_padding.top, original_padding.bottom))
                    border = wrapper.get_style_context().get_border()
                    self.assertEqual((border.top, border.right, border.bottom, border.left),
                                     (0, 0, 0, 0))
            self.assertEqual(paint(unrelated_wrapper), original_hover)
            padding = unrelated_wrapper.get_style_context().get_padding()
            self.assertEqual((padding.top, padding.right, padding.bottom, padding.left),
                             (original_padding.top, original_padding.right,
                              original_padding.bottom, original_padding.left))
            for selected in (False, True):
                colors = []
                for flags in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.PRELIGHT,
                              Gtk.StateFlags.ACTIVE):
                    for button in buttons:
                        if selected:
                            button.add_css_class("focus-ai-view-active")
                        else:
                            button.remove_css_class("focus-ai-view-active")
                        button.set_state_flags(flags, True)
                    samples = [paint(button) for button in buttons]
                    self.assertTrue(all(sample == samples[0] for sample in samples))
                    colors.append(samples[0])
                if selected:
                    self.assertEqual(colors[0], colors[1])
                    self.assertEqual(colors[0], colors[2])
                    self.assertGreater(colors[0][3], 0)
                else:
                    self.assertNotEqual(colors[0], colors[1])  # native local hover
            for button in buttons:
                button.set_state_flags(Gtk.StateFlags.FOCUSED | Gtk.StateFlags.FOCUS_VISIBLE,
                                       True)
                snapshot = Gtk.Snapshot()
                snapshot.render_focus(button.get_style_context(), 0, 0, 100, 40)
                outline = snapshot.to_node()
                self.assertIsNotNone(outline)
                self.assertEqual(list(outline.get_widths()), [2] * 4)
                self.assertTrue(all(color.alpha > 0 for color in outline.get_colors()))
        finally:
            if owner._css_provider is not None:
                Gtk.StyleContext.remove_provider_for_display(
                    Gdk.Display.get_default(), owner._css_provider
                )

    def test_question_changes_clear_inline_error(self) -> None:
        idle = MagicMock()
        entry = SimpleNamespace(get_text=lambda: "  question  ")
        window = SimpleNamespace(
            _composer_message_is_error=True,
            _set_composer_idle=idle,
        )

        OpenLawLensWindow._on_agent_question_changed(  # type: ignore[arg-type]
            window, entry
        )

        idle.assert_called_once_with()

    def test_followup_field_hides_for_local_brief_search(self) -> None:
        class FakeEntry:
            def __init__(self) -> None:
                self.visible = True
                self.sensitive = True
                self.tooltip = ""

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

            def set_sensitive(self, sensitive: bool) -> None:
                self.sensitive = sensitive

            def set_tooltip_text(self, tooltip: str) -> None:
                self.tooltip = tooltip

        class FakeRow:
            def __init__(self) -> None:
                self.homogeneous = True

            def set_homogeneous(self, homogeneous: bool) -> None:
                self.homogeneous = homogeneous

        entry = FakeEntry()
        row = FakeRow()
        window = SimpleNamespace(
            _agent_followup_entry=entry,
            _agent_ask_row=row,
            _selected_agent_mode=QUERY_MODE_BRIEF_SEARCH,
            _agent_followup_session_active=lambda: True,
            _live_agent_workflow_label=lambda: "Law",
        )

        OpenLawLensWindow._refresh_agent_followup_state(window)  # type: ignore[arg-type]
        self.assertFalse(entry.visible)
        self.assertFalse(row.homogeneous)

        window._selected_agent_mode = AGENT_MODE_APPEAL
        OpenLawLensWindow._refresh_agent_followup_state(window)  # type: ignore[arg-type]
        self.assertFalse(entry.visible)
        self.assertFalse(row.homogeneous)

        window._selected_agent_mode = AGENT_MODE_GENERAL
        OpenLawLensWindow._refresh_agent_followup_state(window)  # type: ignore[arg-type]
        self.assertTrue(entry.visible)
        self.assertTrue(row.homogeneous)
        self.assertTrue(entry.sensitive)
        self.assertIn("Law", entry.tooltip)

    def test_followup_submission_reveals_session_and_keeps_question(self) -> None:
        class FakeEntry:
            def __init__(self, text: str = "") -> None:
                self.text = text
                self.visible = True
                self.sensitive = True
                self.tooltip = ""

            def get_text(self) -> str:
                return self.text

            def set_text(self, text: str) -> None:
                self.text = text

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

            def set_sensitive(self, sensitive: bool) -> None:
                self.sensitive = sensitive

            def set_tooltip_text(self, tooltip: str) -> None:
                self.tooltip = tooltip

        class FakeTerminal:
            def __init__(self) -> None:
                self.focused = False

            def grab_focus(self) -> None:
                self.focused = True

        class FakeRow:
            def set_homogeneous(self, _homogeneous: bool) -> None:
                return None

        entry = FakeEntry("And the father?")
        terminal = FakeTerminal()
        window = SimpleNamespace(
            _agent_followup_generation=5,
            _agent_answer_turn_count=1,
            _sync_agent_subviews=lambda: None,
            _agent_followup_pending=True,
            _agent_followup_entry=entry,
            _agent_followup_draft="And the father?",
            _agent_followup_endpoint=object(),
            _agent_terminal_active=True,
            _agent_terminal=terminal,
            _agent_ask_row=FakeRow(),
            _selected_agent_mode=AGENT_MODE_GENERAL,
            _agent_followup_live_mode=AGENT_MODE_CASE,
            subviews=[],
            statuses=[],
        )
        window._set_agent_subview = lambda name: window.subviews.append(name)
        window._set_composer_busy = lambda text: window.statuses.append(text)
        window._agent_followup_session_active = lambda: True
        window._live_agent_workflow_label = lambda: "Research Cache"
        window._refresh_agent_followup_state = (
            lambda: OpenLawLensWindow._refresh_agent_followup_state(window)
        )

        OpenLawLensWindow._on_agent_followup_result(  # type: ignore[arg-type]
            window, 5, "And the father?", "busy", ""
        )

        self.assertEqual(window.subviews, [AGENT_SUBVIEW_SESSION])
        self.assertTrue(terminal.focused)
        self.assertEqual(entry.get_text(), "And the father?")
        self.assertEqual(window._agent_followup_draft, "And the father?")
        self.assertFalse(window._agent_followup_pending)
        self.assertTrue(window.statuses)

    def test_spoken_followup_replaces_existing_question(self) -> None:
        class FakeEntry:
            def __init__(self, text: str = "") -> None:
                self.text = text

            def get_text(self) -> str:
                return self.text

            def set_text(self, text: str) -> None:
                self.text = text

        entry = FakeEntry("And the father?")
        submitted: list[str] = []
        window = SimpleNamespace(
            _agent_followup_entry=entry,
            _agent_followup_draft="And the father?",
            _agent_followup_pending=False,
            _agent_followup_endpoint=object(),
            _agent_terminal_active=True,
        )
        window._focus_agent_followup_entry = lambda: None
        window._set_composer_error = lambda _text: None
        window._agent_followup_session_active = lambda: True
        window._submit_agent_followup = lambda text: submitted.append(text)

        with tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8"
        ) as handle:
            handle.write("What about the mother?\n")
            source = Path(handle.name)
        try:
            with patch("open_law_lens.app.DEFAULT_SPEECH_QUESTION_FILE", source):
                OpenLawLensWindow.submit_speech_followup(window)  # type: ignore[arg-type]
        finally:
            source.unlink()

        self.assertEqual(submitted, ["What about the mother?"])
        self.assertEqual(entry.get_text(), "What about the mother?")

    def test_focus_agent_followup_entry_expands_and_focuses(self) -> None:
        class FakeEntry:
            def __init__(self) -> None:
                self.focused = False
                self.selected: tuple[int, int] | None = None

            def grab_focus(self) -> None:
                self.focused = True

            def select_region(self, start: int, end: int) -> None:
                self.selected = (start, end)

        entry = FakeEntry()
        window = SimpleNamespace(
            _agent_output_collapsed=True,
            _agent_followup_entry=entry,
            subviews=[],
        )
        window._set_agent_subview = lambda name: window.subviews.append(name)

        # Regression: this used to call Focus's _set_ai_panel_visible, which does
        # not exist here, so the follow-up D-Bus actions crashed with AttributeError.
        OpenLawLensWindow._focus_agent_followup_entry(window)  # type: ignore[arg-type]

        self.assertFalse(window._agent_output_collapsed)
        self.assertEqual(window.subviews, [AGENT_SUBVIEW_ANSWER])
        self.assertTrue(entry.focused)
        self.assertEqual(entry.selected, (0, -1))

    def test_status_dispatcher_routes_context_and_transient_feedback(self) -> None:
        window = SimpleNamespace(
            _agent_active=False,
            _set_composer_error=MagicMock(),
            _set_composer_busy=MagicMock(),
            _set_composer_idle=MagicMock(),
            _set_composer_message=MagicMock(),
            _set_reader_busy=MagicMock(),
            _show_toast=MagicMock(),
        )

        OpenLawLensWindow._set_status(  # type: ignore[arg-type]
            window, "Embedded terminal is unavailable."
        )
        window._set_composer_error.assert_called_once_with(
            "Embedded terminal is unavailable."
        )
        OpenLawLensWindow._set_status(  # type: ignore[arg-type]
            window, "Pinpoint citation copied."
        )
        window._show_toast.assert_called_once_with(
            "Pinpoint citation copied.", error=False
        )
        OpenLawLensWindow._set_status(  # type: ignore[arg-type]
            window, "Match 2 of 7 · Brief 1 of 3"
        )
        window._set_composer_message.assert_called_once_with(
            "Match 2 of 7 · Brief 1 of 3", search_summary=True
        )
        window._agent_active = True
        OpenLawLensWindow._set_status(  # type: ignore[arg-type]
            window, "Agent final answer mirrored."
        )
        window._set_composer_idle.assert_called_once_with()

    def test_focus_brief_search_selects_mode_and_focuses_entry(self) -> None:
        entry = object()
        set_mode = MagicMock()
        focus_entry = MagicMock()
        window = SimpleNamespace(
            agent_question_entry=entry,
            _set_agent_mode=set_mode,
            _focus_entry_and_select_text=focus_entry,
        )

        OpenLawLensWindow._on_focus_brief_search(  # type: ignore[arg-type]
            window,
            MagicMock(),
            None,
        )

        set_mode.assert_called_once_with(QUERY_MODE_BRIEF_SEARCH)
        focus_entry.assert_called_once_with(entry)

    def test_control_g_prefers_visible_local_find_then_cross_brief_search(self) -> None:
        moves: list[tuple[str, int]] = []

        class FindBar:
            visible = True

            def get_visible(self) -> bool:
                return self.visible

        class Window:
            _reader_find_bar = FindBar()
            _brief_search_groups = [object()]

            def _move_reader_find_match(self, direction: int) -> None:
                moves.append(("reader", direction))

            def _move_brief_search_match(self, direction: int) -> None:
                moves.append(("brief", direction))

        window = Window()
        OpenLawLensWindow._on_reader_find_key_pressed(  # type: ignore[arg-type]
            window,
            object(),
            Gdk.KEY_g,
            0,
            Gdk.ModifierType.CONTROL_MASK,
        )
        window._reader_find_bar.visible = False
        OpenLawLensWindow._on_reader_find_key_pressed(  # type: ignore[arg-type]
            window,
            object(),
            Gdk.KEY_g,
            0,
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK,
        )

        self.assertEqual(moves, [("reader", 1), ("brief", -1)])

    def test_window_activation_refreshes_current_case_without_reloading_reader(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.refresh_count = 0

            def is_active(self) -> bool:
                return True

            def _refresh_current_case_context(self) -> CurrentCaseSocf | None:
                self.refresh_count += 1
                return CurrentCaseSocf(
                    case_name="B123456_Test",
                    case_dir=Path("/case"),
                    path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
                )

            def _open_current_case_socf(self) -> None:
                raise AssertionError("Window activation must not reload reader text")

        window = DummyWindow()

        OpenLawLensWindow._on_window_active_changed(  # type: ignore[arg-type]
            window,
            MagicMock(),
            MagicMock(),
        )

        self.assertEqual(window.refresh_count, 1)

    def test_inactive_window_does_not_refresh_current_case(self) -> None:
        class DummyWindow:
            def is_active(self) -> bool:
                return False

            def _refresh_current_case_context(self) -> None:
                raise AssertionError("Inactive windows must not refresh current-case state")

        OpenLawLensWindow._on_window_active_changed(  # type: ignore[arg-type]
            DummyWindow(),
            MagicMock(),
            MagicMock(),
        )

    def test_current_case_context_hides_check_when_socf_is_unavailable(self) -> None:
        check = Gtk.CheckButton()
        title = Gtk.Label()
        subtitle = Gtk.Label()
        cache = MagicMock()
        sync_documents = MagicMock()
        cache.is_current_case_context_selected.return_value = True
        window = SimpleNamespace(
            client=SimpleNamespace(cache=cache),
            _current_case_name="",
            _current_case_socf_path=None,
            _current_case_error="",
            _current_case_outline_case_name="",
            _current_case_context_title=title,
            _current_case_context_subtitle=subtitle,
            _current_case_context_check=check,
            _current_case_context_toggle_guard=False,
            _clear_current_case_outline=MagicMock(),
            _sync_current_case_document_rows=sync_documents,
        )

        with (
            patch(
                "open_law_lens.app.current_case_socf",
                side_effect=CurrentCaseError("SOCF ODT not found"),
            ),
            patch("open_law_lens.app.read_current_case", return_value="B123456_Test"),
        ):
            resolved = OpenLawLensWindow._refresh_current_case_context(  # type: ignore[arg-type]
                window
            )

        self.assertIsNone(resolved)
        self.assertEqual(title.get_text(), "B123456_Test")
        self.assertEqual(subtitle.get_text(), "SOCF unavailable")
        self.assertTrue(check.get_active())
        self.assertFalse(check.get_sensitive())
        self.assertFalse(check.get_visible())
        sync_documents.assert_called_once_with("B123456_Test")

    def test_current_case_context_restores_check_when_socf_becomes_available(self) -> None:
        check = Gtk.CheckButton()
        check.set_visible(False)
        check.set_sensitive(False)
        title = Gtk.Label()
        subtitle = Gtk.Label()
        cache = MagicMock()
        sync_documents = MagicMock()
        cache.is_current_case_context_selected.return_value = False
        window = SimpleNamespace(
            client=SimpleNamespace(cache=cache),
            _current_case_name="B123456_Test",
            _current_case_socf_path=None,
            _current_case_error="SOCF ODT not found",
            _current_case_outline_case_name="",
            _current_case_context_title=title,
            _current_case_context_subtitle=subtitle,
            _current_case_context_check=check,
            _current_case_context_toggle_guard=False,
            _clear_current_case_outline=MagicMock(),
            _sync_current_case_document_rows=sync_documents,
        )
        current_case = CurrentCaseSocf(
            case_name="B123456_Test",
            case_dir=Path("/case/B123456_Test"),
            path=Path("/case/B123456_Test/SOCF/B123456_SOCF_JM.odt"),
        )

        with patch("open_law_lens.app.current_case_socf", return_value=current_case):
            resolved = OpenLawLensWindow._refresh_current_case_context(  # type: ignore[arg-type]
                window
            )

        self.assertEqual(resolved, current_case)
        self.assertEqual(title.get_text(), "B123456_Test")
        self.assertEqual(subtitle.get_text(), "Statement of Case and Facts")
        self.assertTrue(check.get_visible())
        self.assertTrue(check.get_sensitive())
        self.assertFalse(check.get_active())
        sync_documents.assert_called_once_with(current_case.case_name, current_case.case_dir)

    def test_current_case_row_activation_explicitly_reloads_reader(self) -> None:
        case_list = MagicMock()
        open_current_case = MagicMock()
        window = SimpleNamespace(
            case_list=case_list,
            _open_current_case_socf=open_current_case,
        )

        OpenLawLensWindow._on_current_case_context_activated(  # type: ignore[arg-type]
            window,
            MagicMock(),
            MagicMock(),
        )

        case_list.unselect_all.assert_called_once_with()
        open_current_case.assert_called_once_with()

    def test_current_case_refresh_selects_context_and_reloads_reader(self) -> None:
        case_list = MagicMock()
        current_case_list = MagicMock()
        current_case_row = object()
        open_current_case = MagicMock()
        window = SimpleNamespace(
            case_list=case_list,
            _current_case_context_list=current_case_list,
            _current_case_context_row=current_case_row,
            _open_current_case_socf=open_current_case,
        )

        OpenLawLensWindow._on_refresh_current_case_clicked(  # type: ignore[arg-type]
            window,
            MagicMock(),
        )

        case_list.unselect_all.assert_called_once_with()
        current_case_list.select_row.assert_called_once_with(current_case_row)
        open_current_case.assert_called_once_with()

    def test_current_case_document_activation_opens_markdown_report(self) -> None:
        case_list = MagicMock()
        current_case_list = MagicMock()
        open_document = MagicMock()
        document = CurrentCaseDocument(
            kind="reply",
            title="Suggested Reply Arguments",
            path=Path("/case/ReplyPrep/suggested_reply_arguments.md"),
            relative_path=Path("ReplyPrep/suggested_reply_arguments.md"),
        )
        row = MagicMock()
        setattr(row, "_open_law_lens_current_case_document", document)
        window = SimpleNamespace(
            case_list=case_list,
            _current_case_context_list=current_case_list,
            _open_current_case_document=open_document,
        )

        OpenLawLensWindow._on_current_case_document_activated(  # type: ignore[arg-type]
            window,
            MagicMock(),
            row,
        )

        case_list.unselect_all.assert_called_once_with()
        current_case_list.unselect_all.assert_called_once_with()
        open_document.assert_called_once_with(document)

    def test_current_case_document_rows_show_every_relative_path(self) -> None:
        documents = (
            CurrentCaseDocument(
                kind="reply",
                title="Suggested Reply Arguments",
                path=Path("/case/A/suggested_reply_arguments.md"),
                relative_path=Path("A/suggested_reply_arguments.md"),
            ),
            CurrentCaseDocument(
                kind="reply",
                title="Suggested Reply Arguments",
                path=Path("/case/B/suggested_reply_arguments.md"),
                relative_path=Path("B/suggested_reply_arguments.md"),
            ),
        )

        class DummyWindow:
            def __init__(self) -> None:
                self._current_case_document_list = Gtk.ListBox()
                self._current_case_documents: tuple[CurrentCaseDocument, ...] = ()

            _build_current_case_document_row = (
                OpenLawLensWindow._build_current_case_document_row
            )

        window = DummyWindow()
        with patch(
            "open_law_lens.app.find_current_case_documents",
            return_value=documents,
        ):
            OpenLawLensWindow._sync_current_case_document_rows(  # type: ignore[arg-type]
                window,
                "B123456_Test",
                Path("/case"),
            )

        first = window._current_case_document_list.get_first_child()
        self.assertIsNotNone(first)
        assert first is not None
        second = first.get_next_sibling()
        self.assertIsNotNone(second)
        assert second is not None
        self.assertEqual(
            getattr(first, "_open_law_lens_current_case_document").relative_path,
            Path("A/suggested_reply_arguments.md"),
        )
        self.assertEqual(
            getattr(second, "_open_law_lens_current_case_document").relative_path,
            Path("B/suggested_reply_arguments.md"),
        )
        self.assertTrue(window._current_case_document_list.get_visible())

    def test_reader_highlight_button_builder_is_removed(self) -> None:
        self.assertFalse(
            hasattr(OpenLawLensWindow, "_build_reader_highlight_button")
        )

    def test_reader_clipboard_button_uses_bundled_icon(self) -> None:
        icon_ref = resources.files("open_law_lens").joinpath(
            "icons",
            "hicolor",
            "scalable",
            "actions",
            "clipboard-symbolic.svg",
        )

        self.assertEqual(READER_CLIPBOARD_ICON, "clipboard-symbolic")
        self.assertTrue(icon_ref.is_file())

    def test_reader_highlight_button_excludes_saved_agent_answers(self) -> None:
        button = MagicMock()

        class DummyWindow:
            _reader_position_key = ("agent_answer", "answer")
            _reader_highlight_button = button
            _reader_text = "Saved answer text"

            _reader_highlight_key = OpenLawLensWindow._reader_highlight_key

            def _reader_selection_bounds(self) -> tuple[int, int, str]:
                raise AssertionError("Agent answers must not inspect highlight selection")

        OpenLawLensWindow._update_reader_highlight_button(DummyWindow())  # type: ignore[arg-type]

        button.set_sensitive.assert_called_once_with(False)
        button.set_tooltip_text.assert_called_once_with("Highlight selected text")

    def test_reader_highlight_button_offers_remove_for_selection_inside_highlight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.set_reader_highlights(
                "case",
                "42",
                [ReaderHighlight(0, 10, "Alpha beta")],
            )
            button = MagicMock()

            class DummyWindow:
                _reader_position_key = ("case", "42")
                _reader_highlight_button = button
                _reader_text = "Alpha beta gamma"
                client = SimpleNamespace(cache=cache)
                _reader_highlight_key = OpenLawLensWindow._reader_highlight_key

                def _reader_selection_bounds(self) -> tuple[int, int, str]:
                    return 2, 7, "pha b"

            OpenLawLensWindow._update_reader_highlight_button(  # type: ignore[arg-type]
                DummyWindow()
            )

            button.set_sensitive.assert_called_once_with(True)
            button.set_tooltip_text.assert_called_once_with("Remove highlight")

    def test_reader_highlight_action_adds_applies_and_removes_highlight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))

            class DummyWindow:
                _reader_position_key = ("case", "42")
                _reader_text = "Alpha beta gamma."
                _reader_saved_highlight_tag = object()
                client = SimpleNamespace(cache=cache)

                _reader_highlight_key = OpenLawLensWindow._reader_highlight_key
                _reader_selection_bounds = OpenLawLensWindow._reader_selection_bounds
                _apply_saved_reader_highlights = (
                    OpenLawLensWindow._apply_saved_reader_highlights
                )

                def __init__(self) -> None:
                    self.reader_buffer = Gtk.TextBuffer()
                    self.reader_buffer.set_text(self._reader_text)
                    self._reader_saved_highlight_tag = self.reader_buffer.create_tag(
                        "saved-highlight-test"
                    )
                    self.status = ""

                def _set_status(self, text: str) -> None:
                    self.status = text

            window = DummyWindow()
            window.reader_buffer.select_range(
                window.reader_buffer.get_iter_at_offset(0),
                window.reader_buffer.get_iter_at_offset(5),
            )

            OpenLawLensWindow._on_toggle_reader_highlight_clicked(  # type: ignore[arg-type]
                window,
                MagicMock(),
            )

            self.assertEqual(
                cache.reader_highlights("case", "42"),
                [ReaderHighlight(0, 5, "Alpha", "", " beta gamma.")],
            )
            self.assertIn(
                window._reader_saved_highlight_tag,
                window.reader_buffer.get_iter_at_offset(2).get_tags(),
            )
            self.assertEqual(window.status, "Highlighted selected text.")

            window.reader_buffer.select_range(
                window.reader_buffer.get_iter_at_offset(1),
                window.reader_buffer.get_iter_at_offset(4),
            )
            OpenLawLensWindow._on_toggle_reader_highlight_clicked(  # type: ignore[arg-type]
                window,
                MagicMock(),
            )

            self.assertEqual(cache.reader_highlights("case", "42"), [])
            self.assertNotIn(
                window._reader_saved_highlight_tag,
                window.reader_buffer.get_iter_at_offset(2).get_tags(),
            )
            self.assertEqual(window.status, "Removed highlight.")

    def test_capture_reader_position_saves_top_visible_text_offset(self) -> None:
        class DummyCache:
            def __init__(self) -> None:
                self.saved: tuple[str, str, int] | None = None

            def set_reader_position(self, item_type: str, authority_id: str, offset: int) -> None:
                self.saved = (item_type, authority_id, offset)

        class DummyIter:
            def get_offset(self) -> int:
                return 321

        class DummyView:
            def get_visible_rect(self) -> SimpleNamespace:
                return SimpleNamespace(x=0, y=480)

            def get_iter_at_position(self, x: int, y: int) -> tuple[bool, DummyIter, int]:
                self.coords = (x, y)
                return False, DummyIter(), 0

        cache = DummyCache()
        window = SimpleNamespace(
            _reader_position_key=("case", "42"),
            _reader_text="Long opinion text",
            reader_view=DummyView(),
            client=SimpleNamespace(cache=cache),
        )

        OpenLawLensWindow._capture_current_reader_position(window)  # type: ignore[arg-type]

        self.assertEqual(cache.saved, ("case", "42", 321))

    def test_restore_reader_position_clamps_offset_and_scrolls_to_top(self) -> None:
        class DummyBuffer:
            def get_char_count(self) -> int:
                return 100

            def get_iter_at_offset(self, offset: int) -> int:
                return offset

        class DummyView:
            def __init__(self) -> None:
                self.scrolls: list[tuple[object, ...]] = []

            def scroll_to_iter(self, *args: object) -> None:
                self.scrolls.append(args)

        window = SimpleNamespace(
            _case_load_generation=7,
            _reader_position_key=("case", "42"),
            _pending_quote_target=None,
            _reader_text="x" * 100,
            reader_buffer=DummyBuffer(),
            reader_view=DummyView(),
        )

        result = OpenLawLensWindow._restore_reader_position(  # type: ignore[arg-type]
            window,
            ("case", "42"),
            7,
            250,
        )

        self.assertFalse(result)
        self.assertEqual(window.reader_view.scrolls, [(100, 0.0, True, 0.0, 0.0)])

    def test_restore_reader_position_does_not_override_pending_quote(self) -> None:
        window = SimpleNamespace(
            _case_load_generation=7,
            _reader_position_key=("case", "42"),
            _pending_quote_target=object(),
            _reader_text="opinion text",
        )

        result = OpenLawLensWindow._restore_reader_position(  # type: ignore[arg-type]
            window,
            ("case", "42"),
            7,
            20,
        )

        self.assertFalse(result)

    def test_schedule_reader_position_restore_queues_saved_offset(self) -> None:
        restore = object()
        window = SimpleNamespace(
            _reader_position_key=("rule", "CRC:8.11"),
            _pending_quote_target=None,
            _case_load_generation=4,
            _restore_reader_position=restore,
            client=SimpleNamespace(
                cache=SimpleNamespace(
                    reader_position=lambda item_type, authority_id: (
                        77 if (item_type, authority_id) == ("rule", "CRC:8.11") else None
                    )
                )
            ),
        )

        with patch("open_law_lens.app.GLib.idle_add") as idle_add:
            OpenLawLensWindow._schedule_reader_position_restore(  # type: ignore[arg-type]
                window
            )

        idle_add.assert_called_once_with(restore, ("rule", "CRC:8.11"), 4, 77)

    def test_agent_modes_remove_quote_marks_and_case_mode_links_resolved_quote(self) -> None:
        class DummyTagTable:
            def lookup(self, _name: str) -> None:
                return None

            def remove(self, _tag: object) -> None:
                pass

        class DummyBuffer:
            def __init__(self) -> None:
                self.text = ""
                self.tags: list[tuple[object, int, int]] = []
                self.created_props: list[dict[str, object]] = []
                self.table = DummyTagTable()

            def get_tag_table(self) -> DummyTagTable:
                return self.table

            def set_text(self, text: str) -> None:
                self.text = text

            def create_tag(self, _name: object, **_props: object) -> object:
                self.created_props.append(_props)
                return object()

            def get_iter_at_offset(self, offset: int) -> int:
                return offset

            def apply_tag(self, tag: object, start: int, end: int) -> None:
                self.tags.append((tag, start, end))

        class DummyWindow:
            def __init__(self) -> None:
                self._agent_answer_buffer = DummyBuffer()
                self._agent_link_tags: list[object] = []
                self._agent_link_lookup: dict[object, QuoteTarget] = {}
                self._agent_citation_link_lookup: dict[object, object] = {}
                self._agent_statute_link_lookup = {}
                self._agent_rule_link_lookup = {}
                self._agent_search_action_link_lookup = {}
                self._external_url_links = lambda text: []
                self._agent_external_url_link_lookup: dict[object, object] = {}
                self._agent_search_link_lookup: dict[object, object] = {}
                self._agent_search_next_link_tags: set[object] = set()
                self._agent_search_highlight_tags: list[object] = []
                self._agent_mode = "case"
                self._case_agent_text_sources = [
                    CaseTextSource(
                        "42",
                        "10",
                        "Example",
                        "1 Cal.App.5th 2",
                        "/tmp/source",
                        "The court found active risk today.",
                    )
                ]

            def _render_markdown_text(
                self,
                text: str,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_markdown_text(  # type: ignore[arg-type]
                    self,
                    text,
                )

            def _render_inline_markdown(
                self,
                text: str,
                base_offset: int,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_inline_markdown(  # type: ignore[arg-type]
                    self,
                    text,
                    base_offset,
                )

            def _map_offset(self, offset: int, offset_map: list[int]) -> int:
                return OpenLawLensWindow._map_offset(  # type: ignore[arg-type]
                    self,
                    offset,
                    offset_map,
                )

            def _apply_agent_markdown_spans(self, *_args: object) -> None:
                pass

            def _apply_agent_prior_brief_title_links(self, *_args: object) -> None:
                pass

            def _apply_agent_citation_italics(self, *_args: object) -> None:
                pass

            def _apply_agent_citation_links(self, *_args: object) -> None:
                pass

            def _apply_agent_statute_links(self, *_args: object) -> None:
                pass

            def _apply_agent_rule_links(self, *_args: object) -> None:
                pass

            def _resolve_agent_quote_color(self) -> object:
                return object()

            def _apply_agent_external_url_links(self, *_args: object) -> None:
                pass

        window = DummyWindow()
        answer = 'The court found “active risk today.” It rejected “unmatched phrase here.”'

        OpenLawLensWindow._render_agent_answer(window, answer)  # type: ignore[arg-type]

        self.assertEqual(
            window._agent_answer_buffer.text,
            "The court found active risk today. It rejected unmatched phrase here.",
        )
        self.assertEqual(len(window._agent_link_lookup), 1)
        self.assertEqual(len(window._agent_answer_buffer.tags), 1)
        _tag, start, end = window._agent_answer_buffer.tags[0]
        self.assertEqual(
            window._agent_answer_buffer.text[start:end],
            "active risk today.",
        )
        self.assertEqual(window._agent_answer_buffer.created_props[0]["weight"], Pango.Weight.BOLD)

        for mode in (AGENT_MODE_GENERAL, AGENT_MODE_CASE, AGENT_MODE_BRIEF):
            with self.subTest(mode=mode):
                window = DummyWindow()
                window._agent_mode = mode
                window._case_agent_text_sources = []

                OpenLawLensWindow._render_agent_answer(  # type: ignore[arg-type]
                    window,
                    'The opinion requires “active risk today.”',
                )

                self.assertEqual(
                    window._agent_answer_buffer.text,
                    "The opinion requires active risk today.",
                )

        brief_id = "a" * 64
        window = DummyWindow()
        window._agent_mode = AGENT_MODE_BRIEF
        window._case_agent_text_sources = [
            CaseTextSource(
                "",
                "",
                "E085825_AOB_KN",
                "2025-06-07",
                "/tmp/brief.odt",
                (
                    "The preference is not merely duplicative of the preference arising "
                    "under section 361.3."
                ),
                authority_type="prior_brief",
                prior_brief_id=brief_id,
            )
        ]
        answer = (
            f"[E085825_AOB_KN](open-law-lens://prior-brief/{brief_id}) says it is "
            "“**not merely duplicative of the preference arising under section 361.3**.”"
        )

        OpenLawLensWindow._render_agent_answer(window, answer)  # type: ignore[arg-type]

        self.assertEqual(
            window._agent_answer_buffer.text,
            (
                "E085825_AOB_KN says it is not merely duplicative of the preference "
                "arising under section 361.3."
            ),
        )
        self.assertEqual(len(window._agent_link_lookup), 1)
        target = next(iter(window._agent_link_lookup.values()))
        self.assertEqual(target.prior_brief_id, brief_id)
        self.assertGreater(target.end_offset, target.offset)
        _tag, start, end = window._agent_answer_buffer.tags[0]
        self.assertEqual(
            window._agent_answer_buffer.text[start:end],
            "not merely duplicative of the preference arising under section 361.3.",
        )

    def test_plain_prior_brief_title_is_automatically_linked(self) -> None:
        class DummyBuffer:
            def __init__(self) -> None:
                self.tags: list[tuple[object, int, int]] = []

            def create_tag(self, _name: object, **_props: object) -> object:
                return object()

            def get_iter_at_offset(self, offset: int) -> int:
                return offset

            def apply_tag(self, tag: object, start: int, end: int) -> None:
                self.tags.append((tag, start, end))

        brief_id = "a" * 64
        source = CaseTextSource(
            cluster_id="",
            opinion_id="",
            title="B348009_RB_Breana_R",
            citation="2026-06-08",
            text_path="/tmp/brief.odt",
            text="Brief text",
            authority_type="prior_brief",
            prior_brief_id=brief_id,
        )
        window = SimpleNamespace(
            _case_agent_text_sources=[source],
            _agent_link_tags=[],
            _agent_link_lookup={},
            _resolve_agent_quote_color=lambda: object(),
        )
        buffer = DummyBuffer()

        OpenLawLensWindow._apply_agent_prior_brief_title_links(  # type: ignore[arg-type]
            window,
            buffer,  # type: ignore[arg-type]
            "The latest is B348009_RB_Breana_R.",
        )

        self.assertEqual(len(buffer.tags), 1)
        target = next(iter(window._agent_link_lookup.values()))
        self.assertEqual(target.prior_brief_id, brief_id)

    def test_quote_target_finds_sorted_sidebar_row_by_stable_identity(self) -> None:
        class DummyRow:
            def __init__(self, authority_type: str, authority_id: str) -> None:
                self._open_law_lens_authority_type = authority_type
                self._open_law_lens_authority_id = authority_id

        class DummyList:
            def __init__(self, rows: list[DummyRow]) -> None:
                self.rows = rows

            def get_row_at_index(self, index: int) -> DummyRow | None:
                return self.rows[index] if index < len(self.rows) else None

        expected = DummyRow("case", "cluster-42")
        window = SimpleNamespace(
            case_list=DummyList(
                [
                    DummyRow("statute", "WIC:300"),
                    expected,
                    DummyRow("rule", "CRC:8.11"),
                ]
            )
        )

        row = OpenLawLensWindow._research_cache_authority_row(  # type: ignore[arg-type]
            window,
            "case",
            "cluster-42",
        )

        self.assertIs(row, expected)

    def test_open_quote_target_selects_rule_row_and_defers_highlight(self) -> None:
        class DummyRow:
            _open_law_lens_authority_type = "rule"
            _open_law_lens_authority_id = "CRC:8.11"

        class DummyList:
            def __init__(self) -> None:
                self.row = DummyRow()
                self.selected: object | None = None

            def get_row_at_index(self, index: int) -> DummyRow | None:
                return self.row if index == 0 else None

            def get_selected_row(self) -> object | None:
                return self.selected

            def select_row(self, row: object) -> None:
                self.selected = row

        class DummyWindow:
            def __init__(self) -> None:
                self.case_list = DummyList()
                self._reader_text = ""
                self._pending_quote_target = None
                self._selected_rule = None
                self._selected_statute = None
                self._selected_cluster = None
                self.status = ""

            _quote_target_authority_id = staticmethod(OpenLawLensWindow._quote_target_authority_id)

            def _research_cache_authority_row(
                self,
                authority_type: str,
                authority_id: str,
            ) -> object:
                return OpenLawLensWindow._research_cache_authority_row(  # type: ignore[arg-type]
                    self,
                    authority_type,
                    authority_id,
                )

            def _quote_target_is_selected(self, target: QuoteTarget) -> bool:
                return OpenLawLensWindow._quote_target_is_selected(  # type: ignore[arg-type]
                    self,
                    target,
                )

            def _set_status(self, message: str) -> None:
                self.status = message

        target = QuoteTarget(
            phrase="governs computing time",
            cluster_id="",
            opinion_id="",
            title="Rule 8.11",
            citation="Cal. Rules of Court, rule 8.11",
            text_path="/tmp/rule",
            offset=10,
            end_offset=32,
            authority_type="rule",
            rule_id="CRC:8.11",
        )
        window = DummyWindow()

        OpenLawLensWindow._open_quote_target(window, target)  # type: ignore[arg-type]

        self.assertIs(window._pending_quote_target, target)
        self.assertIs(window.case_list.selected, window.case_list.row)

    def test_socf_quote_opens_matching_reader_and_rejects_changed_case(self) -> None:
        target = QuoteTarget(
            phrase="did not interview", cluster_id="", opinion_id="",
            title="Statement of Case and Facts", citation="Current-case factual context",
            text_path="/case/SOCF.odt", offset=10, end_offset=27,
            authority_type="socf",
        )

        class DummyWindow:
            def __init__(self) -> None:
                self.path = Path("/case/SOCF.odt")
                self._pending_quote_target = None
                self._reader_text = ""
                self.opened = False
                self.status = ""

            def _refresh_current_case_context(self) -> CurrentCaseSocf:
                return CurrentCaseSocf("Case", Path("/case"), self.path)

            def _quote_target_is_selected(self, _target: QuoteTarget) -> bool:
                return False

            def _open_current_case_socf(self) -> None:
                self.opened = True

            def _set_status(self, message: str) -> None:
                self.status = message

        window = DummyWindow()
        OpenLawLensWindow._open_quote_target(window, target)  # type: ignore[arg-type]
        self.assertTrue(window.opened)
        self.assertIs(window._pending_quote_target, target)
        window.path = Path("/other/SOCF.odt")
        window.opened = False
        window._pending_quote_target = None
        OpenLawLensWindow._open_quote_target(window, target)  # type: ignore[arg-type]
        self.assertFalse(window.opened)
        self.assertIsNone(window._pending_quote_target)
        self.assertIn("no longer the current case", window.status)

    def test_link_release_requires_same_target_without_drag(self) -> None:
        class DummyView:
            def __init__(self, dragged: bool) -> None:
                self.dragged = dragged

            def drag_check_threshold(self, *_args: int) -> bool:
                return self.dragged

        target = object()
        press = LinkPressState(target, 10.0, 12.0)

        self.assertTrue(
            OpenLawLensWindow._link_release_is_click(
                DummyView(False),  # type: ignore[arg-type]
                press,
                target,
                1,
                11.0,
                13.0,
            )
        )
        self.assertFalse(
            OpenLawLensWindow._link_release_is_click(
                DummyView(True),  # type: ignore[arg-type]
                press,
                target,
                1,
                30.0,
                40.0,
            )
        )
        self.assertFalse(
            OpenLawLensWindow._link_release_is_click(
                DummyView(False),  # type: ignore[arg-type]
                press,
                object(),
                1,
                11.0,
                13.0,
            )
        )

    def test_agent_link_press_claims_sequence_before_textview(self) -> None:
        states: list[Gtk.EventSequenceState] = []
        target = object()

        class DummyGesture:
            @staticmethod
            def get_current_button() -> int:
                return Gdk.BUTTON_PRIMARY

            @staticmethod
            def set_state(state: Gtk.EventSequenceState) -> None:
                states.append(state)

        window = SimpleNamespace(
            _agent_link_press=None,
            _agent_link_at_coords=lambda _x, _y: target,
        )

        OpenLawLensWindow._on_agent_answer_pressed(  # type: ignore[arg-type]
            window,
            DummyGesture(),  # type: ignore[arg-type]
            1,
            10.0,
            12.0,
        )

        self.assertEqual(states, [Gtk.EventSequenceState.CLAIMED])
        self.assertIsNotNone(window._agent_link_press)
        self.assertIs(window._agent_link_press.target, target)

    def test_agent_link_gesture_runs_in_capture_phase(self) -> None:
        controllers: list[Gtk.EventController] = []

        class DummyView:
            @staticmethod
            def add_controller(controller: Gtk.EventController) -> None:
                controllers.append(controller)

        window = SimpleNamespace(
            _agent_answer_view=DummyView(),
            _agent_motion_controller=object(),
            _agent_click_gesture=None,
            _on_agent_answer_pressed=lambda *_args: None,
            _on_agent_answer_click=lambda *_args: None,
            _clear_agent_link_press=lambda *_args: None,
        )

        OpenLawLensWindow._install_agent_answer_link_controllers(  # type: ignore[arg-type]
            window
        )

        self.assertEqual(len(controllers), 1)
        self.assertIs(controllers[0], window._agent_click_gesture)
        self.assertEqual(
            window._agent_click_gesture.get_propagation_phase(),
            Gtk.PropagationPhase.CAPTURE,
        )

    def test_strip_agent_legal_authority_backticks_preserves_commands(self) -> None:
        text = (
            "See `DKN Holdings LLC v. Faerber (2015) 61 Cal.4th 813`, "
            "`Lucido v. Superior Court (1990) 51 Cal.3d 335`, "
            "`Fam. Code, § 7612`, and `Cal. Rules of Court, rule 8.204`. "
            "Run `uv run open-law-lens extract-case \"61 Cal.4th 813\"` "
            "from `/tmp/workspace`."
        )

        cleaned = strip_agent_legal_authority_backticks(text)

        self.assertIn("DKN Holdings LLC v. Faerber (2015) 61 Cal.4th 813", cleaned)
        self.assertIn("Lucido v. Superior Court (1990) 51 Cal.3d 335", cleaned)
        self.assertIn("Fam. Code, § 7612", cleaned)
        self.assertIn("Cal. Rules of Court, rule 8.204", cleaned)
        self.assertNotIn("`DKN Holdings LLC", cleaned)
        self.assertNotIn("`Lucido", cleaned)
        self.assertNotIn("`Fam. Code", cleaned)
        self.assertNotIn("`Cal. Rules", cleaned)
        self.assertIn('`uv run open-law-lens extract-case "61 Cal.4th 813"`', cleaned)
        self.assertIn("`/tmp/workspace`", cleaned)

    def test_research_cache_case_row_text_uses_slip_placeholder_citation(self) -> None:
        cluster = {
            "case_name_short": "In re L.G.",
            "date_filed": "2026-03-06",
            "docket": {"docket_number": "A173218"},
            "precedential_status": "Published",
        }

        title, citation = OpenLawLensWindow._research_cache_case_row_text(cluster)

        self.assertEqual(title, "In re L.G.")
        self.assertEqual(citation, "(Mar. 6, 2026, A173218) ___ Cal.App.5th ___")

    def test_research_cache_case_row_text_prefers_official_reporter_citation(self) -> None:
        cluster = {
            "case_name_short": "In re L.G.",
            "date_filed": "2026-03-06",
            "docket": {"docket_number": "A173218"},
            "citations": [{"volume": "12", "reporter": "Cal.App.5th", "page": "345"}],
        }

        title, citation = OpenLawLensWindow._research_cache_case_row_text(cluster)

        self.assertEqual(title, "In re L.G.")
        self.assertEqual(citation, "(2026) 12 Cal.App.5th 345")

    def test_research_cache_case_row_text_does_not_make_unpublished_placeholder(self) -> None:
        cluster = {
            "case_name_short": "In re L.G.",
            "date_filed": "2026-03-06",
            "docket": {"docket_number": "A173218"},
            "precedential_status": "Unpublished",
        }

        title, citation = OpenLawLensWindow._research_cache_case_row_text(cluster)

        self.assertEqual(title, "In re L.G.")
        self.assertEqual(citation, "")

    def test_local_search_briefs_never_enters_pi_launch(self) -> None:
        search = MagicMock()
        window = SimpleNamespace(
            _selected_agent_mode=QUERY_MODE_BRIEF_SEARCH,
            agent_question_entry=SimpleNamespace(get_text=lambda: "synthetic exact phrase"),
            _start_brief_phrase_search=search,
            _launch_agent_with_prompt=MagicMock(side_effect=AssertionError("Local search must not launch Pi")),
        )
        # No terminal/client attributes: touching Pi preparation would fail.
        OpenLawLensWindow._on_agent_launch(window, None)
        search.assert_called_once_with("synthetic exact phrase")
        window._launch_agent_with_prompt.assert_not_called()

    def test_case_question_enter_uses_typed_question_not_presets(self) -> None:
        assess = MagicMock()
        window = SimpleNamespace(
            _selected_agent_mode=AGENT_MODE_APPEAL,
            agent_question_entry=SimpleNamespace(
                get_text=lambda: "  Did the court apply the right standard?  "
            ),
            _start_custom_appeal_issue_assessment=assess,
            _start_brief_phrase_search=MagicMock(
                side_effect=AssertionError("Must not search briefs")
            ),
        )
        OpenLawLensWindow._on_agent_launch(window, None)
        assess.assert_called_once_with("Did the court apply the right standard?")

    def test_case_question_enter_requires_a_question(self) -> None:
        status = MagicMock()
        window = SimpleNamespace(
            _selected_agent_mode=AGENT_MODE_APPEAL,
            agent_question_entry=SimpleNamespace(get_text=lambda: "  "),
            _set_status=status,
            _start_custom_appeal_issue_assessment=MagicMock(),
        )
        OpenLawLensWindow._on_agent_launch(window, None)
        status.assert_called_once_with("Enter a legal question to assess.")
        window._start_custom_appeal_issue_assessment.assert_not_called()

    def test_agent_launch_env_configures_project_local_pi(self) -> None:
        class DummyCache:
            root = Path("/tmp/open-law-lens-cache")

        class DummyLibrary:
            path = Path("/tmp/open-law-lens-library/library.sqlite3")

        class DummyClient:
            cache = DummyCache()
            library = DummyLibrary()

        env = build_agent_launch_env(
            DummyClient(),  # type: ignore[arg-type]
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
            "general",
        )

        self.assertEqual(env["OPEN_LAW_LENS_AGENT_PROFILE_KEY"], "law")
        self.assertEqual(env["OPEN_LAW_LENS_CACHE_DIR"], "/tmp/workspace/research-cache")
        self.assertEqual(
            env["PI_CODING_AGENT_SESSION_DIR"],
            "/tmp/workspace/pi-sessions",
        )
        self.assertIn("OPEN_LAW_LENS_PI_BIN", env)
        self.assertIn("OPEN_LAW_LENS_PROJECT_DIR", env)
        self.assertEqual(
            env["OPEN_LAW_LENS_LIBRARY_DB"],
            "/tmp/open-law-lens-library/library.sqlite3",
        )
        self.assertNotIn("OPEN_LAW_LENS_PI_THINKING", env)

    def test_agent_launch_env_closed_mode_uses_same_pi_runtime(self) -> None:
        class DummyCache:
            root = Path("/tmp/open-law-lens-cache")

        class DummyClient:
            cache = DummyCache()
            library = None

        env = build_agent_launch_env(
            DummyClient(),  # type: ignore[arg-type]
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
            "case",
        )

        self.assertEqual(env["OPEN_LAW_LENS_AGENT_PROFILE_KEY"], "research_cache")
        self.assertEqual(env["OPEN_LAW_LENS_AGENT_MODE"], "case")
        self.assertIn("OPEN_LAW_LENS_PI_BIN", env)
        self.assertNotIn("OPEN_LAW_LENS_LIBRARY_DB", env)

    def test_agent_launch_env_includes_explicit_pi_profile(self) -> None:
        class DummyClient:
            library = None

        env = build_agent_launch_env(
            DummyClient(),  # type: ignore[arg-type]
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
            "brief",
            PiAgentProfile(
                provider="fireworks",
                model="accounts/fireworks/routers/glm-fast",
                thinking="low",
            ),
        )

        self.assertEqual(env["OPEN_LAW_LENS_PI_PROVIDER"], "fireworks")
        self.assertEqual(
            env["OPEN_LAW_LENS_PI_MODEL"],
            "accounts/fireworks/routers/glm-fast",
        )
        self.assertEqual(env["OPEN_LAW_LENS_PI_THINKING"], "low")

    def test_agent_launch_env_includes_subsequent_treatment_profile(self) -> None:
        class DummyClient:
            library = None

        env = build_agent_launch_env(
            DummyClient(),  # type: ignore[arg-type]
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
            AGENT_MODE_GENERAL,
            PiAgentProfile(
                provider="google",
                model="gemini-3.6-flash",
                thinking="high",
            ),
            profile_key=AGENT_PROFILE_SUBSEQUENT_TREATMENT,
        )

        self.assertEqual(env["OPEN_LAW_LENS_AGENT_PROFILE_KEY"], "subsequent_treatment")
        self.assertEqual(env["OPEN_LAW_LENS_AGENT_MODE"], "general")
        self.assertEqual(env["OPEN_LAW_LENS_PI_PROVIDER"], "google")
        self.assertEqual(env["OPEN_LAW_LENS_PI_MODEL"], "gemini-3.6-flash")
        self.assertEqual(env["OPEN_LAW_LENS_PI_THINKING"], "high")

    def test_case_agent_request_ignores_retired_prompt_and_adds_context(self) -> None:
        class DummyWindow:
            pass

        authority_export = SimpleNamespace(
            manifest_path=Path("/tmp/workspace/selected_authorities/manifest.json"),
            case_dir=Path("/tmp/workspace/selected_authorities"),
            case_count=2,
            authority_count=2,
        )
        fact_export = FactPatternExport(
            source_path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
            source_copy_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM.odt"),
            text_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM_extracted.txt"),
            text="Current-case facts. (CT 12.)",
        )

        with patch(
            "open_law_lens.app.load_config",
            return_value=AppConfig(retired_prompt_settings={"case_agent_prompt_template": "Custom cache prompt: {question}"}),
        ):
            prompt = OpenLawLensWindow._compose_case_agent_prompt(  # type: ignore[arg-type]
                DummyWindow(),
                "Which case is most analogous?",
                authority_export,
                fact_export,
                True,
            )

        self.assertIn("Question:\nWhich case is most analogous?", prompt)
        self.assertNotIn("Custom cache prompt", prompt)
        self.assertIn("Selected; available.", prompt)
        self.assertIn(str(fact_export.text_path), prompt)
        self.assertIn(str(fact_export.source_copy_path), prompt)
        self.assertNotIn("do not cite local paths", prompt)

    def test_general_agent_prompt_adds_socf_only_when_selected(self) -> None:
        class DummyWindow:
            pass

        fact_export = FactPatternExport(
            source_path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
            source_copy_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM.odt"),
            text_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM_extracted.txt"),
            text="Current-case facts. (CT 12.)",
        )
        with patch(
            "open_law_lens.app.load_config",
            return_value=AppConfig(retired_prompt_settings={"general_agent_prompt_template": "Custom law prompt: {question}"}),
        ):
            without_context = OpenLawLensWindow._compose_general_agent_prompt(  # type: ignore[arg-type]
                DummyWindow(),
                "What law applies?",
            )
            with_context = OpenLawLensWindow._compose_general_agent_prompt(  # type: ignore[arg-type]
                DummyWindow(),
                "What law applies?",
                fact_export,
                True,
            )

        self.assertIn("Question:\nWhat law applies?", without_context)
        self.assertIn("Not selected.", without_context)
        self.assertNotIn("Custom law prompt", without_context + with_context)
        self.assertIn(str(fact_export.text_path), with_context)
        self.assertIn("Selected; available.", with_context)

    def test_case_agent_prompt_marks_socf_as_not_selected(self) -> None:
        class DummyWindow:
            pass

        authority_export = SimpleNamespace(
            manifest_path=Path("/tmp/manifest.json"),
            case_dir=Path("/tmp/selected_authorities"),
            case_count=1,
            authority_count=1,
        )
        with patch("open_law_lens.app.load_config", return_value=AppConfig()):
            prompt = OpenLawLensWindow._compose_case_agent_prompt(  # type: ignore[arg-type]
                DummyWindow(),
                "What do the authorities establish?",
                authority_export,
            )

        self.assertIn("Current-case factual context for this run:\nNot selected", prompt)
        self.assertNotIn("Extracted fact-pattern text", prompt)

    def test_general_agent_worker_exports_checked_socf(self) -> None:
        fact_export = FactPatternExport(
            source_path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
            source_copy_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM.odt"),
            text_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM_extracted.txt"),
            text="Current-case facts.",
        )
        resolved = CurrentCaseSocf(
            case_name="B123456_Test",
            case_dir=Path("/case"),
            path=fact_export.source_path,
        )

        class DummyWindow:
            def _create_agent_workspace(self) -> Path:
                return Path("/tmp/workspace")

            def _compose_general_agent_prompt(self, *args: object) -> str:
                self.compose_args = args
                return "prompt"

            def _write_prompt_file(self, _prompt: str) -> Path:
                return Path("/tmp/prompt.txt")

            def _finish_general_agent_prepare(self, *args: object) -> bool:
                return False

            def _set_status(self, status: str) -> None:
                self.status = status

        window = DummyWindow()
        with (
            patch("open_law_lens.app.export_fact_pattern", return_value=fact_export) as export,
            patch("open_law_lens.app.GLib.idle_add") as idle_add,
        ):
            window._agent_prepare_idle = ui.GLib.idle_add
            OpenLawLensWindow._prepare_general_agent_worker(  # type: ignore[arg-type]
                window,
                "What law applies?",
                resolved,
                True,
                "",
            )

        export.assert_called_once_with(
            fact_export.source_path,
            Path("/tmp/workspace/current_case_fact_pattern"),
        )
        self.assertEqual(window.compose_args[1], fact_export)
        self.assertTrue(window.compose_args[2])
        idle_add.assert_called_once_with(
            window._finish_general_agent_prepare,
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
            True,
            "",
        )

    def test_current_case_socf_load_ignores_stale_results(self) -> None:
        resolved = CurrentCaseSocf(
            case_name="B123456_Test",
            case_dir=Path("/case"),
            path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
        )

        class DummyWindow:
            _case_load_generation = 3

            def __init__(self) -> None:
                self.texts: list[str] = []
                self.style_spans: list[list[DisplayStyleSpan]] = []
                self.outlines: list[tuple[str, FactPatternDocument]] = []
                self.statuses: list[str] = []

            def _set_reader_text(
                self,
                text: str,
                *,
                style_spans: list[DisplayStyleSpan],
            ) -> None:
                self.texts.append(text)
                self.style_spans.append(style_spans)

            def _show_current_case_outline(
                self,
                case_name: str,
                document: FactPatternDocument,
            ) -> None:
                self.outlines.append((case_name, document))

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        window = DummyWindow()
        old_document = FactPatternDocument(text="Old text")
        current_document = FactPatternDocument(text="Current text")
        stale = OpenLawLensWindow._finish_current_case_socf_load(  # type: ignore[arg-type]
            window,
            resolved,
            old_document,
            2,
        )
        current = OpenLawLensWindow._finish_current_case_socf_load(  # type: ignore[arg-type]
            window,
            resolved,
            current_document,
            3,
        )

        self.assertFalse(stale)
        self.assertFalse(current)
        self.assertEqual(window.texts, ["Current text"])
        self.assertEqual(window.style_spans, [[]])
        self.assertEqual(
            window.outlines,
            [("B123456_Test", current_document)],
        )
        self.assertEqual(window.statuses, ["Loaded the current-case SOCF for B123456_Test."])

    def test_current_case_markdown_load_ignores_stale_results(self) -> None:
        document = CurrentCaseDocument(
            kind="reply",
            title="Suggested Reply Arguments",
            path=Path("/case/ReplyPrep/suggested_reply_arguments.md"),
            relative_path=Path("ReplyPrep/suggested_reply_arguments.md"),
        )

        class DummyWindow:
            _case_load_generation = 3

            def __init__(self) -> None:
                self.texts: list[str] = []
                self.markdown_flags: list[bool] = []
                self.statuses: list[str] = []

            def _set_reader_text(
                self,
                text: str,
                *,
                apply_markdown: bool = False,
            ) -> None:
                self.texts.append(text)
                self.markdown_flags.append(apply_markdown)

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        window = DummyWindow()
        stale = OpenLawLensWindow._finish_current_case_document_load(  # type: ignore[arg-type]
            window,
            document,
            "# Old report",
            2,
        )
        current = OpenLawLensWindow._finish_current_case_document_load(  # type: ignore[arg-type]
            window,
            document,
            "# Current report",
            3,
        )

        self.assertFalse(stale)
        self.assertFalse(current)
        self.assertEqual(window.texts, ["# Current report"])
        self.assertEqual(window.markdown_flags, [True])
        self.assertEqual(window.statuses, ["Loaded Suggested Reply Arguments."])

    def test_current_case_document_normalization_keeps_heading_offsets_aligned(self) -> None:
        text = 'The court said "\'disappears\'" on appeal.\n\nDiscussion'
        start = text.index("Discussion")
        document = FactPatternDocument(
            text=text,
            headings=(
                FactPatternHeading(2, "Discussion", start, len(text)),
            ),
        )

        normalized = _normalize_current_case_document(document)

        self.assertLess(len(normalized.text), len(text))
        self.assertEqual(len(normalized.headings), 1)
        heading = normalized.headings[0]
        self.assertEqual(
            normalized.text[heading.start_offset:heading.end_offset],
            "Discussion",
        )

    def test_current_case_style_spans_bold_headings_and_subheadings(self) -> None:
        document = FactPatternDocument(
            text="Overview\n\nHistory\n\nDetails",
            headings=(
                FactPatternHeading(1, "Overview", 0, 8),
                FactPatternHeading(2, "History", 10, 17),
                FactPatternHeading(3, "Details", 19, 26),
            ),
        )

        spans = _current_case_style_spans(document)

        self.assertEqual(
            [(span.kind, span.start_offset, span.end_offset) for span in spans],
            [
                ("heading", 0, 8),
                ("brief-subheading", 10, 17),
                ("brief-subheading", 19, 26),
            ],
        )

    def test_current_case_outline_row_schedules_heading_navigation(self) -> None:
        document = FactPatternDocument(
            text="Overview\n\nHistory",
            headings=(
                FactPatternHeading(1, "Overview", 0, 8),
                FactPatternHeading(2, "History", 10, 17),
            ),
        )
        row = SimpleNamespace(
            _open_law_lens_current_case_heading_index=1,
        )
        window = SimpleNamespace(
            _current_case_outline_document=document,
            _current_case_outline_case_name="B123456_Test",
            _current_case_outline_navigation_generation=4,
            _reader_position_key=("socf", "B123456_Test"),
            _case_load_generation=7,
            _scroll_current_case_heading_after_layout=MagicMock(),
        )

        with patch("open_law_lens.app.GLib.idle_add") as idle_add:
            OpenLawLensWindow._on_current_case_outline_row_activated(  # type: ignore[arg-type]
                window,
                MagicMock(),
                row,
            )

        self.assertEqual(window._current_case_outline_navigation_generation, 5)
        idle_add.assert_called_once_with(
            window._scroll_current_case_heading_after_layout,
            7,
            "B123456_Test",
            10,
            5,
            0,
        )

    def test_current_case_outline_populates_hierarchy_and_hides_when_empty(self) -> None:
        class FakeLabel:
            def __init__(self, *, label: str, xalign: int) -> None:
                self.text = label
                self.xalign = xalign
                self.classes: list[str] = []
                self.margin_start = -1
                self.tooltip = ""

            def add_css_class(self, name: str) -> None:
                self.classes.append(name)

            def set_ellipsize(self, _mode: object) -> None:
                pass

            def set_single_line_mode(self, _enabled: bool) -> None:
                pass

            def set_tooltip_text(self, text: str) -> None:
                self.tooltip = text

            def set_margin_start(self, margin: int) -> None:
                self.margin_start = margin

        class FakeRow:
            def __init__(self) -> None:
                self.child: FakeLabel | None = None

            def set_selectable(self, _selectable: bool) -> None:
                pass

            def set_activatable(self, _activatable: bool) -> None:
                pass

            def set_child(self, child: FakeLabel) -> None:
                self.child = child

        class FakeList:
            def __init__(self) -> None:
                self.rows: list[FakeRow] = [FakeRow()]

            def get_first_child(self) -> FakeRow | None:
                return self.rows[0] if self.rows else None

            def remove(self, row: FakeRow) -> None:
                self.rows.remove(row)

            def append(self, row: FakeRow) -> None:
                self.rows.append(row)

        class Window:
            def __init__(self) -> None:
                self._current_case_outline_navigation_generation = 0
                self._current_case_outline_document = None
                self._current_case_outline_case_name = ""
                self._current_case_outline_list = FakeList()
                self._current_case_outline_label = MagicMock()
                self._current_case_outline_toggle = MagicMock()
                self._current_case_outline_box = MagicMock()

            def _remove_current_case_outline_rows(self) -> None:
                OpenLawLensWindow._remove_current_case_outline_rows(  # type: ignore[arg-type]
                    self
                )

        document = FactPatternDocument(
            text="Overview\n\nDetails",
            headings=(
                FactPatternHeading(1, "Overview", 0, 8),
                FactPatternHeading(3, "Details", 10, 17),
            ),
        )
        window = Window()

        with (
            patch("open_law_lens.app.Gtk.ListBoxRow", FakeRow),
            patch("open_law_lens.app.Gtk.Label", FakeLabel),
        ):
            OpenLawLensWindow._show_current_case_outline(  # type: ignore[arg-type]
                window,
                "B123456_Test",
                document,
            )

        labels = [row.child for row in window._current_case_outline_list.rows]
        self.assertEqual([label.text for label in labels if label], ["Overview", "Details"])
        self.assertEqual([label.margin_start for label in labels if label], [0, 28])
        self.assertIn("current-case-outline-level-one", labels[0].classes)
        window._current_case_outline_label.set_text.assert_called_once_with(
            "Outline (2)"
        )
        window._current_case_outline_box.set_visible.assert_called_once_with(True)
        window._current_case_outline_toggle.set_active.assert_called_once_with(True)

        window._current_case_outline_box.reset_mock()
        OpenLawLensWindow._show_current_case_outline(  # type: ignore[arg-type]
            window,
            "B123456_Test",
            FactPatternDocument(text="No headings"),
        )

        self.assertEqual(window._current_case_outline_list.rows, [])
        window._current_case_outline_box.set_visible.assert_called_once_with(False)

    def test_current_case_outline_navigation_retries_until_heading_is_visible(self) -> None:
        document = FactPatternDocument(
            text=("x" * 100) + "History",
            headings=(
                FactPatternHeading(2, "History", 100, 107),
            ),
        )

        class View:
            def __init__(self) -> None:
                self.visible_y = 0
                self.scrolls: list[int] = []

            def get_iter_location(self, iter_: int) -> object:
                return SimpleNamespace(y=iter_, height=1)

            def get_visible_rect(self) -> object:
                return SimpleNamespace(y=self.visible_y, height=20)

            def scroll_to_iter(self, iter_: int, *_args: object) -> None:
                self.scrolls.append(iter_)
                self.visible_y = iter_ - 2

        class Window:
            _case_load_generation = 7
            _current_case_outline_navigation_generation = 5
            _current_case_outline_case_name = "B123456_Test"
            _reader_position_key = ("socf", "B123456_Test")
            _current_case_outline_document = document

            def __init__(self) -> None:
                self.reader_buffer = SimpleNamespace(
                    get_iter_at_offset=lambda offset: offset,
                )
                self.reader_view = View()

            def _scroll_current_case_heading_after_layout(
                self,
                *args: object,
            ) -> bool:
                return OpenLawLensWindow._scroll_current_case_heading_after_layout(
                    self,  # type: ignore[arg-type]
                    *args,
                )

        window = Window()
        queued: list[tuple[object, tuple[object, ...]]] = []

        with patch(
            "open_law_lens.app.GLib.timeout_add",
            side_effect=lambda _delay, callback, *args: queued.append(
                (callback, args)
            ),
        ):
            result = window._scroll_current_case_heading_after_layout(
                7,
                "B123456_Test",
                100,
                5,
                0,
            )
            callback, args = queued.pop(0)
            callback(*args)  # type: ignore[operator]

        self.assertFalse(result)
        self.assertEqual(window.reader_view.scrolls, [100])
        self.assertEqual(queued, [])

    def test_stale_current_case_outline_navigation_does_not_scroll(self) -> None:
        document = FactPatternDocument(
            text="Overview",
            headings=(FactPatternHeading(1, "Overview", 0, 8),),
        )
        view = MagicMock()
        window = SimpleNamespace(
            _case_load_generation=8,
            _current_case_outline_navigation_generation=5,
            _current_case_outline_case_name="B123456_Test",
            _reader_position_key=("socf", "B123456_Test"),
            _current_case_outline_document=document,
            reader_buffer=MagicMock(),
            reader_view=view,
        )

        result = OpenLawLensWindow._scroll_current_case_heading_after_layout(  # type: ignore[arg-type]
            window,
            7,
            "B123456_Test",
            0,
            5,
            0,
        )

        self.assertFalse(result)
        view.scroll_to_iter.assert_not_called()

    def test_case_agent_prompt_reports_missing_current_case_context(self) -> None:
        class DummyWindow:
            pass

        authority_export = SimpleNamespace(
            manifest_path=Path("/tmp/manifest.json"),
            case_dir=Path("/tmp/selected_authorities"),
            case_count=1,
            authority_count=1,
        )

        with patch("open_law_lens.app.load_config", return_value=AppConfig()):
            prompt = OpenLawLensWindow._compose_case_agent_prompt(  # type: ignore[arg-type]
                DummyWindow(),
                "Compare the cases.",
                authority_export,
                None,
                True,
                "SOCF ODT not found",
            )

        self.assertIn("Selected; unavailable: SOCF ODT not found", prompt)
        self.assertNotIn("Do not guess about the current case", prompt)

    def test_case_agent_finish_uses_context_aware_status(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._case_agent_text_sources: list[object] = []
                self._agent_mode = "general"
                self.launches: list[dict[str, object]] = []

            def _launch_agent_with_prompt(
                self,
                prompt_path: Path,
                workspace: Path,
                mode: str,
                success_status: str = "",
            ) -> None:
                self.launches.append(
                    {
                        "prompt_path": prompt_path,
                        "workspace": workspace,
                        "mode": mode,
                        "success_status": success_status,
                    }
                )

        window = DummyWindow()
        with patch("open_law_lens.app.load_config", return_value=AppConfig()):
            result = OpenLawLensWindow._finish_case_agent_prepare(  # type: ignore[arg-type]
                window,
                Path("/tmp/prompt.txt"),
                Path("/tmp/workspace"),
                [],
                False,
                "Current case file not found",
            )

        self.assertFalse(result)
        self.assertEqual(window._agent_mode, "case")
        self.assertEqual(
            window.launches[0]["success_status"],
            "Started Cache Agent without selected current-case SOCF; see the session for details.",
        )

    def test_case_agent_worker_exports_current_case_socf(self) -> None:
        fact_export = FactPatternExport(
            source_path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
            source_copy_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM.odt"),
            text_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM_extracted.txt"),
            text="Current-case facts.",
        )
        authority_export = SimpleNamespace(
            authority_count=1,
            case_count=1,
            text_sources=["source"],
        )

        class DummyWindow:
            def __init__(self) -> None:
                self.client = object()
                self.compose_args: tuple[object, ...] = ()

            def _create_agent_workspace(self) -> Path:
                return Path("/tmp/workspace")

            def _compose_case_agent_prompt(self, *args: object) -> str:
                self.compose_args = args
                return "prompt"

            def _write_prompt_file(self, prompt: str) -> Path:
                self.assert_prompt = prompt
                return Path("/tmp/prompt.txt")

            def _finish_case_agent_prepare(self, *args: object) -> bool:
                return False

            def _set_status(self, status: str) -> None:
                self.status = status

        window = DummyWindow()
        with (
            patch(
                "open_law_lens.app.export_selected_authorities",
                return_value=authority_export,
            ),
            patch(
                "open_law_lens.app.export_fact_pattern",
                return_value=fact_export,
            ) as export_current_case,
            patch("open_law_lens.app.GLib.idle_add") as idle_add,
        ):
            window._agent_prepare_idle = idle_add
            OpenLawLensWindow._prepare_case_agent_worker(  # type: ignore[arg-type]
                window,
                "Compare the cases.",
                [{}],
                [],
                [],
                [],
                CurrentCaseSocf(
                    case_name="B123456_Test",
                    case_dir=Path("/case"),
                    path=fact_export.source_path,
                ),
                True,
            )

        export_current_case.assert_called_once_with(
            fact_export.source_path,
            Path("/tmp/workspace/current_case_fact_pattern"),
        )
        self.assertEqual(window.compose_args[2], fact_export)
        self.assertTrue(window.compose_args[3])
        self.assertEqual(window.compose_args[4], "")
        idle_add.assert_called_once()
        args = idle_add.call_args.args
        self.assertEqual(args[:3], (
            window._finish_case_agent_prepare,
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
        ))
        self.assertEqual(args[3][0], "source")
        self.assertEqual(args[3][1].authority_type, "socf")
        self.assertEqual(args[3][1].text_path, str(fact_export.source_path))
        self.assertEqual(args[4:], (True, ""))

    def test_case_agent_worker_does_not_export_unchecked_socf(self) -> None:
        authority_export = SimpleNamespace(
            authority_count=1,
            case_count=1,
            text_sources=["source"],
        )

        class DummyWindow:
            client = object()

            def _create_agent_workspace(self) -> Path:
                return Path("/tmp/workspace")

            def _compose_case_agent_prompt(self, *args: object) -> str:
                self.compose_args = args
                return "prompt"

            def _write_prompt_file(self, _prompt: str) -> Path:
                return Path("/tmp/prompt.txt")

            def _finish_case_agent_prepare(self, *args: object) -> bool:
                return False

            def _set_status(self, status: str) -> None:
                self.status = status

        window = DummyWindow()
        with (
            patch(
                "open_law_lens.app.export_selected_authorities",
                return_value=authority_export,
            ),
            patch("open_law_lens.app.export_fact_pattern") as export_current_case,
            patch("open_law_lens.app.GLib.idle_add") as idle_add,
        ):
            window._agent_prepare_idle = idle_add
            OpenLawLensWindow._prepare_case_agent_worker(  # type: ignore[arg-type]
                window,
                "Explain the authorities.",
                [{}],
                [],
                [],
                [],
                CurrentCaseSocf(
                    case_name="B123456_Test",
                    case_dir=Path("/case"),
                    path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
                ),
                False,
            )

        export_current_case.assert_not_called()
        self.assertIsNone(window.compose_args[2])
        self.assertFalse(window.compose_args[3])
        idle_add.assert_called_once_with(
            window._finish_case_agent_prepare,
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
            ["source"],
            False,
            "",
        )

    def test_case_agent_worker_allows_selected_socf_without_authorities(self) -> None:
        fact_export = FactPatternExport(
            source_path=Path("/case/SOCF/B123456_SOCF_JM.odt"),
            source_copy_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM.odt"),
            text_path=Path("/tmp/workspace/current_case/B123456_SOCF_JM_extracted.txt"),
            text="Current-case facts.",
        )
        authority_export = SimpleNamespace(
            authority_count=0,
            case_count=0,
            text_sources=[],
        )

        class DummyWindow:
            client = object()

            def _create_agent_workspace(self) -> Path:
                return Path("/tmp/workspace")

            def _compose_case_agent_prompt(self, *args: object) -> str:
                return "prompt"

            def _write_prompt_file(self, _prompt: str) -> Path:
                return Path("/tmp/prompt.txt")

            def _finish_case_agent_prepare(self, *args: object) -> bool:
                return False

            def _set_status(self, status: str) -> None:
                self.status = status

        window = DummyWindow()
        with (
            patch(
                "open_law_lens.app.export_selected_authorities",
                return_value=authority_export,
            ),
            patch("open_law_lens.app.export_fact_pattern", return_value=fact_export),
            patch("open_law_lens.app.GLib.idle_add") as idle_add,
        ):
            window._agent_prepare_idle = idle_add
            OpenLawLensWindow._prepare_case_agent_worker(  # type: ignore[arg-type]
                window,
                "Summarize the relevant facts.",
                [],
                [],
                [],
                [],
                CurrentCaseSocf(
                    case_name="B123456_Test",
                    case_dir=Path("/case"),
                    path=fact_export.source_path,
                ),
                True,
            )

        idle_add.assert_called_once()
        args = idle_add.call_args.args
        self.assertEqual(args[:3], (
            window._finish_case_agent_prepare,
            Path("/tmp/prompt.txt"),
            Path("/tmp/workspace"),
        ))
        self.assertEqual(len(args[3]), 1)
        self.assertEqual(args[3][0].authority_type, "socf")
        self.assertEqual(args[3][0].text_path, str(fact_export.source_path))
        self.assertEqual(args[3][0].text, fact_export.text)
        self.assertEqual(args[4:], (True, ""))

    def test_agent_launch_env_passes_pi_node_runtime_when_available(self) -> None:
        class DummyCache:
            root = Path("/tmp/open-law-lens-cache")

        class DummyClient:
            cache = DummyCache()
            library = None

        with (
            patch(
                "open_law_lens.app.find_pi_executable",
                return_value="/runtime/bin/pi",
            ),
            patch(
                "open_law_lens.app.find_pi_node_executable",
                return_value="/runtime/bin/node",
            ),
        ):
            env = build_agent_launch_env(
                DummyClient(),  # type: ignore[arg-type]
                Path("/tmp/prompt.txt"),
                Path("/tmp/workspace"),
                "appeal",
            )

        self.assertEqual(env["OPEN_LAW_LENS_PI_BIN"], "/runtime/bin/pi")
        self.assertEqual(
            env["OPEN_LAW_LENS_PI_NODE_BIN"],
            "/runtime/bin/node",
        )
        self.assertNotIn("OPEN_LAW_LENS_PI_THINKING", env)

    def test_appeal_issue_request_includes_legal_question_and_fact_pattern(self) -> None:
        class DummyWindow:
            pass

        window = DummyWindow()
        export = FactPatternExport(
            source_path=Path("/case/facts.odt"),
            source_copy_path=Path("/tmp/workspace/fact_pattern/facts.odt"),
            text_path=Path("/tmp/workspace/fact_pattern/facts_extracted.txt"),
            text="Fact text.",
        )

        prompt = OpenLawLensWindow._compose_appeal_issue_agent_prompt(  # type: ignore[arg-type]
            window,
            "Did the juvenile court abuse its discretion in finding that the child "
            "welfare agency conducted an adequate Cal-ICWA inquiry under Welfare "
            "and Institutions Code section 224.2? No one claims ancestry with any "
            "particular tribe; address the significance of that fact.",
            export,
        )

        self.assertIn(
            "Did the juvenile court abuse its discretion in finding that the child "
            "welfare agency conducted an adequate Cal-ICWA inquiry under Welfare "
            "and Institutions Code section 224.2? No one claims ancestry with any "
            "particular tribe; address the significance of that fact.",
            prompt,
        )
        self.assertIn("Legal question to decide:", prompt)
        self.assertNotIn("Argument to assess:", prompt)
        self.assertNotIn("Issue to assess:", prompt)
        self.assertIn("/tmp/workspace/fact_pattern/facts_extracted.txt", prompt)
        self.assertNotIn("case-search", prompt)
        self.assertNotIn("extract-case", prompt)
        self.assertNotIn("Scholar", prompt)
        self.assertIn(str(export.source_copy_path), prompt)
        self.assertIn(str(export.source_path), prompt)
        self.assertNotIn("Record citation format", prompt)
        self.assertNotIn("Confidence:", prompt)
        self.assertNotIn("Rating: Strong, Medium, Weak, or Frivolous", prompt)
        self.assertNotIn("Use Frivolous only when", prompt)

    def test_appeal_issue_start_requires_embedded_terminal(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._agent_terminal = None
                self.statuses: list[str] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _prepare_appeal_issue_worker(
                self,
                issue: str,
                fact_pattern_path: Path,
                workspace: Path,
            ) -> None:
                pass

        window = DummyWindow()

        window._begin_agent_request = Mock(return_value=False)
        with patch("open_law_lens.app.Vte", None):
            result = OpenLawLensWindow.start_appeal_issue_assessment(  # type: ignore[arg-type]
                window,
                "Issue",
                Path("/tmp/facts.odt"),
            )

        self.assertFalse(result)
        self.assertEqual(window.statuses, [])
        self.assertTrue(window._begin_agent_request.call_args.args[0])

    @patch('open_law_lens.app._AGENT_REQUEST', new=SimpleNamespace(get=lambda: ('synthetic',)))
    def test_appeal_issue_start_creates_workspace_and_thread(self) -> None:
        class DummyThread:
            created: list[tuple[object, tuple[object, ...]]] = []

            def __init__(self, target: object, args: tuple[object, ...], daemon: bool) -> None:
                self.target = target
                self.args = args
                self.daemon = daemon
                DummyThread.created.append((target, args))
                self.started = False

            def start(self) -> None:
                self.started = True

        class DummyWindow:
            def __init__(self) -> None:
                self._agent_terminal = object()
                self.statuses: list[str] = []

            def _create_agent_workspace(self) -> Path:
                return Path("/tmp/appeal-workspace")

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _prepare_appeal_issue_worker(
                self,
                issue: str,
                fact_pattern_path: Path,
                workspace: Path,
            ) -> None:
                pass

        window = DummyWindow()

        window._agent_worker = lambda worker: worker
        with patch("open_law_lens.app.Vte", object()):
            with patch("open_law_lens.app.threading.Thread", DummyThread):
                result = OpenLawLensWindow.start_appeal_issue_assessment(  # type: ignore[arg-type]
                    window,
                    "Issue",
                    Path("/tmp/facts.odt"),
                )

        self.assertTrue(result)
        self.assertEqual(window.statuses, ["Preparing legal question assessment..."])
        self.assertEqual(
            DummyThread.created[0][1],
            ("Issue", Path("/tmp/facts.odt"), Path("/tmp/appeal-workspace")),
        )

    def test_appeal_issue_finish_launches_appeal_mode(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._case_agent_text_sources = ["old"]
                self._agent_mode = "general"
                self.launches: list[tuple[Path, Path, str]] = []

            def _launch_agent_with_prompt(
                self,
                prompt_path: Path,
                workspace: Path,
                mode: str,
            ) -> None:
                self.launches.append((prompt_path, workspace, mode))

        window = DummyWindow()

        with patch("open_law_lens.app.load_config", return_value=AppConfig()):
            result = OpenLawLensWindow._finish_appeal_issue_prepare(  # type: ignore[arg-type]
                window,
                Path("/tmp/prompt.txt"),
                Path("/tmp/workspace"),
            )

        self.assertFalse(result)
        self.assertEqual(window._case_agent_text_sources, [])
        self.assertEqual(window._agent_mode, "appeal")
        self.assertEqual(
            window.launches,
            [(Path("/tmp/prompt.txt"), Path("/tmp/workspace"), "appeal")],
        )

    def test_case_question_scope_uses_bundled_cafe_icon(self) -> None:
        self.assertEqual(AGENT_MODE_ICONS[AGENT_MODE_APPEAL], "cafe-symbolic")
        self.assertEqual(
            QUERY_MODE_PRESENTATION[AGENT_MODE_APPEAL]["placeholder"],
            "Enter the precise legal question for this case",
        )
        self.assertEqual(QUERY_MODE_LABELS[AGENT_MODE_APPEAL], "Case Question")
        self.assertTrue(resources.files("open_law_lens").joinpath(
            "icons", "hicolor", "scalable", "actions", "cafe-symbolic.svg"
        ).is_file())

    @patch('open_law_lens.app._AGENT_REQUEST', new=SimpleNamespace(get=lambda: ('synthetic',)))
    def test_custom_appeal_issue_uses_current_fact_pattern(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.launches: list[tuple[str, Path]] = []

            def _appeal_fact_pattern_path(self) -> Path | None:
                return Path("/tmp/facts.odt")

            def start_appeal_issue_assessment(self, issue: str, fact_pattern_path: Path) -> bool:
                self.launches.append((issue, fact_pattern_path))
                return True

        window = DummyWindow()

        with patch.object(Path, "is_file", return_value=True):
            result = OpenLawLensWindow._start_custom_appeal_issue_assessment(  # type: ignore[arg-type]
                window,
                "  Strange one-off claim.  ",
            )

        self.assertTrue(result)
        self.assertEqual(window.launches, [("Strange one-off claim.", Path("/tmp/facts.odt"))])

    def test_custom_appeal_issue_reports_blank_issue(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.statuses: list[str] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _appeal_fact_pattern_path(self) -> Path | None:
                raise AssertionError("blank issue should stop before fact-pattern lookup")

        window = DummyWindow()

        result = OpenLawLensWindow._start_custom_appeal_issue_assessment(  # type: ignore[arg-type]
            window,
            "   ",
        )

        self.assertFalse(result)
        self.assertEqual(window.statuses, ["Enter a legal question to assess."])

    @patch('open_law_lens.app._AGENT_REQUEST', new=SimpleNamespace(get=lambda: ('synthetic',)))
    def test_custom_appeal_issue_reports_missing_fact_pattern(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.statuses: list[str] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _appeal_fact_pattern_path(self) -> Path | None:
                return Path("/tmp/missing.odt")

            def start_appeal_issue_assessment(self, issue: str, fact_pattern_path: Path) -> bool:
                raise AssertionError("assessment should not launch")

        window = DummyWindow()

        with patch.object(Path, "is_file", return_value=False):
            result = OpenLawLensWindow._start_custom_appeal_issue_assessment(  # type: ignore[arg-type]
                window,
                "Issue",
            )

        self.assertFalse(result)
        self.assertEqual(window.statuses, ["Fact pattern file not found: /tmp/missing.odt"])

    def test_payload_combines_displays_and_offsets_page_markers(self) -> None:
        cluster = {
            "id": 42,
            "case_name": "Example v. State",
            "citations": [{"volume": "1", "reporter": "Cal.5th", "page": "1"}],
            "source_provider": "courtlistener",
        }
        first = DisplayText(
            text="[*1] First opinion.",
            source_field="plain_text",
            page_markers=[
                PageMarker(
                    page_label="1",
                    marker_text="[*1]",
                    start_offset=0,
                    end_offset=4,
                    source_field="plain_text",
                )
            ],
            style_spans=[DisplayStyleSpan("heading", 5, 10)],
        )
        second = DisplayText(
            text="[*2] Second opinion cites Other v. Case (2020) 2 Cal.5th 10.",
            source_field="plain_text",
            page_markers=[
                PageMarker(
                    page_label="2",
                    marker_text="[*2]",
                    start_offset=0,
                    end_offset=4,
                    source_field="plain_text",
                )
            ],
            style_spans=[DisplayStyleSpan("heading", 5, 11)],
        )

        payload = build_case_reader_payload(
            cluster,
            [first, second],
            generation=7,
            opinion_source="Library",
        )

        self.assertEqual(payload.generation, 7)
        self.assertEqual(payload.cluster_id, "42")
        self.assertEqual(payload.opinion_source, "Library")
        self.assertEqual(payload.source_provider, "courtlistener")
        self.assertEqual(payload.text, f"{first.text}\n\n{second.text}")
        self.assertEqual([marker.page_label for marker in payload.page_markers], ["1", "2"])
        self.assertEqual(payload.page_markers[1].start_offset, len(first.text) + 2)
        self.assertEqual(
            payload.style_spans,
            [
                DisplayStyleSpan("heading", 5, 10),
                DisplayStyleSpan("heading", len(first.text) + 7, len(first.text) + 13),
            ],
        )
        self.assertTrue(payload.quality_eligible)
        self.assertTrue(payload.italic_spans)
        self.assertEqual(payload.cited_links[0].lookup_text, "2 Cal.5th 10")

    def test_payload_uses_smart_quotes_without_shifting_offsets(self) -> None:
        cluster = {
            "id": 42,
            "case_name": "Example v. State",
            "citations": [{"volume": "1", "reporter": "Cal.5th", "page": "1"}],
        }
        display = DisplayText(
            text='[*2] The parent said, "I don\'t agree." See Other v. Case (2020) 2 Cal.5th 10.',
            source_field="plain_text",
            page_markers=[
                PageMarker(
                    page_label="2",
                    marker_text="[*2]",
                    start_offset=0,
                    end_offset=4,
                    source_field="plain_text",
                )
            ],
        )

        payload = build_case_reader_payload(cluster, [display])

        self.assertIn("\u201cI don\u2019t agree.\u201d", payload.text)
        self.assertEqual(len(payload.text), len(display.text))
        self.assertEqual(payload.text[payload.page_markers[0].start_offset:payload.page_markers[0].end_offset], "[*2]")
        self.assertEqual(payload.cited_links[0].lookup_text, "2 Cal.5th 10")

    def test_reader_page_marker_hides_only_canonical_star(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()
                self.page_marker_tag = self.reader_buffer.create_tag("page-marker-test")
                self._reader_page_marker_star_tag = self.reader_buffer.create_tag(
                    "page-marker-hidden-star-test",
                    invisible=True,
                )

        window = DummyWindow()
        text = "Before [*373] after."
        marker_start = text.index("[*373]")
        marker = PageMarker(
            page_label="373",
            marker_text="[*373]",
            start_offset=marker_start,
            end_offset=marker_start + len("[*373]"),
            source_field="plain_text",
        )
        window.reader_buffer.set_text(text)

        OpenLawLensWindow._apply_reader_page_marker(  # type: ignore[arg-type]
            window,
            marker,
            text,
        )

        start_iter = window.reader_buffer.get_iter_at_offset(marker.start_offset)
        end_iter = window.reader_buffer.get_iter_at_offset(marker.end_offset)
        self.assertEqual(window.reader_buffer.get_text(start_iter, end_iter, True), "[*373]")
        self.assertEqual(window.reader_buffer.get_text(start_iter, end_iter, False), "[373]")
        self.assertEqual(window.reader_buffer.get_char_count(), len(text))
        for offset in range(marker.start_offset, marker.end_offset):
            self.assertIn(
                window.page_marker_tag,
                window.reader_buffer.get_iter_at_offset(offset).get_tags(),
            )
        self.assertIn(
            window._reader_page_marker_star_tag,
            window.reader_buffer.get_iter_at_offset(marker.start_offset + 1).get_tags(),
        )
        self.assertNotIn(
            window._reader_page_marker_star_tag,
            window.reader_buffer.get_iter_at_offset(marker.start_offset + 2).get_tags(),
        )

    def test_reader_page_marker_keeps_malformed_and_slip_text_visible(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()
                self.page_marker_tag = self.reader_buffer.create_tag("page-marker-test")
                self._reader_page_marker_star_tag = self.reader_buffer.create_tag(
                    "page-marker-hidden-star-test",
                    invisible=True,
                )

        window = DummyWindow()
        text = "[*373] [Slip opn. p. 7]"
        window.reader_buffer.set_text(text)
        malformed = PageMarker(
            page_label="373",
            marker_text="[*999]",
            start_offset=0,
            end_offset=len("[*373]"),
            source_field="plain_text",
        )
        slip_start = text.index("[Slip")
        slip = PageMarker(
            page_label="7",
            marker_text="[Slip opn. p. 7]",
            start_offset=slip_start,
            end_offset=len(text),
            source_field="slip_pdf",
        )

        OpenLawLensWindow._apply_reader_page_marker(  # type: ignore[arg-type]
            window,
            malformed,
            text,
        )
        OpenLawLensWindow._apply_reader_page_marker(  # type: ignore[arg-type]
            window,
            slip,
            text,
        )

        self.assertEqual(
            window.reader_buffer.get_text(
                window.reader_buffer.get_start_iter(),
                window.reader_buffer.get_end_iter(),
                False,
            ),
            text,
        )
        self.assertNotIn(
            window._reader_page_marker_star_tag,
            window.reader_buffer.get_iter_at_offset(1).get_tags(),
        )
        self.assertIn(
            window.page_marker_tag,
            window.reader_buffer.get_iter_at_offset(slip_start + 2).get_tags(),
        )

    def test_immediate_reader_text_uses_shared_page_marker_helper(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()
                self.page_marker_tag = self.reader_buffer.create_tag("page-marker-test")
                self._reader_page_marker_star_tag = self.reader_buffer.create_tag(
                    "page-marker-hidden-star-test",
                    invisible=True,
                )
                self._reader_pagination_mode = "none"
                self._pending_quote_target = None

            def _set_reader_busy(self, _busy: bool) -> None:
                pass

            def _close_reader_find(self, *, clear_entry: bool) -> None:
                pass

            def _update_reader_clipboard_button(self) -> None:
                pass

            def _apply_reader_page_marker(self, marker: PageMarker, text: str) -> None:
                OpenLawLensWindow._apply_reader_page_marker(self, marker, text)  # type: ignore[arg-type]

            def _apply_reader_markdown_spans(self, _spans: object) -> None:
                pass

            def _apply_reader_citation_italics(self, _text: str) -> None:
                pass

            def _apply_reader_citation_links(self, _text: str) -> None:
                pass

            def _apply_reader_prior_brief_links(
                self,
                _text: str,
                _spans: object,
            ) -> None:
                pass

        window = DummyWindow()
        text = "[*373] Opinion text."
        marker = PageMarker("373", "[*373]", 0, len("[*373]"), "plain_text")
        window._clear_reader_citation_links = lambda: None
        window._apply_shared_reader_link_chunk = lambda *args: False

        OpenLawLensWindow._set_reader_text(  # type: ignore[arg-type]
            window,
            text,
            page_markers=[marker],
        )

        self.assertEqual(
            window.reader_buffer.get_text(
                window.reader_buffer.get_start_iter(),
                window.reader_buffer.get_end_iter(),
                False,
            ),
            "[373] Opinion text.",
        )

    def test_chunked_reader_render_uses_shared_page_marker_helper(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()
                self.page_marker_tag = self.reader_buffer.create_tag("page-marker-test")
                self._reader_page_marker_star_tag = self.reader_buffer.create_tag(
                    "page-marker-hidden-star-test",
                    invisible=True,
                )
                self.next_indexes: list[int] = []

            def _case_load_is_current(self, _generation: int, _cluster_id: str) -> bool:
                return True

            def _apply_reader_page_marker(self, marker: PageMarker, text: str) -> None:
                OpenLawLensWindow._apply_reader_page_marker(self, marker, text)  # type: ignore[arg-type]

            def _apply_reader_payload_style_chunk(self, _payload: object, index: int) -> bool:
                self.next_indexes.append(index)
                return False

        window = DummyWindow()
        text = "[*373] Opinion text."
        window.reader_buffer.set_text(text)
        payload = SimpleNamespace(
            generation=1,
            cluster_id="42",
            text=text,
            page_markers=[PageMarker("373", "[*373]", 0, len("[*373]"), "plain_text")],
        )

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda func, *args: func(*args)):
            OpenLawLensWindow._apply_reader_payload_page_marker_chunk(  # type: ignore[arg-type]
                window,
                payload,
                0,
            )

        self.assertEqual(
            window.reader_buffer.get_text(
                window.reader_buffer.get_start_iter(),
                window.reader_buffer.get_end_iter(),
                False,
            ),
            "[373] Opinion text.",
        )
        self.assertEqual(window.next_indexes, [0])

    def test_immediate_reader_text_applies_heading_style_spans(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()
                self._reader_heading_tag = self.reader_buffer.create_tag("heading-test")
                self._reader_brief_subheading_tag = self.reader_buffer.create_tag(
                    "brief-subheading-test"
                )
                self.page_marker_tag = self.reader_buffer.create_tag("page-marker-test")
                self._reader_pagination_mode = "none"
                self._pending_quote_target = None

            def _set_reader_busy(self, _busy: bool) -> None:
                pass

            def _close_reader_find(self, *, clear_entry: bool) -> None:
                pass

            def _update_reader_clipboard_button(self) -> None:
                pass

            def _apply_reader_style_span(
                self,
                span: DisplayStyleSpan,
                text_length: int,
            ) -> None:
                OpenLawLensWindow._apply_reader_style_span(self, span, text_length)  # type: ignore[arg-type]

            def _apply_reader_markdown_spans(self, _spans: object) -> None:
                pass

            def _apply_reader_citation_italics(self, _text: str) -> None:
                pass

            def _apply_reader_citation_links(self, _text: str) -> None:
                pass

            def _apply_reader_prior_brief_links(
                self,
                _text: str,
                _spans: object,
            ) -> None:
                pass

        window = DummyWindow()
        window._clear_reader_citation_links = lambda: None
        window._apply_shared_reader_link_chunk = lambda *args: False
        text = "INTRODUCTION\n\nBackground\n\nOpinion text."
        heading = DisplayStyleSpan("heading", 0, len("INTRODUCTION"))
        subheading_start = text.index("Background")
        subheading = DisplayStyleSpan(
            "brief-subheading",
            subheading_start,
            subheading_start + len("Background"),
        )

        OpenLawLensWindow._set_reader_text(  # type: ignore[arg-type]
            window,
            text,
            style_spans=[heading, subheading],
        )

        self.assertIn(
            window._reader_heading_tag,
            window.reader_buffer.get_iter_at_offset(2).get_tags(),
        )
        self.assertNotIn(
            window._reader_heading_tag,
            window.reader_buffer.get_iter_at_offset(len("INTRODUCTION") + 2).get_tags(),
        )
        self.assertIn(
            window._reader_brief_subheading_tag,
            window.reader_buffer.get_iter_at_offset(subheading_start + 2).get_tags(),
        )

    def test_chunked_reader_render_applies_styles_before_citation_italics(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.applied: list[DisplayStyleSpan] = []
                self.next_indexes: list[int] = []

            def _case_load_is_current(self, _generation: int, _cluster_id: str) -> bool:
                return True

            def _apply_reader_style_span(
                self,
                span: DisplayStyleSpan,
                _text_length: int,
            ) -> None:
                self.applied.append(span)

            def _apply_reader_payload_style_chunk(self, payload, index):  # type: ignore[no-untyped-def]
                return OpenLawLensWindow._apply_reader_payload_style_chunk(self, payload, index)  # type: ignore[arg-type]

            def _apply_reader_payload_italic_chunk(self, _payload, index):  # type: ignore[no-untyped-def]
                self.next_indexes.append(index)
                return False

        span = DisplayStyleSpan("heading", 0, len("DISCUSSION"))
        payload = build_case_reader_payload(
            {"id": 42, "case_name": "Example"},
            [
                DisplayText(
                    "DISCUSSION\n\nText.",
                    "plain_text",
                    [],
                    style_spans=[span],
                )
            ],
        )
        window = DummyWindow()

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda func, *args: func(*args)):
            OpenLawLensWindow._apply_reader_payload_style_chunk(  # type: ignore[arg-type]
                window,
                payload,
                0,
            )

        self.assertEqual(window.applied, [span])
        self.assertEqual(window.next_indexes, [0])

    def test_case_header_text_keeps_complete_formatted_citation(self) -> None:
        class DummyWindow:
            pass

        cited = {
            "id": 42,
            "case_name_short": "Example v. State",
            "date_filed": "2020-06-01",
            "citations": [{"volume": "1", "reporter": "Cal.5th", "page": "1"}],
        }
        initials = {
            "id": "external-jh",
            "case_name": "JH v. GH",
            "date_filed": "2021-04-28",
            "citations": [
                {"volume": "63", "reporter": "Cal.App.5th", "page": "633"}
            ],
        }
        uncited = {"id": 43, "case_name": "Uncited Example"}

        self.assertEqual(
            OpenLawLensWindow._case_header_text(DummyWindow(), cited),  # type: ignore[arg-type]
            "Example v. State (2020) 1 Cal.5th 1",
        )
        self.assertEqual(
            OpenLawLensWindow._case_header_text(DummyWindow(), initials),  # type: ignore[arg-type]
            "J.H. v. G.H. (2021) 63 Cal.App.5th 633",
        )
        self.assertEqual(
            OpenLawLensWindow._case_header_text(DummyWindow(), uncited),  # type: ignore[arg-type]
            "Uncited Example",
        )

    def test_case_reader_masthead_splits_reporter_and_slip_metadata(self) -> None:
        official = {
            "id": 42,
            "case_name_short": "Example v. State",
            "date_filed": "2020-06-01",
            "citations": [{"volume": "1", "reporter": "Cal.5th", "page": "1"}],
        }
        parenthetical = {
            "id": 43,
            "case_name_short": "People v. Superior Court (Romero)",
            "date_filed": "1996-06-20",
            "citations": [{"volume": "13", "reporter": "Cal.4th", "page": "497"}],
        }
        slip = {
            "id": 44,
            "case_name_short": "In re L.G.",
            "date_filed": "2026-03-06",
        }
        slip_citation = FormattedCitation(
            plain_text="In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
            html_text="<i>In re L.G.</i> (Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
        )

        official_masthead = case_reader_masthead(official)
        parenthetical_masthead = case_reader_masthead(parenthetical)
        slip_masthead = case_reader_masthead(slip, slip_citation)
        uncited_masthead = case_reader_masthead(
            {"id": 45, "case_name": "Uncited Example"}
        )

        self.assertEqual(
            (official_masthead.title, official_masthead.metadata),
            ("Example v. State", "(2020) 1 Cal.5th 1"),
        )
        self.assertEqual(
            (parenthetical_masthead.title, parenthetical_masthead.metadata),
            (
                "People v. Superior Court (Romero)",
                "(1996) 13 Cal.4th 497",
            ),
        )
        self.assertEqual(
            (slip_masthead.title, slip_masthead.metadata),
            (
                "In re L.G.",
                "(Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
            ),
        )
        self.assertEqual(
            (uncited_masthead.title, uncited_masthead.metadata),
            ("Uncited Example", ""),
        )

    def test_saved_answer_masthead_uses_optional_disposition_subtitle(self) -> None:
        with_subtitle = saved_answer_reader_masthead(
            {
                "title": "Successive Representation Conflict",
                "subtitle": "Likely disqualification",
            },
            {},
        )
        without_subtitle = saved_answer_reader_masthead(
            {},
            {"title": "Legacy saved answer"},
        )

        self.assertEqual(
            (with_subtitle.title, with_subtitle.metadata),
            ("Successive Representation Conflict", "Likely disqualification"),
        )
        self.assertEqual(
            (without_subtitle.title, without_subtitle.metadata),
            ("Legacy saved answer", ""),
        )

    def test_authority_mastheads_support_structured_and_legacy_payloads(self) -> None:
        structured_statute = statute_reader_masthead(
            {
                "code_label": "Welfare and Institutions Code",
                "section": "300",
                "title": "Welfare and Institutions Code section 300",
                "citation": "Welf. & Inst. Code, § 300",
            }
        )
        legacy_statute = statute_reader_masthead(
            {
                "title": "Welfare and Institutions Code section 300",
                "citation": "Welf. & Inst. Code, § 300",
            }
        )
        structured_rule = rule_reader_masthead(
            {
                "rule_number": "8.11",
                "title": "California Rules of Court, rule 8.11",
                "citation": "Cal. Rules of Court, rule 8.11",
            }
        )
        minimal_rule = rule_reader_masthead({"title": "Legacy local rule"})

        self.assertEqual(
            (structured_statute.title, structured_statute.metadata),
            ("Welfare and Institutions Code", "§ 300"),
        )
        self.assertEqual(structured_statute, legacy_statute)
        self.assertEqual(
            (structured_rule.title, structured_rule.metadata),
            ("California Rules of Court", "Rule 8.11"),
        )
        self.assertEqual(
            (minimal_rule.title, minimal_rule.metadata),
            ("Legacy local rule", ""),
        )

    def test_current_case_mastheads_and_duplicate_metadata_are_normalized(self) -> None:
        socf = current_case_reader_masthead(
            "In re Example",
            "Statement of Case and Facts",
        )
        report = current_case_reader_masthead(
            "In re Example",
            "Suggested Reply Arguments",
        )

        self.assertEqual(
            (socf.title, socf.metadata),
            ("In re Example", "Statement of Case and Facts"),
        )
        self.assertEqual(
            (report.title, report.metadata),
            ("In re Example", "Suggested Reply Arguments"),
        )
        self.assertEqual(reader_masthead("Same title", " same   title ").metadata, "")

    def test_ineligible_loaded_case_starts_browser_recovery(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._reader_has_official_pagination = True
                self._pending_auto_scholar_cluster_id = "42"
                self._pending_auto_scholar_query = "10 Cal.App.5th 25"
                self.busy: list[tuple[bool, str]] = []
                self.statuses: list[str] = []
                self.recovery_calls: list[dict[str, object]] = []

            def _set_reader_busy(self, busy: bool, message: str = "") -> None:
                self.busy.append((busy, message))

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _start_browser_recovery(
                self,
                query: str,
                *,
                expected_citation: str = "",
                cluster_id: str = "",
                case_name: str = "",
                transient_notice: bool = False,
                cache_generation: int | None = None,
                existing_cluster: dict | None = None,
            ) -> None:
                self.recovery_calls.append(
                    {
                        "query": query,
                        "target": (expected_citation, cluster_id, existing_cluster),
                        "transient_notice": transient_notice,
                        "cache_generation": cache_generation,
                    }
                )

            def _update_reader_clipboard_button(self) -> None:
                pass

        window = DummyWindow()

        result = OpenLawLensWindow._finish_case_quality_status(  # type: ignore[arg-type]
            window,
            "42",
            False,
            "No embedded reporter page markers.",
            "Fetched",
            cluster={"id": 42, "case_name": "In re Selected Case"},
        )

        self.assertFalse(result)
        self.assertFalse(window._reader_has_official_pagination)
        self.assertEqual(window._pending_auto_scholar_cluster_id, "")
        self.assertEqual(window._pending_auto_scholar_query, "")
        self.assertEqual(window.statuses[-1], "Recovering official reporter text through Google Scholar...")
        self.assertEqual(
            window.recovery_calls,
            [
                {
                    "query": "10 Cal.App.5th 25",
                    "target": ("10 Cal.App.5th 25", "42", {"id": 42, "case_name": "In re Selected Case"}),
                    "transient_notice": True,
                    "cache_generation": None,
                }
            ],
        )

    def test_scholar_recovery_ignores_previous_case_and_stale_result(self) -> None:
        window = SimpleNamespace(
            client=Mock(), _reader_display_cluster={"id": 42, "case_name": "Old case"},
            _browser_recovery_progress=Mock(), _browser_recovery_cancelled=Mock(return_value=True),
            _finish_browser_recovery=Mock(), _browser_recovery_is_current=Mock(return_value=False),
            _update_find_paginated_copy_button=Mock(), _set_browser_recovery_cancel_visible=Mock(),
            _set_reader_busy=Mock(), _refresh_after_scholar_import=Mock(),
            _browser_recovery_transient_notice=True,
        )
        service = SimpleNamespace(authority=object(), imported=object())
        with (
            patch("open_law_lens.app.recover_official_copy", return_value=service) as recover,
            patch("open_law_lens.app.GLib.idle_add"),
        ):
            OpenLawLensWindow._browser_recovery_worker(
                window, "47 Cal.App.5th 870", "47 Cal.App.5th 870", "", "In re Austin J.", None, "2020",
            )
        self.assertIsNone(recover.call_args.kwargs["existing_cluster"])
        self.assertEqual(recover.call_args.kwargs["cluster_id"], "")
        self.assertEqual(recover.call_args.kwargs["case_name"], "In re Austin J.")
        self.assertFalse(OpenLawLensWindow._finish_browser_recovery(window, service))
        window._set_reader_busy.assert_not_called()
        window._refresh_after_scholar_import.assert_not_called()

    def test_case_worker_uses_slip_opinion_before_scholar_fallback(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.payloads = []
                self.client = MagicMock()
                self.client.fetch_cluster_opinions.return_value = [
                    {"id": 10, "plain_text": "Unpaginated CourtListener text."}
                ]
                self.client.last_opinion_source = "Fetched"
                self.client.reader_opinions.return_value = self.client.fetch_cluster_opinions.return_value
                self.client.opinion_display.return_value = DisplayText(
                    "Unpaginated CourtListener text.",
                    "plain_text",
                    [],
                )
                self.client.fetch_cluster_slip_opinion.return_value = SlipOpinionResult(
                    case_number="A173218",
                    source_url="https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
                    pdf_path=Path("/tmp/A173218.PDF"),
                    display=DisplayText(
                        "[Slip opn. p. 1]\nSlip text.",
                        "slip_pdf",
                        [PageMarker("1", "[Slip opn. p. 1]", 0, 16, "slip_pdf")],
                    ),
                    date_filed="2026-06-01",
                )

            def _start_reader_payload_render(self, payload):  # type: ignore[no-untyped-def]
                self.payloads.append(payload)
                return False

            def _apply_case_error(self, *_args):  # type: ignore[no-untyped-def]
                raise AssertionError("case error should not be used")

        window = DummyWindow()
        cluster = {
            "id": 42,
            "case_name": "Example v. State",
            "citations": [{"volume": "10", "reporter": "Cal.App.5th", "page": "25"}],
            "precedential_status": "Published",
            "date_filed": "2026-06-01",
            "docket": {"docket_number": "A173218", "court": {"id": "calctapp1d"}},
        }

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda func, *args: func(*args)):
            OpenLawLensWindow._case_worker(window, cluster, 7, 8)  # type: ignore[arg-type]

        self.assertEqual(len(window.payloads), 1)
        payload = window.payloads[0]
        self.assertEqual(payload.pagination_mode, "slip")
        self.assertEqual(payload.slip_case_number, "A173218")
        self.assertIn("Slip text.", payload.text)
        window.client.fetch_cluster_slip_opinion.assert_called_once_with(
            cluster,
            force=False,
            max_age_days=180,
            populate_research_cache=False,
        )

    def test_case_worker_checks_courtlistener_before_cached_slip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir) / "cache")
            cache.write_slip_opinion_payload(
                "A173218",
                {
                    "case_number": "A173218",
                    "source_url": "https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
                    "date_filed": "2026-03-06",
                    "display": {
                        "text": "[Slip opn. p. 1]\nSaved slip text.",
                        "source_field": "slip_pdf",
                        "page_markers": [
                            {
                                "page_label": "1",
                                "marker_text": "[Slip opn. p. 1]",
                                "start_offset": 0,
                                "end_offset": 16,
                                "source_field": "slip_pdf",
                            }
                        ],
                    },
                },
            )

            class DummyWindow:
                def __init__(self) -> None:
                    self.payloads = []
                    self.client = MagicMock()
                    self.client.cache = cache
                    self.client.last_opinion_source = "Fetched"
                    self.client.fetch_cluster_opinions.return_value = [
                        {"id": 10, "plain_text": "Unpaginated CourtListener text."}
                    ]
                    self.client.reader_opinions.return_value = self.client.fetch_cluster_opinions.return_value
                    self.client.opinion_display.return_value = DisplayText(
                        "Unpaginated CourtListener text.",
                        "plain_text",
                        [],
                    )
                    self.client.fetch_cluster_slip_opinion.side_effect = AssertionError(
                        "Slip PDF should already be cached"
                    )

                def _start_reader_payload_render(self, payload):  # type: ignore[no-untyped-def]
                    self.payloads.append(payload)
                    return False

                def _apply_case_error(self, *_args):  # type: ignore[no-untyped-def]
                    raise AssertionError("case error should not be used")

            window = DummyWindow()
            cluster = {
                "id": 42,
                "case_name_short": "In re L.G.",
                "precedential_status": "Published",
                "date_filed": "2026-03-06",
                "docket": {"docket_number": "A173218", "court": {"id": "calctapp1d"}},
            }

            with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda func, *args: func(*args)):
                OpenLawLensWindow._case_worker(window, cluster, 7, 8)  # type: ignore[arg-type]

            window.client.fetch_cluster_opinions.assert_called_once()
            window.client.fetch_cluster_slip_opinion.assert_not_called()
            self.assertEqual(len(window.payloads), 1)
            payload = window.payloads[0]
            self.assertEqual(payload.pagination_mode, "slip")
            self.assertEqual(payload.opinion_source, "Research Cache")
            self.assertIn("Saved slip text.", payload.text)

    def test_forced_case_worker_uses_slip_opinion_without_courtlistener_blob_first(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.payloads = []
                self.busy: list[tuple[bool, str]] = []
                self.client = MagicMock()
                self.client.fetch_cluster_opinions.side_effect = AssertionError(
                    "forced slip lookup should not fetch CourtListener opinion text first"
                )
                self.client.fetch_cluster_slip_opinion.return_value = SlipOpinionResult(
                    case_number="A173218",
                    source_url="https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
                    pdf_path=Path("/tmp/A173218.PDF"),
                    display=DisplayText(
                        "[Slip opn. p. 1]\nSlip text.",
                        "slip_pdf",
                        [PageMarker("1", "[Slip opn. p. 1]", 0, 16, "slip_pdf")],
                    ),
                    date_filed="2026-03-06",
                )

            def _set_reader_busy(self, busy: bool, message: str = "") -> None:
                self.busy.append((busy, message))

            def _start_reader_payload_render(self, payload):  # type: ignore[no-untyped-def]
                self.payloads.append(payload)
                return False

            def _apply_case_error(self, *_args):  # type: ignore[no-untyped-def]
                raise AssertionError("case error should not be used")

        window = DummyWindow()
        cluster = {
            "id": 42,
            "case_name_short": "In re L.G.",
            "precedential_status": "Published",
            "date_filed": "2026-03-06",
            "docket_number": "A173218",
            "docket": {"court": {"id": "calctapp1d"}},
        }

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda func, *args: func(*args)):
            OpenLawLensWindow._case_worker(window, cluster, 7, 8, True)  # type: ignore[arg-type]

        window.client.fetch_cluster_opinions.assert_not_called()
        window.client.fetch_cluster_slip_opinion.assert_called_once_with(
            cluster,
            force=True,
            max_age_days=180,
            populate_research_cache=False,
        )
        self.assertEqual(window.payloads[0].pagination_mode, "slip")
        self.assertEqual(
            window.busy[:2],
            [
                (True, "Downloading slip opinion PDF..."),
                (True, "Rendering slip opinion..."),
            ],
        )

    def test_start_reader_payload_render_replaces_header_with_slip_citation(self) -> None:
        class DummyBuffer:
            def __init__(self) -> None:
                self.text = ""

            def set_text(self, text: str) -> None:
                self.text = text

        class DummyWindow:
            def __init__(self) -> None:
                self.client = MagicMock()
                self.reader_buffer = DummyBuffer()
                self.headers: list[tuple[str, str, str]] = []
                self.source_providers: list[str] = []
                self._research_cache_generation = 1

            def _case_load_is_current(self, _generation: int, _cluster_id: str) -> bool:
                return True

            def _close_reader_find(self, *, clear_entry: bool) -> None:
                pass

            def _set_reader_header(
                self,
                text: str,
                citation: FormattedCitation | None = None,
                cluster: dict[str, object] | None = None,
                subtitle: str = "",
            ) -> None:
                del cluster
                self.headers.append(
                    (text, subtitle, citation.plain_text if citation else "")
                )

            def _clear_reader_citation_links(self) -> None:
                pass

            def _set_reader_source_provider(self, provider: str) -> None:
                self.source_providers.append(provider)

            def _update_reader_clipboard_button(self) -> None:
                pass

            def _insert_reader_payload_text_chunk(self, *_args: object) -> bool:
                return False

        cluster = {
            "id": 42,
            "case_name_short": "In re L.G.",
            "date_filed": "2026-03-06",
            "docket": {"docket_number": "A173218"},
        }
        payload = build_case_reader_payload(
            cluster,
            [
                DisplayText(
                    "[Slip opn. p. 1]\nSlip text.",
                    "slip_pdf",
                    [PageMarker("1", "[Slip opn. p. 1]", 0, 16, "slip_pdf")],
                )
            ],
            generation=1,
            cache_generation=1,
            source_provider="california_courts",
            pagination_mode="slip",
            slip_source_url="https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
            slip_case_number="A173218",
        )
        window = DummyWindow()

        with patch("open_law_lens.app.GLib.idle_add", return_value=None):
            OpenLawLensWindow._start_reader_payload_render(window, payload)  # type: ignore[arg-type]

        citation = "In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___"
        self.assertEqual(
            window.headers,
            [
                (
                    "In re L.G.",
                    "(Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
                    citation,
                )
            ],
        )
        self.assertEqual(window.source_providers, ["california_courts"])

    def test_reader_opinion_hydration_keeps_loaded_research_set_clean(self) -> None:
        class DummyBuffer:
            def set_text(self, _text: str) -> None:
                pass

        class DummyClient:
            def __init__(self, cache: JsonCache) -> None:
                self.cache = cache

        class DummyWindow:
            def __init__(self, cache: JsonCache) -> None:
                self.client = DummyClient(cache)
                self.reader_buffer = DummyBuffer()
                self._research_cache_generation = 1

            def _case_load_is_current(self, _generation: int, _cluster_id: str) -> bool:
                return True

            def _close_reader_find(self, *, clear_entry: bool) -> None:
                pass

            def _clear_reader_citation_links(self) -> None:
                pass

            def _update_reader_clipboard_button(self) -> None:
                pass

            def _insert_reader_payload_text_chunk(self, *_args: object) -> bool:
                return False

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir) / "cache")
            cluster = {"id": 42, "case_name": "Example v. State"}
            cache.upsert_cluster(cluster)
            cache.set_active_research_set(7, "Example")
            payload = build_case_reader_payload(
                cluster,
                [DisplayText("Opinion text.", "plain_text", [])],
                generation=1,
                cache_generation=1,
                opinion_ids=("10",),
            )
            window = DummyWindow(cache)

            with patch("open_law_lens.app.GLib.idle_add", return_value=None):
                OpenLawLensWindow._start_reader_payload_render(  # type: ignore[arg-type]
                    window,
                    payload,
                )

            metadata = cache.active_research_set_metadata()
            self.assertIsNotNone(metadata)
            assert metadata is not None
            self.assertFalse(metadata["dirty"])
            self.assertEqual(cache.list_case_entries()[0]["opinion_ids"], ["10"])

    def test_case_number_direct_slip_lookup_uses_pdf_metadata_for_header_citation(self) -> None:
        class EmptySearchPage:
            results: list[object] = []

        class DummyClient:
            def search_cases(self, _query: str, *, page_size: int) -> EmptySearchPage:
                return EmptySearchPage()

            def fetch_slip_opinion(self, _case_number: str) -> SlipOpinionResult:
                return SlipOpinionResult(
                    case_number="A173218",
                    source_url="https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
                    pdf_path=Path("/tmp/A173218.PDF"),
                    display=DisplayText(
                        "[Slip opn. p. 1]\nFiled 3/6/26\n\nIn re L.G., a Person Coming Under the Juvenile Court Law.\n\nText.",
                        "slip_pdf",
                        [PageMarker("1", "[Slip opn. p. 1]", 0, 16, "slip_pdf")],
                    ),
                    date_filed="",
                )

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self.finished: list[dict[str, object]] = []

            def _finish_case_number_direct_slip_lookup(
                self,
                cluster: dict[str, object],
                *_args: object,
            ) -> bool:
                self.finished.append(cluster)
                return False

        window = DummyWindow()

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda func, *args: func(*args)):
            OpenLawLensWindow._case_number_lookup_worker(window, "A173218", 1, 1)  # type: ignore[arg-type]

        self.assertEqual(window.finished[0]["case_name_short"], "In re L.G.")
        self.assertEqual(window.finished[0]["date_filed"], "2026-03-06")

    def test_case_number_cluster_lookup_forces_slip_worker(self) -> None:
        class ImmediateThread:
            def __init__(self, *, target: object, args: tuple[object, ...], daemon: bool = False) -> None:
                self.target = target
                self.args = args

            def start(self) -> None:
                self.target(*self.args)  # type: ignore[misc]

        class DummyCache:
            def upsert_cluster(self, _cluster: dict[str, object]) -> str:
                return "10805052"

        class DummyClient:
            def __init__(self, cluster: dict[str, object]) -> None:
                self.cache = DummyCache()
                self._cluster = cluster

            def cached_clusters(self) -> list[dict[str, object]]:
                return [self._cluster]

        class DummyWindow:
            def __init__(self, cluster: dict[str, object]) -> None:
                self.client = DummyClient(cluster)
                self._research_cache_generation = 3
                self.sidebar_kwargs: list[dict[str, object]] = []
                self.worker_args: list[tuple[dict[str, object], int, int, bool]] = []

            def _set_sidebar_clusters(self, _clusters: list[dict[str, object]], **kwargs: object) -> None:
                self.sidebar_kwargs.append(kwargs)

            def _set_status(self, _status: str) -> None:
                pass

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                pass

            def _begin_case_load(self, _cluster: dict[str, object]) -> int:
                return 9

            def _case_worker(
                self,
                cluster: dict[str, object],
                generation: int,
                cache_generation: int,
                force_slip_opinion: bool = False,
            ) -> None:
                self.worker_args.append((cluster, generation, cache_generation, force_slip_opinion))

        cluster = {"id": 10805052, "case_name_short": "In re L.G."}
        window = DummyWindow(cluster)

        with patch("open_law_lens.app.threading.Thread", ImmediateThread):
            OpenLawLensWindow._finish_case_number_cluster_lookup(  # type: ignore[arg-type]
                window,
                cluster,
                "A173218",
                3,
            )

        self.assertTrue(window.sidebar_kwargs[0]["suppress_selection_lookup"])
        loaded_cluster, generation, cache_generation, force_slip = window.worker_args[0]
        self.assertEqual(loaded_cluster["docket_number"], "A173218")
        self.assertEqual(generation, 9)
        self.assertEqual(cache_generation, 3)
        self.assertTrue(force_slip)

    def _browser_recovery_dummy_window(self) -> object:
        class DummyWindow:
            def __init__(self) -> None:
                self._browser_recovery_running = True
                self._find_paginated_manual_retry = True
                self._browser_recovery_transient_notice = True
                self._browser_recovery_cache_generation = None
                self._browser_recovery_query = "10 Cal.App.5th 25"
                self._browser_recovery_cluster_id = ""
                self._browser_recovery_citation = ""
                self._browser_recovery_case_name = ""
                self._browser_recovery_cancel_requested = False
                self._reader_display_cluster = None
                self._selected_cluster = None
                self._research_cache_generation = 3
                self.notices: list[bool] = []
                self.recovery_notices: list[tuple[str, str, bool]] = []
                self.statuses: list[str] = []
                self.refreshed: list[object] = []

            def _update_find_paginated_copy_button(self) -> None:
                pass

            def _set_browser_recovery_cancel_visible(self, _visible: bool) -> None:
                pass

            def _browser_recovery_failure_message(self, outcome: str) -> str:
                return {
                    "not_found": "Google Scholar returned no matching official reporter copy.",
                }.get(outcome, f"failure:{outcome}")

            def _set_reader_busy(self, _busy: bool, _message: str = "") -> None:
                pass

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _show_official_pagination_not_found_notice(self, *, can_view_current: bool) -> None:
                self.notices.append(can_view_current)

            def _show_recovery_notice(
                self, title: str, message: str, *, can_view_current: bool = True
            ) -> None:
                self.recovery_notices.append((title, message, can_view_current))

            def _refresh_after_scholar_import(self, imported: object) -> None:
                self.refreshed.append(imported)

        return DummyWindow

    def _service_result(
        self,
        outcome: str,
        *,
        message: str = "",
        imported: object | None = None,
        recovery_outcome: str | None = None,
    ) -> ScholarRecoveryServiceResult:
        recovery = ScholarRecoveryOutcome(
            1,
            recovery_outcome or outcome,
            "10 Cal.App.5th 25",
            "",
            message,
        )
        return ScholarRecoveryServiceResult(
            outcome=outcome,
            recovery=recovery,
            imported=imported,  # type: ignore[arg-type]
            reason=message,
        )

    def test_browser_recovery_not_found_keeps_baseline_and_shows_notice(self) -> None:
        window = self._browser_recovery_dummy_window()()  # type: ignore[call-arg]
        service = self._service_result("not_found")

        OpenLawLensWindow._finish_browser_recovery(  # type: ignore[arg-type]
            window,
            service,
        )

        self.assertEqual(window.refreshed, [])
        self.assertEqual(window.notices, [])
        self.assertEqual(len(window.recovery_notices), 1)
        title, _message, can_view_current = window.recovery_notices[0]
        self.assertEqual(title, "No Matching Scholar Copy Found")
        self.assertTrue(can_view_current)
        self.assertIn("no matching official reporter copy", window.statuses[-1])

    def test_browser_recovery_blocked_reports_blocker_without_import(self) -> None:
        window = self._browser_recovery_dummy_window()()  # type: ignore[call-arg]
        service = self._service_result("blocked", message="CAPTCHA shown", recovery_outcome="blocked")

        OpenLawLensWindow._finish_browser_recovery(  # type: ignore[arg-type]
            window,
            service,
        )

        self.assertEqual(window.refreshed, [])
        self.assertEqual(window.statuses[-1], "CAPTCHA shown")
        self.assertEqual(len(window.recovery_notices), 1)
        title, _message, _can_view = window.recovery_notices[0]
        self.assertEqual(title, "Scholar Access Blocked")

    def test_failure_dialog_preserves_failed_operation_stage_and_reason_code(self) -> None:
        from dataclasses import replace
        window = self._browser_recovery_dummy_window()()
        reason = "The result link was activated, but the selected browser window never showed a Scholar opinion URL."
        service = replace(self._service_result("failed", message=reason),
                          stage="opinion", reason_code="page_load_timeout")
        OpenLawLensWindow._finish_browser_recovery(window, service)
        title, body, _ = window.recovery_notices[0]
        self.assertEqual(title, "Scholar Recovery Failed")
        self.assertEqual(body, reason + "\n\nStage: opinion\nCode: page_load_timeout")

    def test_browser_recovery_busy_and_cancelled_show_status_without_modal(self) -> None:
        window = self._browser_recovery_dummy_window()()  # type: ignore[call-arg]
        busy = self._service_result("busy", message="Another Scholar recovery is already running.")
        OpenLawLensWindow._finish_browser_recovery(window, busy)  # type: ignore[arg-type]
        cancelled = self._service_result("cancelled", message="Scholar recovery was cancelled.")
        OpenLawLensWindow._finish_browser_recovery(window, cancelled)  # type: ignore[arg-type]

        self.assertEqual(window.recovery_notices, [])
        self.assertEqual(window.notices, [])
        self.assertEqual(window.statuses[-1], "Scholar recovery was cancelled.")

    def test_browser_recovery_unexpected_error_shows_failed_modal(self) -> None:
        window = self._browser_recovery_dummy_window()()  # type: ignore[call-arg]
        OpenLawLensWindow._finish_browser_recovery_unexpected_error(  # type: ignore[arg-type]
            window,
            "boom",
        )
        self.assertEqual(window.statuses[-1], "Scholar recovery failed: boom")
        self.assertEqual(len(window.recovery_notices), 1)
        title, message, _can_view = window.recovery_notices[0]
        self.assertEqual(title, "Scholar Recovery Failed")
        self.assertEqual(message, "boom")

    def test_browser_recovery_imported_refreshes_reader(self) -> None:
        window = self._browser_recovery_dummy_window()()  # type: ignore[call-arg]
        imported = ScholarClipboardImport(
            "In re C.L.",
            "116 Cal.App.5th 53",
            "42",
            "1",
            3,
            True,
            "",
        )
        service = self._service_result("imported", imported=imported, recovery_outcome="copied")

        OpenLawLensWindow._finish_browser_recovery(  # type: ignore[arg-type]
            window,
            service,
        )

        self.assertEqual(window.refreshed, [imported])

    def test_clipboard_recovery_imports_matching_opinion(self) -> None:
        class DummyFeedback:
            def __init__(self) -> None:
                self.text = ""

            def set_text(self, text: str) -> None:
                self.text = text

        class DummyWindow:
            def __init__(self) -> None:
                self.saved: list[dict[str, object]] = []
                self.closed = False

            def _set_status(self, _status: str) -> None:
                pass

            def _save_imported_official_text(self, **kwargs: object) -> bool:
                self.saved.append(kwargs)
                return True

            def _close_external_lookup_window(self) -> None:
                self.closed = True

        copied_text = """A.H. v. Superior Court, 89 Cal.App.5th 504 - Cal: Court of Appeal 2023
89 Cal.App.5th 504 (2023)
A.H., Petitioner, v. THE SUPERIOR COURT, Respondent.

*510 OPINION

Opinion text.

*511 Additional text.
"""
        window = DummyWindow()
        feedback = DummyFeedback()

        imported = OpenLawLensWindow._import_scholar_clipboard_text(  # type: ignore[arg-type]
            window,
            copied_text,
            expected_citation="89 Cal.App.5th 504",
            case_name_hint="A.H. v. Superior Court",
            source_url="https://scholar.google.com/scholar?q=89+Cal.App.5th+504",
            feedback=feedback,
        )

        self.assertTrue(imported)
        self.assertTrue(window.closed)
        self.assertEqual(window.saved[0]["official_citation"], "89 Cal.App.5th 504")
        self.assertEqual(window.saved[0]["case_name"], "A.H. v. Superior Court")
        self.assertIn("*510", str(window.saved[0]["imported_text"]))

    def test_clipboard_recovery_rejects_citation_only_and_wrong_case(self) -> None:
        class DummyFeedback:
            def __init__(self) -> None:
                self.text = ""

            def set_text(self, text: str) -> None:
                self.text = text

        class DummyWindow:
            def __init__(self) -> None:
                self.statuses: list[str] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _save_imported_official_text(self, **_kwargs: object) -> bool:
                raise AssertionError("Invalid clipboard text must not be saved.")

        window = DummyWindow()
        feedback = DummyFeedback()
        common = {
            "expected_citation": "89 Cal.App.5th 504",
            "case_name_hint": "A.H. v. Superior Court",
            "source_url": "https://scholar.google.com/",
            "feedback": feedback,
        }

        self.assertFalse(
            OpenLawLensWindow._import_scholar_clipboard_text(  # type: ignore[arg-type]
                window,
                "89 Cal.App.5th 504",
                **common,
            )
        )
        self.assertIn("only the citation", feedback.text)

        self.assertFalse(
            OpenLawLensWindow._import_scholar_clipboard_text(  # type: ignore[arg-type]
                window,
                "Wrong v. Case (2023) 88 Cal.App.5th 100\n*105 OPINION",
                **common,
            )
        )
        self.assertIn("does not match", feedback.text)

    def test_browser_recovery_import_ineligible_shows_notice(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.notices: list[bool] = []
                self.statuses: list[str] = []
                self._reader_busy_label = None
                self.client = MagicMock()
                self.client.cache.read_cached_cluster.return_value = None

            def _set_reader_busy(self, _busy: bool, _message: str = "") -> None:
                pass

            def _update_browser_recovery_stage(self, _stage: object, _elapsed: object) -> None:
                pass

            def _show_official_pagination_not_found_notice(self, *, can_view_current: bool) -> None:
                self.notices.append(can_view_current)

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                pass

            def _set_sidebar_clusters(self, _clusters: object, **_kwargs: object) -> None:
                pass

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        window = DummyWindow()
        imported = ScholarClipboardImport(
            "In re C.L.",
            "116 Cal.App.5th 53",
            "42",
            "1",
            0,
            False,
            "No qualifying official pagination.",
        )

        OpenLawLensWindow._refresh_after_scholar_import(  # type: ignore[arg-type]
            window,
            imported,
        )

        self.assertEqual(window.notices, [True])
        self.assertIn("did not provide official reporter pagination", window.statuses[-1])

    def test_browser_recovery_import_eligible_reloads(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.statuses: list[str] = []
                self.reloaded: list[object] = []
                self._reader_busy_label = None
                self.client = MagicMock()
                self.client.cache.read_cached_cluster.return_value = None

            def _set_reader_busy(self, _busy: bool, _message: str = "") -> None:
                pass

            def _update_browser_recovery_stage(self, _stage: object, _elapsed: object) -> None:
                pass

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                self.reloaded.append(force)

            def _set_sidebar_clusters(self, _clusters: object, **_kwargs: object) -> None:
                pass

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        window = DummyWindow()
        imported = ScholarClipboardImport(
            "In re C.L.",
            "116 Cal.App.5th 53",
            "42",
            "1",
            3,
            True,
            "",
        )

        OpenLawLensWindow._refresh_after_scholar_import(  # type: ignore[arg-type]
            window,
            imported,
        )

        self.assertIn("Imported Scholar official reporter text", window.statuses[-1])

    def test_reader_and_agent_citation_links_use_shared_lookup_path(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.opened: list[str] = []
                self.links: list[CitedCaseLink | None] = []
                self.populate_values: list[bool] = []
                self._selected_agent_answer = None

            def _start_lookup(
                self,
                citation: str,
                *,
                link: CitedCaseLink | None = None,
                populate_research_cache: bool = True,
            ) -> None:
                self.opened.append(citation)
                self.links.append(link)
                self.populate_values.append(populate_research_cache)

            def _open_citation_lookup_link(
                self,
                link: CitedCaseLink,
                *,
                populate_research_cache: bool = True,
            ) -> None:
                OpenLawLensWindow._open_citation_lookup_link(  # type: ignore[arg-type]
                    self,
                    link,
                    populate_research_cache=populate_research_cache,
                )

        window = DummyWindow()
        link = CitedCaseLink(
            start_offset=0,
            end_offset=25,
            lookup_text="11 Cal.5th 614",
            case_name="In re Caden C.",
            full_text="In re Caden C. (2021) 11 Cal.5th 614",
        )

        OpenLawLensWindow._open_cited_case_link(window, link)  # type: ignore[arg-type]
        OpenLawLensWindow._open_agent_cited_case_link(window, link)  # type: ignore[arg-type]

        self.assertEqual(window.opened, ["11 Cal.5th 614", "11 Cal.5th 614"])
        self.assertEqual(window.populate_values, [True, True])
        self.assertEqual(window.links, [link, link])

        window._selected_agent_answer = {"answer_id": "saved"}
        OpenLawLensWindow._open_cited_case_link(window, link)  # type: ignore[arg-type]

        self.assertEqual(window.populate_values[-1], True)

    def test_agent_answer_external_url_links_strip_trailing_punctuation(self) -> None:
        links = OpenLawLensWindow._external_url_links(  # type: ignore[arg-type]
            "Slip: https://www4.courts.ca.gov/opinions/archive/A173218.PDF."
        )

        self.assertEqual(
            links,
            [
                (
                    6,
                    61,
                    "https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
                )
            ],
        )

    def test_lookup_clicked_routes_bare_case_number_to_case_number_lookup(self) -> None:
        class DummyEntry:
            def get_text(self) -> str:
                return "A173218"

        class DummyWindow:
            def __init__(self) -> None:
                self.citation_entry = DummyEntry()
                self.case_numbers: list[str] = []

            def _lookup_text_from_entry(self, text: str) -> str:
                return text

            def _start_case_number_lookup(self, case_number: str) -> None:
                self.case_numbers.append(case_number)

        window = DummyWindow()

        OpenLawLensWindow._on_lookup_clicked(window, object())  # type: ignore[arg-type]

        self.assertEqual(window.case_numbers, ["A173218"])

    def test_lookup_clicked_preserves_case_name_hint_after_citation_resolution(self) -> None:
        class DummyEntry:
            def get_text(self) -> str:
                return "A.H. v. Superior Court (2023) 89 Cal.App.5th 504"

        class DummyWindow:
            def __init__(self) -> None:
                self.citation_entry = DummyEntry()
                self.lookup: tuple[str, str] | None = None

            def _lookup_text_from_entry(self, _text: str) -> str:
                return "89 Cal.App.5th 504"

            def _start_lookup(self, citation: str, *, case_name_hint: str = "") -> None:
                self.lookup = (citation, case_name_hint)

        window = DummyWindow()

        OpenLawLensWindow._on_lookup_clicked(window, object())  # type: ignore[arg-type]

        self.assertEqual(
            window.lookup,
            ("89 Cal.App.5th 504", "A.H. v. Superior Court"),
        )

    def test_active_research_set_label_and_save_updates_loaded_set(self) -> None:
        class DummyLabel:
            def __init__(self) -> None:
                self.text = ""
                self.visible = False

            def set_text(self, text: str) -> None:
                self.text = text

            def set_visible(self, visible: bool) -> None:
                self.visible = visible

        class DummyCache:
            def list_case_entries(self) -> list[dict[str, object]]:
                return [{"cluster_id": "42"}]

            def list_statute_entries(self) -> list[dict[str, object]]:
                return []

            def list_rule_entries(self) -> list[dict[str, object]]:
                return []

            def list_agent_answer_entries(self) -> list[dict[str, object]]:
                return []

        class DummyLibrary:
            def __init__(self) -> None:
                self.calls: list[tuple[str, bool]] = []

            def save_research_set(
                self,
                name: str,
                cache: DummyCache,
                *,
                replace: bool = False,
            ) -> ResearchSet:
                self.calls.append((name, replace))
                return ResearchSet(
                    set_id=7,
                    name=name,
                    created_at="",
                    updated_at="",
                    last_accessed="",
                    item_count=1,
                    case_count=1,
                    statute_count=0,
                    rule_count=0,
                    agent_answer_count=0,
                    items=[],
                )

        class DummyClient:
            def __init__(self) -> None:
                self.cache = DummyCache()
                self.library = DummyLibrary()

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self._active_research_set_id: int | None = None
                self._active_research_set_name = ""
                self._research_set_label = DummyLabel()
                self.statuses: list[str] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _research_cache_authority_count(self) -> int:
                return OpenLawLensWindow._research_cache_authority_count(self)  # type: ignore[arg-type]

            def _save_research_set(self, name: str, *, replace: bool) -> None:
                OpenLawLensWindow._save_research_set(self, name, replace=replace)  # type: ignore[arg-type]

            def _set_active_research_set(self, research_set: ResearchSet | None) -> None:
                OpenLawLensWindow._set_active_research_set(self, research_set)  # type: ignore[arg-type]

        window = DummyWindow()
        research_set = ResearchSet(
            set_id=7,
            name="Dependency appeal",
            created_at="",
            updated_at="",
            last_accessed="",
            item_count=1,
            case_count=1,
            statute_count=0,
            rule_count=0,
            agent_answer_count=0,
            items=[],
        )

        OpenLawLensWindow._set_active_research_set(window, research_set)  # type: ignore[arg-type]
        OpenLawLensWindow._on_save_research_set(window, object(), None)  # type: ignore[arg-type]

        self.assertEqual(window._research_set_label.text, "Set: Dependency appeal")
        self.assertTrue(window._research_set_label.visible)
        self.assertEqual(window.client.library.calls, [("Dependency appeal", True)])
        self.assertIn("1 Research Cache item(s)", window.statuses[-1])

    def test_lookup_clusters_for_display_repairs_reporter_only_linked_case_name(self) -> None:
        window = OpenLawLensWindow.__new__(OpenLawLensWindow)
        link = CitedCaseLink(
            start_offset=0,
            end_offset=44,
            lookup_text="9 Cal.5th 989",
            case_name="Conservatorship of O.B.",
            full_text="Conservatorship of O.B. (2020) 9 Cal.5th 989",
        )
        clusters = [
            {
                "id": "external-ob",
                "case_name": "9 Cal.5th 989",
                "case_name_short": "9 Cal.5th 989",
                "case_name_full": "9 Cal.5th 989",
                "official_citation": "9 Cal.5th 989",
                "citations": [{"volume": "9", "reporter": "Cal.5th", "page": "989"}],
            }
        ]

        repaired = OpenLawLensWindow._lookup_clusters_for_display(  # type: ignore[arg-type]
            window,
            clusters,
            link,
        )

        self.assertEqual(repaired[0]["case_name"], "Conservatorship of O.B.")

    def test_default_import_case_name_uses_last_lookup_full_citation(self) -> None:
        class DummyEntry:
            def get_text(self) -> str:
                return ""

        window = OpenLawLensWindow.__new__(OpenLawLensWindow)
        window._selected_cluster = None
        window.citation_entry = DummyEntry()
        window._last_lookup_text = "Conservatorship of O.B. (2020) 9 Cal.5th 989"

        self.assertEqual(
            OpenLawLensWindow._default_import_case_name(window),  # type: ignore[arg-type]
            "Conservatorship of O.B.",
        )

    def test_open_authority_text_uses_first_detected_authority(self) -> None:
        class DummyEntry:
            def __init__(self) -> None:
                self.values: list[str] = []

            def set_text(self, text: str) -> None:
                self.values.append(text)

        class DummyWindow:
            def __init__(self) -> None:
                self.citation_entry = DummyEntry()
                self.opened_cases: list[str] = []
                self.opened_statutes: list[str] = []
                self.opened_rules: list[str] = []

            def _set_status(self, _text: str) -> None:
                pass

            def _lookup_text_from_entry(self, entry_text: str) -> str:
                return entry_text

            def _bare_statute_lookup_text(self, text: str) -> str:
                return OpenLawLensWindow._bare_statute_lookup_text(self, text)  # type: ignore[arg-type]

            def _external_lookup_text(self, lookup_text: str) -> str:
                return OpenLawLensWindow._external_lookup_text(self, lookup_text)  # type: ignore[arg-type]

            def _start_lookup(self, citation: str) -> None:
                self.opened_cases.append(citation)

            def _start_statute_lookup(self, citation: str) -> None:
                self.opened_statutes.append(citation)

            def _start_rule_lookup(self, citation: str) -> None:
                self.opened_rules.append(citation)

        window = DummyWindow()

        OpenLawLensWindow.open_authority_text(  # type: ignore[arg-type]
            window,
            "Background text. See Welf. & Inst. Code, § 300 and 13 Cal.4th 952.",
        )

        self.assertEqual(window.opened_statutes, ["Welf. & Inst. Code, § 300"])
        self.assertEqual(window.opened_cases, [])
        self.assertEqual(window.opened_rules, [])

    def test_open_authority_text_rejects_bare_number(self) -> None:
        class DummyEntry:
            def set_text(self, _text: str) -> None:
                pass

        class DummyWindow:
            def __init__(self) -> None:
                self.citation_entry = DummyEntry()
                self.opened_statutes: list[str] = []

            def _start_statute_lookup(self, citation: str) -> None:
                self.opened_statutes.append(citation)

            def _bare_statute_lookup_text(self, text: str) -> str:
                return OpenLawLensWindow._bare_statute_lookup_text(self, text)  # type: ignore[arg-type]

            def _set_status(self, _text: str) -> None:
                pass

        window = DummyWindow()

        with patch("open_law_lens.app.load_config", side_effect=AssertionError('No code preference may be consulted')):
            for text in ('300', 'section 300', '§ 300', 'section 300(b)(1)'):
                OpenLawLensWindow.open_authority_text(window, text)

        self.assertEqual(window.opened_statutes, [])

    def test_lookup_button_rejects_bare_sections_before_suggestion_resolution(self):
        window = SimpleNamespace(citation_entry=Mock(), _set_status=Mock(),
                                 _lookup_text_from_entry=Mock(), _start_lookup=Mock())
        for text in ('300', 'section 300', '§ 300'):
            window.citation_entry.get_text.return_value = text
            OpenLawLensWindow._on_lookup_clicked(window, None)
        window._lookup_text_from_entry.assert_not_called()
        window._start_lookup.assert_not_called()
        self.assertEqual(window._set_status.call_count, 3)

    def test_open_authority_text_ignores_retired_bare_number_preference(self) -> None:
        class DummyEntry:
            def set_text(self, _text: str) -> None:
                pass

        class DummyWindow:
            def __init__(self) -> None:
                self.citation_entry = DummyEntry()
                self.opened_statutes: list[str] = []

            def _start_statute_lookup(self, citation: str) -> None:
                self.opened_statutes.append(citation)

            def _bare_statute_lookup_text(self, text: str) -> str:
                return OpenLawLensWindow._bare_statute_lookup_text(self, text)  # type: ignore[arg-type]

            def _set_status(self, _text: str) -> None:
                pass

        window = DummyWindow()

        with patch(
            "open_law_lens.app.load_config",
            return_value=AppConfig(default_bare_statute_law_code="FAM"),
        ):
            OpenLawLensWindow.open_authority_text(window, "7822")  # type: ignore[arg-type]

        self.assertEqual(window.opened_statutes, [])

    def test_selected_agent_statutes_and_rules_use_cached_text(self) -> None:
        class DummyClient:
            def __init__(self, cache: JsonCache) -> None:
                self.cache = cache

            def cached_statutes(self) -> list[dict[str, object]]:
                return [
                    statute
                    for entry in self.cache.list_statute_entries()
                    if (statute := self.cache.read_cached_statute(str(entry.get("statute_id") or ""))) is not None
                ]

            def cached_rules(self) -> list[dict[str, object]]:
                return [
                    rule
                    for entry in self.cache.list_rule_entries()
                    if (rule := self.cache.read_cached_rule(str(entry.get("rule_id") or ""))) is not None
                ]

        class DummyWindow:
            def __init__(self, cache: JsonCache) -> None:
                self.client = DummyClient(cache)

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.upsert_statute(
                {
                    "statute_id": "WIC:300",
                    "title": "Welfare and Institutions Code section 300",
                    "citation": "Welf. & Inst. Code, § 300",
                    "text": "stale statute text",
                }
            )
            cache.set_statute_agent_selected("WIC:300", True)
            cache.upsert_rule(
                {
                    "rule_id": "CRC:8.11",
                    "title": "California Rules of Court, rule 8.11",
                    "citation": "Cal. Rules of Court, rule 8.11",
                    "text": "stale rule text",
                }
            )
            cache.set_rule_agent_selected("CRC:8.11", True)
            window = DummyWindow(cache)

            statutes = OpenLawLensWindow._selected_agent_statutes(window)  # type: ignore[arg-type]
            rules = OpenLawLensWindow._selected_agent_rules(window)  # type: ignore[arg-type]

        self.assertEqual(statutes[0]["citation"], "Welf. & Inst. Code, § 300")
        self.assertEqual(statutes[0]["text"], "stale statute text")
        self.assertEqual(rules[0]["citation"], "Cal. Rules of Court, rule 8.11")
        self.assertEqual(rules[0]["text"], "stale rule text")

    def test_selected_agent_answers_use_saved_answer_text(self) -> None:
        class DummyClient:
            def __init__(self, cache: JsonCache) -> None:
                self.cache = cache

        class DummyWindow:
            def __init__(self, cache: JsonCache) -> None:
                self.client = DummyClient(cache)

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            answer_id = cache.save_agent_answer(
                "The removal issue is strong.",
                mode="appeal",
            )
            cache.set_agent_answer_selected(answer_id, True)
            window = DummyWindow(cache)

            answers = OpenLawLensWindow._selected_agent_answers(window)  # type: ignore[arg-type]

        self.assertEqual(answers[0]["answer_id"], answer_id)
        self.assertEqual(answers[0]["text"], "The removal issue is strong.")

    def test_save_agent_answer_click_writes_to_research_cache_only(self) -> None:
        class DummyClient:
            def __init__(self, cache: JsonCache) -> None:
                self.cache = cache

            def cached_clusters(self) -> list[dict[str, object]]:
                raise AssertionError("save should preserve visible cases, not reload cache")

            def cached_statutes(self) -> list[dict[str, object]]:
                raise AssertionError("save should preserve visible statutes, not reload cache")

            def cached_rules(self) -> list[dict[str, object]]:
                raise AssertionError("save should preserve visible rules, not reload cache")

        class DummyWindow:
            def __init__(self, cache: JsonCache) -> None:
                self.client = DummyClient(cache)
                self._agent_last_answer_text = (
                    "See `In re Caden C. (2021) 11 Cal.5th 614`, "
                    "`Welf. & Inst. Code, section 300`, and "
                    "`Cal. Rules of Court, rule 8.204`."
                )
                self._agent_mode = "appeal"
                self._agent_answer_eligible = True
                self._agent_session_log_path = Path('/synthetic/session.jsonl')
                self._agent_answer_snapshot = object()
                self._agent_snapshot_cache = SimpleNamespace(is_current=lambda *_args: True)
                self._clusters = [{"id": "visible-case"}]
                self._statutes = [{"statute_id": "VISIBLE:300"}]
                self._rules = [{"rule_id": "VISIBLE:8.204"}]
                self.sidebar_args: tuple[object, ...] = ()
                self.sidebar_kwargs: dict[str, object] = {}
                self.statuses: list[str] = []

            def _set_sidebar_authorities(self, *args: object, **kwargs: object) -> None:
                self.sidebar_args = args
                self.sidebar_kwargs = kwargs

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.upsert_cluster({"id": "background-case", "case_name": "Background Case"})
            cache.upsert_statute(
                {
                    "statute_id": "BACKGROUND:7612",
                    "title": "Background statute",
                    "citation": "Fam. Code, § 7612",
                    "text": "Background statute text.",
                }
            )
            cache.upsert_rule(
                {
                    "rule_id": "BACKGROUND:8.204",
                    "title": "Background rule",
                    "citation": "Cal. Rules of Court, rule 8.204",
                    "text": "Background rule text.",
                }
            )
            window = DummyWindow(cache)

            OpenLawLensWindow._on_save_agent_answer_clicked(window, object())  # type: ignore[arg-type]

            entries = cache.list_agent_answer_entries()
            saved = cache.read_agent_answer(entries[0]["answer_id"])

        self.assertEqual(len(entries), 1)
        self.assertEqual(window.sidebar_args[0], [{"id": "visible-case"}])
        self.assertEqual(window.sidebar_args[1], [{"statute_id": "VISIBLE:300"}])
        self.assertEqual(window.sidebar_args[2], [{"rule_id": "VISIBLE:8.204"}])
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertNotIn("`In re Caden", saved["text"])
        self.assertNotIn("`Welf.", saved["text"])
        self.assertNotIn("`Cal. Rules", saved["text"])
        self.assertEqual(window.sidebar_kwargs["select_agent_answer_id"], entries[0]["answer_id"])
        self.assertEqual(window.statuses[-1], "Saved agent answer to Research Cache. Library preserved.")

    def test_open_agent_answer_uses_reader_text_formatting_path(self) -> None:
        class DummyClient:
            def __init__(self, cache: JsonCache) -> None:
                self.cache = cache

        class DummyWindow:
            def __init__(self, cache: JsonCache) -> None:
                self.client = DummyClient(cache)
                self._selected_cluster = {"id": "old"}
                self._selected_statute = {"statute_id": "old"}
                self._selected_rule = {"rule_id": "old"}
                self._selected_agent_answer: dict[str, object] | None = None
                self._reader_has_official_pagination = True
                self._reader_page_markers = [object()]
                self.headers: list[tuple[str, str]] = []
                self.reader_texts: list[str] = []
                self.reader_markdown_flags: list[bool] = []
                self.statuses: list[str] = []
                self.busy = True

            def _set_reader_busy(self, busy: bool, _message: str = "") -> None:
                self.busy = busy

            def _set_reader_header(
                self,
                text: str,
                _citation: object = None,
                _cluster: object = None,
                subtitle: str = "",
            ) -> None:
                self.headers.append((text, subtitle))

            def _set_reader_text(
                self,
                text: str,
                *_args: object,
                apply_markdown: bool = False,
            ) -> bool:
                self.reader_texts.append(text)
                self.reader_markdown_flags.append(apply_markdown)
                return False

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            answer_id = cache.save_agent_answer(
                "See In re Caden C. (2021) 11 Cal.5th 614 and Welf. & Inst. Code, § 300.",
                mode="appeal",
                title="Saved issue",
                subtitle="Likely reversible error",
            )
            window = DummyWindow(cache)

            OpenLawLensWindow._open_agent_answer(  # type: ignore[arg-type]
                window,
                {"answer_id": answer_id, "title": "Saved issue"},
            )

        self.assertIsNone(window._selected_cluster)
        self.assertIsNone(window._selected_statute)
        self.assertIsNone(window._selected_rule)
        self.assertEqual(window.headers, [("Saved issue", "Likely reversible error")])
        self.assertEqual(
            window.reader_texts,
            ["See In re Caden C. (2021) 11 Cal.5th 614 and Welf. & Inst. Code, § 300."],
        )
        self.assertEqual(window.reader_markdown_flags, [True])
        self.assertEqual(window.statuses[-1], "Loaded saved answer: Saved issue")

    def test_reader_markdown_spans_apply_bold_to_saved_answer_text(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()

            def _render_inline_markdown(
                self,
                text: str,
                base_offset: int,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_inline_markdown(  # type: ignore[arg-type]
                    self,
                    text,
                    base_offset,
                )

        window = DummyWindow()
        rendered, spans, _offset_map = OpenLawLensWindow._render_markdown_text(  # type: ignore[arg-type]
            window,
            "- **Claim preclusion**: bars relitigation.",
        )
        window.reader_buffer.set_text(rendered)

        OpenLawLensWindow._apply_reader_markdown_spans(window, spans)  # type: ignore[arg-type]

        self.assertEqual(rendered, "- Claim preclusion: bars relitigation.")
        iter_ = window.reader_buffer.get_iter_at_offset(rendered.index("Claim"))
        tag_names = {tag.props.name for tag in iter_.get_tags()}
        self.assertIn("reader-md-bold", tag_names)

    def test_reader_markdown_spans_style_headings_and_blockquotes(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()

            def _render_inline_markdown(
                self,
                text: str,
                base_offset: int,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_inline_markdown(  # type: ignore[arg-type]
                    self,
                    text,
                    base_offset,
                )

        window = DummyWindow()
        rendered, spans, _offset_map = OpenLawLensWindow._render_markdown_text(  # type: ignore[arg-type]
            window,
            "# Suggested Arguments\n\n> Important limit.\n\n## Record Notes\n\n#### Custody Sub-Issue\n\n- **Claim preclusion**: bars relitigation.\n####No space stays plain",
        )
        window.reader_buffer.set_text(rendered)

        OpenLawLensWindow._apply_reader_markdown_spans(window, spans)  # type: ignore[arg-type]

        self.assertNotIn("#### ", rendered)
        self.assertIn("Custody Sub-Issue", rendered)
        self.assertIn("####No space stays plain", rendered)
        heading_tags = {
            tag.props.name
            for tag in window.reader_buffer.get_iter_at_offset(1).get_tags()
        }
        quote_offset = rendered.index("Important")
        quote_tags = {
            tag.props.name
            for tag in window.reader_buffer.get_iter_at_offset(quote_offset).get_tags()
        }
        second_heading_offset = rendered.index("Record Notes")
        second_heading_tags = {
            tag.props.name
            for tag in window.reader_buffer.get_iter_at_offset(
                second_heading_offset
            ).get_tags()
        }
        fourth_heading_offset = rendered.index("Custody Sub-Issue")
        fourth_heading_tags = {
            tag.props.name
            for tag in window.reader_buffer.get_iter_at_offset(
                fourth_heading_offset
            ).get_tags()
        }
        body_bold_offset = rendered.index("Claim preclusion")
        body_bold_tags = {
            tag.props.name
            for tag in window.reader_buffer.get_iter_at_offset(
                body_bold_offset
            ).get_tags()
        }
        self.assertIn("reader-md-h1", heading_tags)
        self.assertIn("reader-md-blockquote", quote_tags)
        self.assertIn("reader-md-h2", second_heading_tags)
        self.assertIn("reader-md-h4", fourth_heading_tags)
        self.assertIn("reader-md-bold", body_bold_tags)

    def test_agent_markdown_spans_style_level4_heading_below_level3(self) -> None:
        class DummyWindow:
            def _render_markdown_text(
                self,
                text: str,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_markdown_text(  # type: ignore[arg-type]
                    self,
                    text,
                )

            def _render_inline_markdown(
                self,
                text: str,
                base_offset: int,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_inline_markdown(  # type: ignore[arg-type]
                    self,
                    text,
                    base_offset,
                )

        window = DummyWindow()
        rendered, spans, _offset_map = window._render_markdown_text(
            "### Record Notes\n\n#### Custody Sub-Issue\n"
        )
        buffer = Gtk.TextBuffer()
        buffer.set_text(rendered)

        OpenLawLensWindow._apply_agent_markdown_spans(window, buffer, spans)  # type: ignore[arg-type]

        self.assertNotIn("####", rendered)
        self.assertIn("Custody Sub-Issue", rendered)
        h3_offset = rendered.index("Record Notes")
        h4_offset = rendered.index("Custody Sub-Issue")
        h3_tags = {
            tag.props.name: tag
            for tag in buffer.get_iter_at_offset(h3_offset).get_tags()
        }
        h4_tags = {
            tag.props.name: tag
            for tag in buffer.get_iter_at_offset(h4_offset).get_tags()
        }
        self.assertIn("md-h3", h3_tags)
        self.assertIn("md-h4", h4_tags)
        self.assertLess(
            float(h4_tags["md-h4"].props.scale),
            float(h3_tags["md-h3"].props.scale),
        )

    def test_markdown_reader_links_use_rendered_authority_text(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.reader_buffer = Gtk.TextBuffer()
                self.page_marker_tag = self.reader_buffer.create_tag("page-marker-test")
                self._reader_pagination_mode = "none"
                self._pending_quote_target = None
                self.link_text = ""

            def _render_markdown_text(
                self,
                text: str,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_markdown_text(  # type: ignore[arg-type]
                    self,
                    text,
                )

            def _render_inline_markdown(
                self,
                text: str,
                base_offset: int,
            ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
                return OpenLawLensWindow._render_inline_markdown(  # type: ignore[arg-type]
                    self,
                    text,
                    base_offset,
                )

            def _set_reader_busy(self, _busy: bool) -> None:
                pass

            def _close_reader_find(self, *, clear_entry: bool) -> None:
                pass

            def _update_reader_clipboard_button(self) -> None:
                pass

            def _apply_reader_markdown_spans(self, _spans: object) -> None:
                pass

            def _apply_reader_citation_italics(self, _text: str) -> None:
                pass

            def _apply_reader_citation_links(self, text: str) -> None:
                self.link_text = text

            def _apply_reader_prior_brief_links(
                self,
                _text: str,
                _spans: object,
            ) -> None:
                pass

        window = DummyWindow()
        markdown = (
            "# Authorities\n\n**In re Caden C. (2021) 11 Cal.5th 614**, "
            "**Welf. & Inst. Code, section 300**, and "
            "**Cal. Rules of Court, rule 8.104**."
        )

        import time
        window._clear_reader_citation_links = lambda: None
        def prepared(_generation, rendered, links, _index):
            window.link_text = rendered
            self.assertEqual(len(links), 3)
            return False
        window._apply_shared_reader_link_chunk = prepared
        OpenLawLensWindow._set_reader_text(  # type: ignore[arg-type]
            window,
            markdown,
            apply_markdown=True,
        )
        deadline = time.monotonic() + 3
        while not window.link_text and time.monotonic() < deadline:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)

        self.assertNotIn("**", window.link_text)
        self.assertIn("In re Caden C. (2021) 11 Cal.5th 614", window.link_text)
        self.assertIn("Welf. & Inst. Code, section 300", window.link_text)
        self.assertIn("Cal. Rules of Court, rule 8.104", window.link_text)

    def test_apply_statute_lookup_opens_fetched_result_without_sidebar_relookup(self) -> None:
        class DummyCache:
            def upsert_statute(self, statute: dict[str, object]) -> str:
                return str(statute["statute_id"])

        class DummyClient:
            last_lookup_source = "LegInfo"
            cache = DummyCache()

            def cached_clusters(self) -> list[dict[str, object]]:
                return []

            def cached_statutes(self) -> list[dict[str, object]]:
                return []

            def cached_rules(self) -> list[dict[str, object]]:
                return []

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self.sidebar_kwargs: dict[str, object] = {}
                self.opened: list[dict[str, object]] = []
                self.statuses: list[str] = []
                self.refreshes = 0

            def _set_sidebar_authorities(self, *args: object, **kwargs: object) -> None:
                self.sidebar_kwargs = kwargs

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                self.refreshes += int(force)

            def _open_statute_in_reader(self, statute: dict[str, object]) -> None:
                self.opened.append(statute)

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        statute = {
            "statute_id": "WIC:300",
            "citation": "Welf. & Inst. Code, § 300",
            "text": "300. A child comes within jurisdiction.",
        }
        window = DummyWindow()

        result = OpenLawLensWindow._apply_statute_lookup_result(window, statute)  # type: ignore[arg-type]

        self.assertFalse(result)
        self.assertTrue(window.sidebar_kwargs["suppress_selection_lookup"])
        self.assertEqual(window.opened, [statute])
        self.assertEqual(window.refreshes, 1)
        self.assertEqual(window.statuses[-1], "LegInfo: opened Welf. & Inst. Code, § 300.")

    def test_apply_rule_lookup_opens_fetched_result_without_sidebar_relookup(self) -> None:
        class DummyCache:
            def upsert_rule(self, rule: dict[str, object]) -> str:
                return str(rule["rule_id"])

        class DummyClient:
            last_lookup_source = "California Courts"
            cache = DummyCache()

            def cached_clusters(self) -> list[dict[str, object]]:
                return []

            def cached_statutes(self) -> list[dict[str, object]]:
                return []

            def cached_rules(self) -> list[dict[str, object]]:
                return []

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self.sidebar_kwargs: dict[str, object] = {}
                self.opened: list[dict[str, object]] = []
                self.statuses: list[str] = []
                self.refreshes = 0

            def _set_sidebar_authorities(self, *args: object, **kwargs: object) -> None:
                self.sidebar_kwargs = kwargs

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                self.refreshes += int(force)

            def _open_rule_in_reader(self, rule: dict[str, object]) -> None:
                self.opened.append(rule)

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

        rule = {
            "rule_id": "CRC:8.11",
            "citation": "Cal. Rules of Court, rule 8.11",
            "text": "Rule 8.11. Scope.",
        }
        window = DummyWindow()

        result = OpenLawLensWindow._apply_rule_lookup_result(window, rule)  # type: ignore[arg-type]

        self.assertFalse(result)
        self.assertTrue(window.sidebar_kwargs["suppress_selection_lookup"])
        self.assertEqual(window.opened, [rule])
        self.assertEqual(window.refreshes, 1)
        self.assertEqual(window.statuses[-1], "California Courts: opened Cal. Rules of Court, rule 8.11.")

    def test_stale_statute_and_rule_results_do_not_populate_new_research_set(self) -> None:
        class DummyClient:
            def __init__(self, cache: JsonCache) -> None:
                self.cache = cache

        class DummyWindow:
            def __init__(self, cache: JsonCache) -> None:
                self.client = DummyClient(cache)
                self._research_cache_generation = 2

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir) / "cache")
            window = DummyWindow(cache)

            statute_result = OpenLawLensWindow._apply_statute_lookup_result(  # type: ignore[arg-type]
                window,
                {"statute_id": "WIC:300", "citation": "Welf. & Inst. Code, § 300"},
                1,
            )
            rule_result = OpenLawLensWindow._apply_rule_lookup_result(  # type: ignore[arg-type]
                window,
                {"rule_id": "CRC:8.11", "citation": "Cal. Rules of Court, rule 8.11"},
                1,
            )

            self.assertFalse(statute_result)
            self.assertFalse(rule_result)
            self.assertEqual(cache.list_statute_entries(), [])
            self.assertEqual(cache.list_rule_entries(), [])

    def test_stale_browser_recovery_does_not_write_after_set_change(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._browser_recovery_running = True
                self._find_paginated_manual_retry = True
                self._browser_recovery_transient_notice = False
                self._browser_recovery_cache_generation = 1
                self._browser_recovery_query = "117 Cal.App.5th 379"
                self._browser_recovery_cluster_id = ""
                self._reader_display_cluster = None
                self._selected_cluster = None
                self._research_cache_generation = 2
                self._browser_recovery_cancel_requested = False
                self.refreshed: list[object] = []

            def _update_find_paginated_copy_button(self) -> None:
                pass

            def _set_browser_recovery_cancel_visible(self, _visible: bool) -> None:
                pass

            def _set_reader_busy(self, _busy: bool, _message: str = "") -> None:
                pass

            def _refresh_after_scholar_import(self, imported: object) -> None:
                self.refreshed.append(imported)

        window = DummyWindow()
        imported = ScholarClipboardImport(
            "In re C.L.",
            "116 Cal.App.5th 53",
            "42",
            "1",
            3,
            True,
            "",
        )
        service = ScholarRecoveryServiceResult(
            outcome="imported",
            recovery=ScholarRecoveryOutcome(1, "copied", "117 Cal.App.5th 379", "https://scholar.google.com/scholar_case?case=1", ""),
            imported=imported,
        )

        result = OpenLawLensWindow._finish_browser_recovery(  # type: ignore[arg-type]
            window,
            service,
        )

        self.assertFalse(result)
        self.assertEqual(window.refreshed, [])

    def test_cached_statute_row_opens_cache_without_background_refresh(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._pending_auto_scholar_cluster_id = "old"
                self._pending_auto_scholar_query = "old"
                self._last_lookup_text = ""
                self.hidden = False
                self.opened: list[dict[str, object]] = []

            def _hide_case_completion(self) -> None:
                self.hidden = True

            def _open_statute_in_reader(self, statute: dict[str, object]) -> None:
                self.opened.append(statute)

        statute = {
            "statute_id": "WIC:300",
            "citation": "Welf. & Inst. Code, § 300",
            "text": "cached text",
        }
        window = DummyWindow()

        with patch("open_law_lens.app.threading.Thread") as thread_cls:
            OpenLawLensWindow._open_cached_statute(window, statute)  # type: ignore[arg-type]

        self.assertEqual(window.opened, [statute])
        self.assertEqual(window._last_lookup_text, "Welf. & Inst. Code, § 300")
        self.assertEqual(window._pending_auto_scholar_cluster_id, "")
        self.assertEqual(window._pending_auto_scholar_query, "")
        self.assertTrue(window.hidden)
        thread_cls.assert_not_called()

    def test_cached_rule_row_opens_cache_without_background_refresh(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._pending_auto_scholar_cluster_id = "old"
                self._pending_auto_scholar_query = "old"
                self._last_lookup_text = ""
                self.hidden = False
                self.opened: list[dict[str, object]] = []

            def _hide_case_completion(self) -> None:
                self.hidden = True

            def _open_rule_in_reader(self, rule: dict[str, object]) -> None:
                self.opened.append(rule)

        rule = {
            "rule_id": "CRC:8.11",
            "citation": "Cal. Rules of Court, rule 8.11",
            "text": "cached text",
        }
        window = DummyWindow()

        with patch("open_law_lens.app.threading.Thread") as thread_cls:
            OpenLawLensWindow._open_cached_rule(window, rule)  # type: ignore[arg-type]

        self.assertEqual(window.opened, [rule])
        self.assertEqual(window._last_lookup_text, "Cal. Rules of Court, rule 8.11")
        self.assertEqual(window._pending_auto_scholar_cluster_id, "")
        self.assertEqual(window._pending_auto_scholar_query, "")
        self.assertTrue(window.hidden)
        thread_cls.assert_not_called()

    def test_stale_lookup_result_after_clear_does_not_repopulate_research_cache(self) -> None:
        class DummyList:
            def get_selected_row(self) -> object:
                return object()

            def get_row_at_index(self, _index: int) -> None:
                return None

            def select_row(self, _row: object) -> None:
                pass

        class DummyWindow:
            def __init__(self, client: CourtListenerClient) -> None:
                self.client = client
                self.case_list = DummyList()
                self._research_cache_generation = 1
                self._pending_auto_scholar_cluster_id = ""
                self._pending_auto_scholar_query = ""
                self.sidebar_snapshots: list[list[str]] = []
                self.statuses: list[str] = []
                self.refreshes = 0

            def _set_sidebar_clusters(self, clusters: list[dict[str, object]], **_kwargs: object) -> None:
                self.sidebar_snapshots.append([str(cluster.get("case_name") or "") for cluster in clusters])

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                self.refreshes += int(force)

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir) / "cache")
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            client = CourtListenerClient(cache=cache, library=library)
            window = DummyWindow(client)
            stale_clusters = [
                {
                    "id": 1,
                    "case_name": "Old One",
                    "citations": [{"volume": "1", "reporter": "Cal.App.5th", "page": "1"}],
                },
                {
                    "id": 2,
                    "case_name": "Old Two",
                    "citations": [{"volume": "2", "reporter": "Cal.App.5th", "page": "2"}],
                },
            ]

            OpenLawLensWindow._apply_lookup_result(  # type: ignore[arg-type]
                window,
                [{"status": 200, "clusters": stale_clusters}],
                stale_clusters,
                "stale",
                "old lookup",
                0,
            )

            self.assertEqual(cache.list_case_entries(), [])
            self.assertEqual(window.sidebar_snapshots, [])

            current_cluster = {
                "id": 99,
                "case_name": "New Case",
                "citations": [{"volume": "99", "reporter": "Cal.App.5th", "page": "1"}],
            }
            OpenLawLensWindow._apply_lookup_result(  # type: ignore[arg-type]
                window,
                [{"status": 200, "clusters": [current_cluster]}],
                [current_cluster],
                "current",
                "new lookup",
                1,
            )

            self.assertEqual(
                [(entry["cluster_id"], entry["title"]) for entry in cache.list_case_entries()],
                [("99", "New Case")],
            )
            self.assertEqual(window.sidebar_snapshots[-1], ["New Case"])

    def test_lookup_result_can_open_case_without_research_cache_population(self) -> None:
        class ImmediateThread:
            def __init__(self, *, target: object, args: tuple[object, ...], daemon: bool = False) -> None:
                self.target = target
                self.args = args
                self.daemon = daemon

            def start(self) -> None:
                self.target(*self.args)  # type: ignore[misc]

        class DummyWindow:
            def __init__(self, client: CourtListenerClient) -> None:
                self.client = client
                self._research_cache_generation = 1
                self._pending_auto_scholar_cluster_id = "old"
                self._pending_auto_scholar_query = "old"
                self.loaded_clusters: list[dict[str, object]] = []
                self.worker_args: list[tuple[dict[str, object], int, int]] = []
                self.sidebar_snapshots: list[list[str]] = []
                self.statuses: list[str] = []

            def _begin_case_load(self, cluster: dict[str, object]) -> int:
                self.loaded_clusters.append(cluster)
                return 7

            def _case_worker(
                self,
                cluster: dict[str, object],
                generation: int,
                cache_generation: int,
            ) -> None:
                self.worker_args.append((cluster, generation, cache_generation))

            def _set_sidebar_clusters(self, clusters: list[dict[str, object]], **_kwargs: object) -> None:
                self.sidebar_snapshots.append([str(cluster.get("case_name") or "") for cluster in clusters])

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                pass

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir) / "cache")
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            client = CourtListenerClient(cache=cache, library=library)
            window = DummyWindow(client)
            cluster = {
                "id": 99,
                "case_name": "New Case",
                "citations": [{"volume": "99", "reporter": "Cal.App.5th", "page": "1"}],
            }

            with patch("open_law_lens.app.threading.Thread", ImmediateThread):
                OpenLawLensWindow._apply_lookup_result(  # type: ignore[arg-type]
                    window,
                    [{"status": 200, "clusters": [cluster]}],
                    [cluster],
                    "current",
                    "new lookup",
                    1,
                    False,
                )

        self.assertEqual(cache.list_case_entries(), [])
        self.assertEqual(window.sidebar_snapshots, [])
        self.assertEqual(window.loaded_clusters, [cluster])
        self.assertEqual(window.worker_args, [(cluster, 7, -1)])
        self.assertEqual(window._pending_auto_scholar_cluster_id, "")
        self.assertEqual(window._pending_auto_scholar_query, "")

    def test_clicked_link_no_match_scholar_fallback_uses_reporter_citation(self) -> None:
        class DummyBuffer:
            def __init__(self) -> None:
                self.values: list[str] = []

            def set_text(self, value: str) -> None:
                self.values.append(value)

        class DummyWindow:
            def __init__(self) -> None:
                self.client = self
                self._research_cache_generation = 0
                self._pending_auto_scholar_cluster_id = "old"
                self._pending_auto_scholar_query = "old"
                self.reader_buffer = DummyBuffer()
                self.sidebar_snapshots: list[list[str]] = []
                self.statuses: list[str] = []
                self.busy_messages: list[str] = []
                self.recovery_calls: list[tuple[str, dict[str, object]]] = []

            def cached_clusters(self) -> list[dict[str, object]]:
                return []

            def _set_reader_header(self, _text: str) -> None:
                pass

            def _set_reader_busy(self, _busy: bool, message: str = "") -> None:
                self.busy_messages.append(message)

            def _set_sidebar_clusters(self, clusters: list[dict[str, object]], **_kwargs: object) -> None:
                self.sidebar_snapshots.append([str(cluster.get("case_name") or "") for cluster in clusters])

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                pass

            def _start_browser_recovery(
                self,
                query: str,
                **kwargs: object,
            ) -> None:
                self.recovery_calls.append((query, kwargs))

        window = DummyWindow()

        OpenLawLensWindow._apply_lookup_result(  # type: ignore[arg-type]
            window,
            [{"status": 404, "clusters": []}],
            [],
            "CourtListener API: no matches, status 404 (not found)",
            "In re C.L. (2025) 116 Cal.App.5th 53",
            0,
            True,
            "116 Cal.App.5th 53",
        )

        self.assertEqual(
            window.recovery_calls,
            [
                (
                    "116 Cal.App.5th 53",
                    {
                        "expected_citation": "116 Cal.App.5th 53",
                        "cluster_id": "",
                        "case_name": "",
                        "filing_year": "",
                        "transient_notice": True,
                        "can_view_current": False,
                        "cache_generation": 0,
                    },
                )
            ],
        )
        self.assertEqual(window._pending_auto_scholar_cluster_id, "")
        self.assertEqual(window._pending_auto_scholar_query, "")

    def test_lookup_worker_prefers_quality_resolved_duplicate_before_display(self) -> None:
        older = {
            "id": 2282485,
            "case_name": "In Re Janet T.",
            "citations": [
                {"volume": "93", "reporter": "Cal.App.4th", "page": "377"}
            ],
        }
        preferred = {
            "id": 5808769,
            "case_name": (
                "Los Angeles County Department of Children & Family Services v. Tricia T."
            ),
            "case_name_full": "In re JANET T., Persons Coming Under the Juvenile Court Law.",
            "citations": [
                {"volume": "93", "reporter": "Cal.App.4th", "page": "377"}
            ],
        }

        class DummyClient:
            last_lookup_source = "CourtListener API"

            def __init__(self) -> None:
                self.preferred_inputs: list[list[dict[str, object]]] = []

            def lookup_citation(
                self,
                _citation: str,
                **_kwargs: object,
            ) -> list[dict[str, object]]:
                return [{"status": 300, "clusters": [older, preferred]}]

            def clusters_from_lookup(
                self,
                _result: list[dict[str, object]],
            ) -> list[dict[str, object]]:
                return [older, preferred]

            def preferred_lookup_clusters(
                self,
                clusters: list[dict[str, object]],
            ) -> list[dict[str, object]]:
                self.preferred_inputs.append(clusters)
                return [preferred]

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()

            def _lookup_clusters_for_display(
                self,
                clusters: list[dict[str, object]],
                _link: CitedCaseLink | None,
            ) -> list[dict[str, object]]:
                return clusters

            def _lookup_status_text(self, *_args: object) -> str:
                return "CourtListener API: 2 matches, 1 shown, status 300"

            def _lookup_context_text(
                self,
                citation: str,
                _link: CitedCaseLink | None,
            ) -> str:
                return citation

            def _scholar_lookup_query(
                self,
                citation: str,
                _link: CitedCaseLink | None,
            ) -> str:
                return citation

        window = DummyWindow()

        payload = OpenLawLensWindow._lookup_worker_result(  # type: ignore[arg-type]
            window,
            "93 Cal.App.4th 377",
        )

        self.assertEqual(payload[0], "success")
        self.assertEqual(payload[2], [preferred])
        self.assertEqual(window.client.preferred_inputs, [[older, preferred]])

    def test_clicked_link_cluster_match_sets_clean_pending_scholar_query(self) -> None:
        class DummyList:
            def get_selected_row(self) -> object:
                return object()

            def get_row_at_index(self, _index: int) -> None:
                return None

            def select_row(self, _row: object) -> None:
                pass

        class DummyCache:
            def __init__(self) -> None:
                self.clusters: list[dict[str, object]] = []

            def upsert_cluster(self, cluster: dict[str, object]) -> str:
                self.clusters.append(cluster)
                return str(cluster.get("id") or "")

        class DummyClient:
            def __init__(self) -> None:
                self.cache = DummyCache()

            def cached_clusters(self) -> list[dict[str, object]]:
                return self.cache.clusters

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self.case_list = DummyList()
                self._research_cache_generation = 0
                self._pending_auto_scholar_cluster_id = ""
                self._pending_auto_scholar_query = ""
                self.sidebar_snapshots: list[list[str]] = []
                self.statuses: list[str] = []

            def _set_sidebar_clusters(self, clusters: list[dict[str, object]], **_kwargs: object) -> None:
                self.sidebar_snapshots.append([str(cluster.get("case_name") or "") for cluster in clusters])

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                pass

        window = DummyWindow()
        cluster = {
            "id": "42",
            "case_name": "In re C.L.",
            "citations": [{"volume": "116", "reporter": "Cal.App.5th", "page": "53"}],
        }

        OpenLawLensWindow._apply_lookup_result(  # type: ignore[arg-type]
            window,
            [{"status": 200, "clusters": [cluster]}],
            [cluster],
            "CourtListener API: 1 match, status 200 (exact match)",
            "In re C.L. (2025) 116 Cal.App.5th 53",
            0,
            True,
            "116 Cal.App.5th 53",
        )

        self.assertEqual(window._pending_auto_scholar_cluster_id, "42")
        self.assertEqual(window._pending_auto_scholar_query, "116 Cal.App.5th 53")

    def test_current_linked_lookup_adds_only_displayed_case_to_empty_research_cache(self) -> None:
        class DummyList:
            def get_selected_row(self) -> object:
                return object()

            def get_row_at_index(self, _index: int) -> None:
                return None

            def select_row(self, _row: object) -> None:
                pass

        class DummyWindow:
            def __init__(self, client: CourtListenerClient) -> None:
                self.client = client
                self.case_list = DummyList()
                self._research_cache_generation = 0
                self._pending_auto_scholar_cluster_id = ""
                self._pending_auto_scholar_query = ""
                self.sidebar_snapshots: list[list[str]] = []
                self.statuses: list[str] = []
                self.refreshes = 0

            def _set_sidebar_clusters(self, clusters: list[dict[str, object]], **_kwargs: object) -> None:
                self.sidebar_snapshots.append([str(cluster.get("case_name") or "") for cluster in clusters])

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
                self.refreshes += int(force)

        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir) / "cache")
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            client = CourtListenerClient(cache=cache, library=library)
            window = DummyWindow(client)
            clicked_cluster = {
                "id": "external-1ae35d9d1a375146",
                "case_name": "In re M.V.",
                "citations": [{"volume": "78", "reporter": "Cal.App.5th", "page": "944"}],
            }

            OpenLawLensWindow._apply_lookup_result(  # type: ignore[arg-type]
                window,
                [{"status": 200, "clusters": [clicked_cluster]}],
                [clicked_cluster],
                "Library: 1 match, status 200 (exact match)",
                "In re M.V. (2022) 78 Cal.App.5th 944",
                0,
            )

            self.assertEqual(len(cache.list_case_entries()), 1)
            self.assertEqual(cache.list_case_entries()[0]["title"], "In re M.V.")
            self.assertEqual(window.sidebar_snapshots[-1], ["In re M.V."])

    def test_external_case_open_does_not_sync_load_suggestions(self) -> None:
        class DummyEntry:
            def set_text(self, _text: str) -> None:
                pass

        class DummyWindow:
            def __init__(self) -> None:
                self.citation_entry = DummyEntry()
                self._case_suggestions_loaded = False
                self.async_refreshes = 0
                self.opened_cases: list[str] = []
                self.case_name_hints: list[str] = []

            def _set_status(self, _text: str) -> None:
                pass

            def _bare_statute_lookup_text(self, text: str) -> str:
                return OpenLawLensWindow._bare_statute_lookup_text(self, text)  # type: ignore[arg-type]

            def _external_lookup_text(self, lookup_text: str) -> str:
                return OpenLawLensWindow._external_lookup_text(self, lookup_text)  # type: ignore[arg-type]

            def _refresh_case_suggestion_index_async(self) -> None:
                self.async_refreshes += 1

            def _lookup_text_from_entry(self, _entry_text: str) -> str:
                raise AssertionError("external case open should not synchronously load suggestions")

            def _start_lookup(self, citation: str, *, case_name_hint: str = "") -> None:
                self.opened_cases.append(citation)
                self.case_name_hints.append(case_name_hint)

            def _start_statute_lookup(self, _citation: str) -> None:
                raise AssertionError("case citation should not route to statute lookup")

            def _start_rule_lookup(self, _citation: str) -> None:
                raise AssertionError("case citation should not route to rule lookup")

        window = DummyWindow()

        OpenLawLensWindow.open_authority_text(  # type: ignore[arg-type]
            window,
            "See In re Caden C. (2021) 11 Cal.5th 614.",
        )

        self.assertEqual(window.async_refreshes, 1)
        self.assertEqual(window.opened_cases, ["11 Cal.5th 614"])
        self.assertEqual(window.case_name_hints, ["In re Caden C."])

    def test_start_lookup_routes_bare_case_number_to_case_number_lookup(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.case_numbers: list[str] = []

            def _start_case_number_lookup(self, case_number: str) -> None:
                self.case_numbers.append(case_number)

        window = DummyWindow()

        OpenLawLensWindow._start_lookup(window, "A173218")  # type: ignore[arg-type]

        self.assertEqual(window.case_numbers, ["A173218"])

    def test_app_startup_request_uses_existing_open_authority_path(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.pending: list[str] = []

            def show_open_authority_pending(self) -> None:
                self.pending.append("pending")

            def open_authority_text(self, text: str) -> bool:
                self.pending.append(text)
                return False

        window = DummyWindow()

        with (
            patch("open_law_lens.app.pop_open_authority_request", return_value="300"),
            patch("open_law_lens.app.GLib.idle_add") as idle_add,
        ):
            OpenLawLensApp._open_startup_authority_if_requested(  # type: ignore[arg-type]
                object(),
                window,
            )

        self.assertEqual(window.pending, ["pending"])
        idle_add.assert_called_once_with(window.open_authority_text, "300")

    def test_command_line_without_open_authority_consumes_startup_request(self) -> None:
        class DummyOptions:
            def lookup_value(self, _name: str, _variant_type: object) -> None:
                return None

        class DummyCommandLine:
            def get_options_dict(self) -> DummyOptions:
                return DummyOptions()

        class DummyWindow:
            pass

        class DummyApp:
            def __init__(self) -> None:
                self.window = DummyWindow()
                self.main_window_calls = 0
                self.request_windows: list[DummyWindow] = []

            def _main_window(self) -> DummyWindow:
                self.main_window_calls += 1
                return self.window

            def _open_startup_authority_if_requested(self, window: DummyWindow) -> None:
                self.request_windows.append(window)

        app = DummyApp()

        status = OpenLawLensApp._on_command_line(  # type: ignore[arg-type]
            app,
            object(),
            DummyCommandLine(),
        )

        self.assertEqual(status, 0)
        self.assertEqual(app.main_window_calls, 1)
        self.assertEqual(app.request_windows, [app.window])

    def test_research_cache_row_content_uses_trailing_action_rail(self) -> None:
        remove_button = Gtk.Button(icon_name="user-trash-symbolic")
        check = Gtk.CheckButton()

        content = OpenLawLensWindow._build_research_cache_row_content(
            "In re Caden C.",
            "(2021) 11 Cal.5th 614",
            remove_button,
            check,
        )

        text_box = content.get_first_child()
        actions_box = text_box.get_next_sibling()
        self.assertEqual(text_box.get_first_child().get_text(), "In re Caden C.")
        self.assertEqual(
            text_box.get_last_child().get_text(),
            "(2021) 11 Cal.5th 614",
        )
        self.assertTrue(actions_box.has_css_class("cache-row-actions"))
        self.assertIs(actions_box.get_first_child(), remove_button)
        self.assertIs(actions_box.get_last_child(), check)
        self.assertTrue(remove_button.has_css_class("cache-row-remove-button"))
        self.assertTrue(check.has_css_class("neutral-agent-check"))

    def test_prior_brief_research_cache_subtitle_uses_us_long_date(self) -> None:
        subtitle = OpenLawLensWindow._prior_brief_research_cache_subtitle(
            {
                "document_type": "Respondent's brief",
                "document_date": "2026-06-08",
            }
        )

        self.assertEqual(subtitle, "June 8, 2026")

    def test_research_cache_section_header_is_banded_and_nonselectable(self) -> None:
        from open_law_lens.app import RESEARCH_CACHE_GROUPS
        row = OpenLawLensWindow._build_research_cache_section_header(
            RESEARCH_CACHE_GROUPS[0], 2,
        )

        label = row.get_child().get_first_child().get_first_child()
        self.assertEqual(label.get_text(), "Statutes")
        self.assertFalse(label.has_css_class("dim-label"))
        self.assertTrue(label.has_css_class("cache-section-label"))
        self.assertFalse(row.get_selectable())
        self.assertFalse(row.get_activatable())
        self.assertFalse(row.get_focusable())
        self.assertEqual(row._open_law_lens_cache_section, "statutes_header")

    def test_research_cache_sort_orders_section_headers_before_items(self) -> None:
        window = OpenLawLensWindow.__new__(OpenLawLensWindow)
        sections = (
            "statutes_header",
            "statutes",
            "case_law_header",
            "case_law",
            "prior_brief_header",
            "prior_brief",
            "agent_answer_header",
            "agent_answer",
        )
        rows = []
        for section in sections:
            row = Gtk.ListBoxRow()
            row._open_law_lens_cache_section = section
            row._open_law_lens_cache_sort_key = ("", "", "", "", "")
            rows.append(row)

        for earlier, later in zip(rows, rows[1:]):
            self.assertLess(
                OpenLawLensWindow._sort_research_cache_rows(window, earlier, later),
                0,
            )

    def test_first_selectable_research_cache_row_skips_section_header(self) -> None:
        window = OpenLawLensWindow.__new__(OpenLawLensWindow)
        window.case_list = Gtk.ListBox()
        from open_law_lens.app import RESEARCH_CACHE_GROUPS
        header = OpenLawLensWindow._build_research_cache_section_header(
            RESEARCH_CACHE_GROUPS[0], 1,
        )
        item = Gtk.ListBoxRow()
        item.set_selectable(True)
        window.case_list.append(header)
        window.case_list.append(item)

        selected = OpenLawLensWindow._first_selectable_research_cache_row(window)

        self.assertIs(selected, item)

    def test_hamburger_menu_orders_actions_in_three_separated_sections(self) -> None:
        menu_button = OpenLawLensWindow._build_menu_button(SimpleNamespace())
        menu = menu_button.get_menu_model()
        self.assertEqual(menu.get_n_items(), 3)
        sections = []
        for index in range(menu.get_n_items()):
            self.assertIsNone(menu.get_item_attribute_value(index, "label"))
            section = menu.get_item_link(index, "section")
            self.assertIsNotNone(section)
            sections.append([
                (section.get_item_attribute_value(item, "label").get_string(),
                 section.get_item_attribute_value(item, "action").get_string())
                for item in range(section.get_n_items())
            ])
        self.assertEqual(sections, [
            [("Update Prior Brief Library", "win.update_brief_library")],
            [("Settings", "win.settings"),
             ("Keyboard Shortcuts", "win.show_shortcuts")],
            [("CLI Commands", "win.show_cli_commands"),
             ("D-Bus Commands", "win.show_dbus_commands")],
        ])

    def test_research_cache_clear_action_lives_in_sidebar_header_not_menu(self) -> None:
        class DummyWindow:
            pass

        header = OpenLawLensWindow._build_research_cache_header(DummyWindow())  # type: ignore[arg-type]
        header_row = header.get_first_child()
        heading = header_row.get_first_child()
        save_button = heading.get_next_sibling()
        research_sets_button = save_button.get_next_sibling()
        clear_button = header_row.get_last_child()
        set_label = header.get_last_child()

        self.assertEqual(heading.get_text(), "Research Cache")
        self.assertEqual(set_label.get_text(), "")
        self.assertFalse(set_label.get_visible())
        self.assertIsInstance(research_sets_button, Gtk.MenuButton)
        self.assertEqual(research_sets_button.get_tooltip_text(), "Open Research Set")
        self.assertIsNotNone(research_sets_button.get_popover())
        self.assertEqual(clear_button.get_action_name(), "win.clear_cache")
        self.assertEqual(clear_button.get_tooltip_text(), "Clear Research Cache")

        menu_button = OpenLawLensWindow._build_menu_button(DummyWindow())  # type: ignore[arg-type]
        menu = menu_button.get_menu_model()
        labels = [
            section.get_item_attribute_value(index, "label").get_string()
            for section_index in range(menu.get_n_items())
            for section in [menu.get_item_link(section_index, "section")]
            for index in range(section.get_n_items())
        ]
        self.assertNotIn("Clear Research Cache", labels)
        self.assertNotIn("Find Official Text", labels)
        self.assertNotIn("Import Official Text", labels)

    def test_research_sets_dropdown_lists_saved_sets(self) -> None:
        research_set = ResearchSet(
            set_id=7,
            name="Dependency appeal",
            created_at="",
            updated_at="",
            last_accessed="",
            item_count=3,
            case_count=1,
            statute_count=1,
            rule_count=0,
            agent_answer_count=1,
            items=[],
        )

        class DummyLibrary:
            def list_research_sets(self) -> list[ResearchSet]:
                return [research_set]

        class DummyClient:
            def __init__(self) -> None:
                self.library = DummyLibrary()

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self._research_sets_menu_button = Gtk.MenuButton()

        window = DummyWindow()
        OpenLawLensWindow._refresh_research_sets_menu(window)  # type: ignore[arg-type]

        def first_descendant(widget: Gtk.Widget, widget_type: type[Gtk.Widget]) -> Gtk.Widget | None:
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, widget_type):
                    return child
                descendant = first_descendant(child, widget_type)
                if descendant is not None:
                    return descendant
                child = child.get_next_sibling()
            return None

        popover = window._research_sets_menu_button.get_popover()
        list_box = first_descendant(popover, Gtk.ListBox)
        self.assertIsNotNone(list_box)
        self.assertIsNone(first_descendant(popover, Gtk.ScrolledWindow))
        row = list_box.get_first_child()
        row_box = row.get_child()
        name_button = row_box.get_first_child()
        delete_button = row_box.get_last_child()

        self.assertEqual(name_button.get_label(), "Dependency appeal")
        self.assertEqual(name_button.get_tooltip_text(), "Open Research Set")
        rename_button = name_button.get_next_sibling()
        self.assertEqual(rename_button.get_tooltip_text(), "Rename Research Set")
        self.assertIs(delete_button.get_prev_sibling(), rename_button)
        self.assertEqual(delete_button.get_tooltip_text(), "Delete Research Set")

    def test_research_set_delete_from_dropdown_is_immediate(self) -> None:
        class DummyLibrary:
            def __init__(self) -> None:
                self.deleted: list[int] = []

            def delete_research_set(self, set_id: int) -> bool:
                self.deleted.append(set_id)
                return True

            def list_research_sets(self) -> list[ResearchSet]:
                return []

        class DummyClient:
            def __init__(self) -> None:
                self.library = DummyLibrary()

        class DummyWindow:
            def __init__(self) -> None:
                self.client = DummyClient()
                self._active_research_set_id = 7
                self._active_research_set_name = "Dependency appeal"
                self._active_research_set_dirty = False
                self._research_set_label = None
                self._research_sets_menu_button = None
                self.statuses: list[str] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _set_active_research_set(self, research_set: ResearchSet | None) -> None:
                OpenLawLensWindow._set_active_research_set(self, research_set)  # type: ignore[arg-type]

            def _refresh_research_sets_menu(self) -> None:
                OpenLawLensWindow._refresh_research_sets_menu(self)  # type: ignore[arg-type]

        window = DummyWindow()
        OpenLawLensWindow._on_delete_research_set_clicked(window, Gtk.Button(), 7)  # type: ignore[arg-type]

        self.assertEqual(window.client.library.deleted, [7])
        self.assertIsNone(window._active_research_set_id)
        self.assertEqual(window.statuses, ["Deleted Research Set."])

    def test_reader_statute_selection_pinpoint_uses_inferred_subdivision(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._reader_text = "300. (a) First.\n(b) Second.\n(1) One.\n(2) Two."
                self._selected_statute = {
                    "law_code": "WIC",
                    "section": "300",
                    "citation": "Welf. & Inst. Code, § 300",
                }
                self._selected_rule = None

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("One"),
            window._reader_text.index("Two") + len("Two"),
        )

        self.assertEqual(citation, "Welf. & Inst. Code, § 300, subds. (b)(1)-(2)")

    def test_reader_rule_selection_pinpoint_uses_inferred_subdivision(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._reader_text = (
                    "Rule 8.204. Briefs.\n"
                    "(a) Contents.\n"
                    "(1) Each brief must.\n"
                    "(A) State facts.\n"
                    "(B) Cite authority."
                )
                self._selected_statute = None
                self._selected_rule = {
                    "rule_number": "8.204",
                    "citation": "Cal. Rules of Court, rule 8.204",
                }

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("State facts"),
            window._reader_text.index("Cite authority") + len("Cite authority"),
        )

        self.assertEqual(citation, "Cal. Rules of Court, rule 8.204(a)(1)(A)-(B)")

    def test_reader_case_selection_pinpoint_uses_current_page(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Caden C.",
                    "date_filed": "2021-05-27",
                    "citations": [{"volume": "11", "reporter": "Cal.5th", "page": "614"}],
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_text = "[*631] Substantial evidence supports the finding."
                self._reader_page_markers = [
                    PageMarker("631", "[*631]", 0, 6, "plain_text"),
                ]

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("Substantial"),
            len(window._reader_text),
        )

        self.assertEqual(citation, "In re Caden C. (2021) 11 Cal.5th 614, 631")

    def test_reader_case_selection_slip_pinpoint_uses_case_number_and_slip_page(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Bella L. et al.",
                    "date_filed": "2026-01-20",
                    "docket": {"docket_number": "B348279"},
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_pagination_mode = "slip"
                self._reader_slip_case_number = "B348279"
                self._reader_text = "[Slip opn. p. 7]\nFirst page. [Slip opn. p. 9]\nThird page."
                self._reader_page_markers = [
                    PageMarker("7", "[Slip opn. p. 7]", 0, 16, "slip_pdf"),
                    PageMarker("9", "[Slip opn. p. 9]", 29, 45, "slip_pdf"),
                ]

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("First"),
            len(window._reader_text),
        )

        self.assertEqual(
            citation,
            "In re Bella L. et al. (January 20, 2026, B348279) ___ Cal.App.5th ___ slip opn. at pp. 7-9",
        )

    def test_reader_case_selection_slip_pinpoint_html_italicizes_case_name(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Bella L. et al.",
                    "date_filed": "2026-01-20",
                    "docket": {"docket_number": "B348279"},
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_pagination_mode = "slip"
                self._reader_slip_case_number = "B348279"
                self._reader_text = "[Slip opn. p. 7]\nFirst page."
                self._reader_page_markers = [
                    PageMarker("7", "[Slip opn. p. 7]", 0, 16, "slip_pdf"),
                ]

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_formatted_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("First"),
            len(window._reader_text),
        )

        self.assertIsNotNone(citation)
        assert citation is not None
        self.assertEqual(
            citation.html_text,
            "<i>In re Bella L. et al.</i> (January 20, 2026, B348279) "
            "___ Cal.App.5th ___ slip opn. at p. 7",
        )

    def test_copy_reader_selection_slip_pinpoint_copies_only_full_citation(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Bella L. et al.",
                    "date_filed": "2026-01-20",
                    "docket": {"docket_number": "B348279"},
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_pagination_mode = "slip"
                self._reader_slip_case_number = "B348279"
                self._reader_text = "[Slip opn. p. 7]\nSelected text."
                self._reader_page_markers = [
                    PageMarker("7", "[Slip opn. p. 7]", 0, 16, "slip_pdf"),
                ]
                self.copied: list[FormattedCitation] = []
                self.statuses: list[str] = []

            def _reader_selection_bounds(self) -> tuple[int, int, str]:
                start = self._reader_text.index("Selected")
                end = len(self._reader_text)
                return start, end, self._reader_text[start:end]

            def _reader_selection_pinpoint_formatted_citation(
                self,
                start_offset: int,
                end_offset: int,
            ) -> FormattedCitation | None:
                return OpenLawLensWindow._reader_selection_pinpoint_formatted_citation(  # type: ignore[arg-type]
                    self,
                    start_offset,
                    end_offset,
                )

            def _set_formatted_clipboard(
                self,
                citation: FormattedCitation,
                _failure_message: str,
            ) -> bool:
                self.copied.append(citation)
                return True

            def _set_status(self, text: str) -> None:
                self.statuses.append(text)

        window = DummyWindow()

        OpenLawLensWindow._on_copy_reader_clipboard_clicked(window, object())  # type: ignore[arg-type]

        self.assertEqual(
            window.copied[0].plain_text,
            "In re Bella L. et al. (January 20, 2026, B348279) "
            "___ Cal.App.5th ___ slip opn. at p. 7",
        )
        self.assertEqual(
            window.copied[0].html_text,
            "<i>In re Bella L. et al.</i> (January 20, 2026, B348279) "
            "___ Cal.App.5th ___ slip opn. at p. 7",
        )
        self.assertEqual(window.statuses, ["Pinpoint citation copied."])

    def test_reader_case_selection_pinpoint_html_italicizes_case_name(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Caden C.",
                    "date_filed": "2021-05-27",
                    "citations": [{"volume": "11", "reporter": "Cal.5th", "page": "614"}],
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_text = "[*631] Substantial evidence supports the finding."
                self._reader_page_markers = [
                    PageMarker("631", "[*631]", 0, 6, "plain_text"),
                ]

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_formatted_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("Substantial"),
            len(window._reader_text),
        )

        self.assertIsNotNone(citation)
        assert citation is not None
        self.assertEqual(citation.plain_text, "In re Caden C. (2021) 11 Cal.5th 614, 631")
        self.assertEqual(
            citation.html_text,
            "<i>In re Caden C.</i> (2021) 11 Cal.5th 614, 631",
        )

    def test_reader_case_selection_pinpoint_uses_en_dash_page_range(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Caden C.",
                    "date_filed": "2021-05-27",
                    "citations": [{"volume": "11", "reporter": "Cal.5th", "page": "614"}],
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_text = "[*631] First page text. [*632] Second page text."
                self._reader_page_markers = [
                    PageMarker("631", "[*631]", 0, 6, "plain_text"),
                    PageMarker("632", "[*632]", 24, 30, "plain_text"),
                ]

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            window._reader_text.index("First"),
            len(window._reader_text),
        )

        self.assertEqual(citation, "In re Caden C. (2021) 11 Cal.5th 614, 631–632")

    def test_reader_case_selection_before_first_marker_uses_official_first_page(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Caden C.",
                    "date_filed": "2021-05-27",
                    "citations": [{"volume": "11", "reporter": "Cal.5th", "page": "614"}],
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_text = "Syllabus text before markers. [*631] Opinion text."
                self._reader_page_markers = [
                    PageMarker("631", "[*631]", 30, 36, "plain_text"),
                ]

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            0,
            window._reader_text.index("markers"),
        )

        self.assertEqual(citation, "In re Caden C. (2021) 11 Cal.5th 614, 614")

    def test_reader_case_selection_without_markers_returns_empty_pinpoint(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "case_name_short": "In re Caden C.",
                    "date_filed": "2021-05-27",
                    "citations": [{"volume": "11", "reporter": "Cal.5th", "page": "614"}],
                }
                self._selected_statute = None
                self._selected_rule = None
                self._reader_page_markers = []

        window = DummyWindow()

        citation = OpenLawLensWindow._reader_selection_pinpoint_citation(  # type: ignore[arg-type]
            window,
            0,
            10,
        )

        self.assertEqual(citation, "")

    def test_later_treatment_agent_prompt_uses_published_citing_cases_command(self) -> None:
        class DummyWindow:
            pass

        window = DummyWindow()
        with patch("open_law_lens.app.load_config", return_value=AppConfig()):
            prompt = OpenLawLensWindow._compose_later_treatment_agent_prompt(  # type: ignore[arg-type]
                window,
                {
                    "id": 42,
                    "case_name_short": "Target Case",
                    "citations": [{"volume": "10", "reporter": "Cal.App.5th", "page": "25"}],
                },
                "42",
                "10 Cal.App.5th 25",
            )

        prefix = '"$OPEN_LAW_LENS_CLI_BIN" '
        # One citation-graph command.
        self.assertEqual(prompt.count("published-citing-cases"), 1)
        self.assertIn(
            f"{prefix}published-citing-cases --cluster-id 42 --limit 10 --json",
            prompt,
        )
        # Two exact-phrase CourtListener searches, workspace-safe and without
        # the unsupported `--json` flag.
        self.assertIn(f'{prefix}case-search \'"10 Cal.App.5th 25"\' --limit 10 --compact', prompt)
        self.assertIn(f'{prefix}case-search \'"Target Case"\' --limit 10 --compact', prompt)
        self.assertNotIn("case-search --json", prompt)
        self.assertEqual(prompt.count("case-search"), 2)
        # Parallel compact baselines and export cannot run the browser.
        self.assertIn(
            f'{prefix}extract-case --cluster-id <cluster_id> --baseline-only --find "<term>" --find "<term>"',
            prompt,
        )
        self.assertIn(f'{prefix}extract-case "<official citation>" --find "<term>"', prompt)
        self.assertIn(f'{prefix}extract-case --baseline-only "<same selected citation>"', prompt)
        self.assertNotIn("--recover-official", prompt)
        # Reusable instructions are preloaded resources, not request data.
        self.assertNotIn("timeout: 180", prompt)
        self.assertNotIn("Never use generic web search", prompt)
        self.assertIn("Target official citation: 10 Cal.App.5th 25", prompt)

    def test_later_treatment_agent_prompt_quotes_punctuated_titles(self) -> None:
        class DummyWindow:
            pass

        window = DummyWindow()
        with patch("open_law_lens.app.load_config", return_value=AppConfig()):
            prompt = OpenLawLensWindow._compose_later_treatment_agent_prompt(  # type: ignore[arg-type]
                window,
                {
                    "id": 7,
                    "case_name_short": "O'Brien-Fitzgerald, L.P. v. State",
                    "citations": [{"volume": "88", "reporter": "Cal.App.5th", "page": "112"}],
                },
                "7",
                "88 Cal.App.5th 1093",
            )

        # Exact-phrase commands stay shell-safe around the apostrophe and
        # comma, with the phrase wrapped in double quotes for CourtListener.
        self.assertIn(
            'case-search \'"88 Cal.App.5th 1093"\' --limit 10',
            prompt,
        )
        quoted_case_name = shlex.quote(
            '"O\'Brien-Fitzgerald, L.P. v. State"'
        )
        self.assertIn(
            f"case-search {quoted_case_name} --limit 10",
            prompt,
        )
        # Each single-quoted argument must remain a balanced shell word whose
        # payload is the double-quoted exact phrase.
        for line in prompt.splitlines():
            if "case-search" in line:
                tokens = shlex.split(line)
                command_index = tokens.index("case-search")
                query = tokens[command_index + 1]
                self.assertTrue(query.startswith('"') and query.endswith('"'))

    def test_reader_clipboard_button_tracks_selection_mode(self) -> None:
        class DummyButton:
            def __init__(self) -> None:
                self.sensitive = False
                self.tooltip = ""

            def set_sensitive(self, value: bool) -> None:
                self.sensitive = value

            def set_tooltip_text(self, value: str) -> None:
                self.tooltip = value

        class DummyWindow:
            def __init__(self) -> None:
                self.reader_clipboard_button = DummyButton()
                self._reader_header_citation = FormattedCitation(
                    plain_text="In re Caden C. (2021) 11 Cal.5th 614",
                    html_text="<i>In re Caden C.</i> (2021) 11 Cal.5th 614",
                )
                self._reader_display_cluster = None
                self._selected_cluster: dict[str, object] | None = {}
                self._selected_statute = None
                self._selected_rule = None
                self.selection: tuple[int, int, str] | None = None

            def _reader_selection_bounds(self) -> tuple[int, int, str] | None:
                return self.selection

        window = DummyWindow()

        OpenLawLensWindow._update_reader_clipboard_button(window)  # type: ignore[arg-type]
        self.assertTrue(window.reader_clipboard_button.sensitive)
        self.assertEqual(window.reader_clipboard_button.tooltip, "Copy citation")

        window.selection = (0, 4, "Text")
        OpenLawLensWindow._update_reader_clipboard_button(window)  # type: ignore[arg-type]
        self.assertTrue(window.reader_clipboard_button.sensitive)
        self.assertEqual(
            window.reader_clipboard_button.tooltip,
            "Copy pinpoint citation",
        )

        window._selected_cluster = None
        OpenLawLensWindow._update_reader_clipboard_button(window)  # type: ignore[arg-type]
        self.assertFalse(window.reader_clipboard_button.sensitive)

        window.selection = None
        window._reader_header_citation = None
        OpenLawLensWindow._update_reader_clipboard_button(window)  # type: ignore[arg-type]
        self.assertFalse(window.reader_clipboard_button.sensitive)
        self.assertEqual(window.reader_clipboard_button.tooltip, "Copy citation")

    def test_case_header_shows_subsequent_treatment_button_for_displayed_cluster(self) -> None:
        class DummyLabel:
            def __init__(self) -> None:
                self.text = ""

            def set_text(self, value: str) -> None:
                self.text = value

        class DummyButton:
            def __init__(self) -> None:
                self.visible = False
                self.sensitive = False
                self.tooltip = ""

            def set_visible(self, value: bool) -> None:
                self.visible = value

            def set_sensitive(self, value: bool) -> None:
                self.sensitive = value

            def set_tooltip_text(self, value: str) -> None:
                self.tooltip = value

        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster: dict[str, object] | None = {}
                self._reader_display_cluster: dict[str, object] | None = None
                self._selected_statute = None
                self._selected_rule = None
                self._reader_header_citation = None
                self.reader_header_label = DummyLabel()
                self.reader_clipboard_button = DummyButton()
                self.reader_subsequent_treatment_button = DummyButton()
                self.reader_header_box = DummyButton()

            def _reader_selection_bounds(self) -> None:
                return None

            def _update_reader_clipboard_button(self) -> None:
                OpenLawLensWindow._update_reader_clipboard_button(self)  # type: ignore[arg-type]

        window = DummyWindow()

        OpenLawLensWindow._set_reader_header(  # type: ignore[arg-type]
            window,
            "Displayed Case",
            cluster={},
        )

        self.assertTrue(window.reader_subsequent_treatment_button.visible)
        self.assertTrue(window.reader_subsequent_treatment_button.sensitive)

    @patch('open_law_lens.app._AGENT_REQUEST', new=SimpleNamespace(get=lambda: ('synthetic',)))
    def test_later_treatment_click_launches_general_agent_prompt(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._selected_cluster = {
                    "id": 42,
                    "case_name_short": "Target Case",
                    "citations": [{"volume": "10", "reporter": "Cal.App.5th", "page": "25"}],
                }
                self._agent_terminal = object()
                self._case_agent_text_sources = ["old"]
                self._agent_mode = "case"
                self.statuses: list[str] = []
                self.prompt = ""
                self.selected_modes: list[str] = []
                self.launches: list[tuple[Path, Path, str]] = []

            def _set_status(self, status: str) -> None:
                self.statuses.append(status)

            def _write_prompt_file(self, prompt: str) -> Path:
                self.prompt = prompt
                return Path("/tmp/later-prompt.txt")

            def _create_agent_workspace(self) -> Path:
                return Path("/tmp/later-workspace")

            def _set_agent_mode(self, mode: str) -> None:
                self.selected_modes.append(mode)

            def _launch_agent_with_prompt(
                self,
                prompt_path: Path,
                workspace: Path,
                mode: str,
                success_status: str = "Started embedded Pi agent.",
                profile_key: str | None = None,
            ) -> None:
                self.launches.append((prompt_path, workspace, mode, profile_key))

        window = DummyWindow()

        with (
            patch("open_law_lens.app.Vte", object()),
            patch("open_law_lens.app.load_config", return_value=AppConfig()),
        ):
            OpenLawLensWindow._on_later_treatment_clicked(window, object())  # type: ignore[arg-type]

        self.assertEqual(window.statuses, [])
        self.assertIn("published-citing-cases --cluster-id 42 --limit 10 --json", window.prompt)
        self.assertEqual(window.selected_modes, ["general"])
        self.assertEqual(window._case_agent_text_sources, [])
        self.assertEqual(window._agent_mode, "general")
        self.assertEqual(
            window.launches,
            [
                (
                    Path("/tmp/later-prompt.txt"),
                    Path("/tmp/later-workspace"),
                    "general",
                    AGENT_PROFILE_SUBSEQUENT_TREATMENT,
                )
            ],
        )

    def test_copy_reader_selection_copies_resolved_citation_only(self) -> None:
        from types import SimpleNamespace

        cluster = {
            "case_name_short": "In re Caden C.",
            "date_filed": "2021-05-27",
            "citations": [{"volume": "11", "reporter": "Cal.5th", "page": "614"}],
        }
        case_text = "[*631] Selected <prose>. [*632] More prose."
        boundary = case_text.index("[*632]")
        markers = [
            PageMarker("631", "[*631]", 0, 6, "plain_text"),
            PageMarker("632", "[*632]", boundary, boundary + 6, "plain_text"),
        ]
        statute_text = "300. (a) First.\n(b) Second.\n(1) One.\n(2) Two."
        rule_text = "Rule 8.204. Briefs.\n(a) Contents.\n(1) Each brief must.\n(A) State facts.\n(B) Cite authority."
        case_prefix = "In re Caden C. (2021) 11 Cal.5th 614, "
        fixtures = [
            ("official", case_text, cluster, None, None, markers, 7, boundary,
             case_prefix + "631"),
            ("range", case_text, cluster, None, None, markers, 7, len(case_text),
             case_prefix + "631–632"),
            ("marker only", case_text, cluster, None, None, markers, 0, 6,
             case_prefix + "631"),
            ("whitespace", case_text, cluster, None, None, markers, 6, 7,
             case_prefix + "631"),
            ("statute", statute_text, None,
             {"law_code": "WIC", "section": "300", "citation": "Welf. & Inst. Code, § 300"},
             None, [], statute_text.index("One"), len(statute_text),
             "Welf. & Inst. Code, § 300, subds. (b)(1)-(2)"),
            ("rule", rule_text, None, None,
             {"rule_number": "8.204", "citation": "Cal. Rules of Court, rule 8.204"},
             [], rule_text.index("State facts"), len(rule_text),
             "Cal. Rules of Court, rule 8.204(a)(1)(A)-(B)"),
            ("missing pagination", case_text, cluster, None, None, [], 7, boundary, None),
            ("missing authority", case_text, None, None, None, [], 7, boundary, None),
        ]
        for name, text, case, statute, rule, pages, start, end, expected in fixtures:
            for succeeds in (True, False):
                with self.subTest(name=name, clipboard_succeeds=succeeds):
                    window = SimpleNamespace(
                        _reader_text=text, _selected_cluster=case,
                        _selected_statute=statute, _selected_rule=rule,
                        _reader_page_markers=pages,
                        _reader_selection_bounds=Mock(return_value=(start, end, text[start:end])),
                        _set_formatted_clipboard=Mock(return_value=succeeds),
                        _set_status=Mock(),
                        _copy_formatted_citation=Mock(),
                    )
                    resolved = []

                    def resolve(start_offset, end_offset):
                        result = OpenLawLensWindow._reader_selection_pinpoint_formatted_citation(
                            window, start_offset, end_offset
                        )
                        resolved.append(result)
                        return result

                    window._reader_selection_pinpoint_formatted_citation = Mock(side_effect=resolve)
                    OpenLawLensWindow._on_copy_reader_clipboard_clicked(window, object())
                    window._reader_selection_pinpoint_formatted_citation.assert_called_once_with(start, end)
                    window._copy_formatted_citation.assert_not_called()
                    if expected is None:
                        window._set_formatted_clipboard.assert_not_called()
                        window._set_status.assert_called_once_with(
                            "Could not determine a pinpoint citation for the selected text."
                        )
                        continue
                    payload = window._set_formatted_clipboard.call_args.args[0]
                    self.assertIs(payload, resolved[0])
                    self.assertEqual(payload.plain_text, expected)
                    self.assertEqual(
                        payload.html_text,
                        expected.replace("In re Caden C.", "<i>In re Caden C.</i>")
                        .replace(" & ", " &amp; "),
                    )
                    window._set_formatted_clipboard.assert_called_once_with(
                        payload, "Could not copy pinpoint citation."
                    )
                    if succeeds:
                        window._set_status.assert_called_once_with("Pinpoint citation copied.")
                    else:
                        window._set_status.assert_not_called()

    def test_copy_reader_citation_uses_reader_header_citation(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._reader_header_citation = FormattedCitation(
                    plain_text="In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
                    html_text="<i>In re L.G.</i> (Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
                )
                self.copied: list[FormattedCitation] = []

            def _copy_formatted_citation(self, citation: FormattedCitation) -> None:
                self.copied.append(citation)

            def _reader_selection_bounds(self) -> None:
                return None

        window = DummyWindow()

        OpenLawLensWindow._on_copy_reader_clipboard_clicked(window, object())  # type: ignore[arg-type]

        self.assertEqual(window.copied, [window._reader_header_citation])
        self.assertEqual(
            window.copied[0].plain_text,
            "In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
        )
        self.assertEqual(
            window.copied[0].html_text,
            "<i>In re L.G.</i> (Mar. 6, 2026, A173218) ___ Cal.App.5th ___",
        )

    def test_copy_reader_clipboard_warns_without_citation_or_selection(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._reader_header_citation = None
                self.statuses: list[str] = []

            def _reader_selection_bounds(self) -> None:
                return None

            def _set_status(self, text: str) -> None:
                self.statuses.append(text)

        window = DummyWindow()

        OpenLawLensWindow._on_copy_reader_clipboard_clicked(  # type: ignore[arg-type]
            window,
            object(),
        )

        self.assertEqual(
            window.statuses,
            ["No citation available to copy."],
        )

    def test_copy_reader_clipboard_does_not_fall_back_when_pinpoint_is_unavailable(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self._reader_header_citation = FormattedCitation(
                    plain_text="In re Caden C. (2021) 11 Cal.5th 614",
                    html_text="<i>In re Caden C.</i> (2021) 11 Cal.5th 614",
                )
                self.copied: list[FormattedCitation] = []
                self.statuses: list[str] = []

            def _reader_selection_bounds(self) -> tuple[int, int, str]:
                return 0, 4, "Text"

            def _reader_selection_pinpoint_formatted_citation(
                self,
                _start_offset: int,
                _end_offset: int,
            ) -> None:
                return None

            def _copy_formatted_citation(self, citation: FormattedCitation) -> None:
                self.copied.append(citation)

            def _set_status(self, text: str) -> None:
                self.statuses.append(text)

        window = DummyWindow()

        OpenLawLensWindow._on_copy_reader_clipboard_clicked(window, object())  # type: ignore[arg-type]

        self.assertEqual(window.copied, [])
        self.assertEqual(
            window.statuses,
            ["Could not determine a pinpoint citation for the selected text."],
        )

    def test_background_worker_marshals_success_to_idle(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.results: list[str] = []

        window = DummyWindow()

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda callback, *args: callback(*args)):
            OpenLawLensWindow._background_worker(  # type: ignore[arg-type]
                window,
                lambda: "done",
                lambda result: window.results.append(result),
                None,
                (Exception,),
            )

        self.assertEqual(window.results, ["done"])

    def test_background_worker_marshals_error_to_idle(self) -> None:
        class DummyWindow:
            def __init__(self) -> None:
                self.errors: list[str] = []

            def _apply_error(self, message: str) -> bool:
                self.errors.append(message)
                return False

        window = DummyWindow()

        with patch("open_law_lens.app.GLib.idle_add", side_effect=lambda callback, *args: callback(*args)):
            OpenLawLensWindow._background_worker(  # type: ignore[arg-type]
                window,
                lambda: (_ for _ in ()).throw(ValueError("bad input")),
                None,
                None,
                (ValueError,),
            )

        self.assertEqual(window.errors, ["bad input"])


class SharedAuthorityReaderTests(unittest.TestCase):
    @staticmethod
    def reader():
        from types import MethodType
        reader = SimpleNamespace(reader_buffer=Gtk.TextBuffer(), _case_load_generation=0,
                                 _reader_text='', _pending_quote_target=None,
                                 _reader_citation_link_tags=[], _reader_prior_brief_link_tags=[],
                                 _reader_citation_link_lookup={}, _reader_statute_link_lookup={},
                                 _reader_rule_link_lookup={}, _reader_prior_brief_link_lookup={})
        for name in ('_set_reader_busy', '_close_reader_find', '_update_reader_clipboard_button',
                     '_apply_reader_citation_italics', '_apply_reader_prior_brief_links'):
            setattr(reader, name, lambda *a, **kw: None)
        for name in ('_set_reader_text', '_clear_reader_citation_links',
                     '_apply_shared_reader_link_chunk', '_apply_reader_authority_link',
                     '_apply_reader_citation_link', '_apply_reader_statute_link',
                     '_apply_reader_rule_link', '_apply_reader_markdown_spans'):
            setattr(reader, name, MethodType(getattr(OpenLawLensWindow, name), reader))
        return reader

    def test_per_opinion_context_and_actual_offsets(self):
        from open_law_lens.statutes import StatuteLink, parse_statute_citation
        majority = 'All statutory references are to the Welfare and Institutions Code.\n\nsection 300'
        dissent = 'section 300 is not qualified. Penal Code section 844.'
        payload = build_case_reader_payload({}, [DisplayText(majority, '', [], []), DisplayText(dissent, '', [], [])])
        links = [link for link in payload.cited_links if isinstance(link, StatuteLink)]
        self.assertEqual([parse_statute_citation(link.lookup_text).statute_id for link in links], ['WIC:300', 'PEN:844'])
        self.assertEqual([payload.text[link.start_offset:link.end_offset] for link in links], ['section 300', 'Penal Code section 844'])

    def test_bare_rule_requires_california_case_metadata(self):
        for court, count in [('cal', 1), ('calctapp2d', 1), ('scotus', 0), ('nev', 0), ('', 0)]:
            payload = build_case_reader_payload({'court_id': court},
                                               [DisplayText('rule 8.204', '', [], [])])
            self.assertEqual(len(payload.cited_links), count)

    def test_delayed_shared_preparation_heartbeat_batches_and_supersession(self):
        import threading
        from test_answer_rendering import pump_until
        from open_law_lens.citation_links import collect_authority_links
        window = self.reader()
        entered, release = threading.Event(), threading.Event()
        beats = []
        timer = GLib.timeout_add(5, lambda: (beats.append(1), True)[1])
        real = collect_authority_links
        def delayed(text, **kw):
            entered.set()
            release.wait(3)
            return real(text, **kw)
        try:
            with patch('open_law_lens.app.collect_authority_links', side_effect=delayed):
                window._set_reader_text('WIC § 300; CRC 5.112.1\n\n' * 400)
                self.assertTrue(entered.wait(1))
                pump_until(lambda: len(beats) > 5)
                self.assertFalse(window._reader_statute_link_lookup)
                # Navigate while the old worker is blocked; its result cannot tag the new text.
                window._set_reader_text('Government Code section 815.6')
                release.set()
                pump_until(lambda: bool(window._reader_statute_link_lookup))
            self.assertEqual(len(window._reader_statute_link_lookup), 1)
            self.assertFalse(window._reader_rule_link_lookup)
            window._set_reader_text('WIC § 300; CRC 5.112.1\n\n' * 400)
            pump_until(lambda: len(window._reader_rule_link_lookup) == 400, timeout=8)
            self.assertEqual(len(window._reader_statute_link_lookup), 400)
            self.assertGreater(len(window._reader_citation_link_tags), 750)
        finally:
            release.set()
            GLib.source_remove(timer)

    def test_shared_case_and_answer_enactment_parity(self):
        from test_answer_rendering import pump_until
        from open_law_lens.answer_rendering import prepare_answer
        from open_law_lens.app import _AgentAnswerTextFormatter
        fixture = ('Government Code § 815.6; Probate Code §§ 100, 102; '
                   'Health and Safety Code § 1200; CRC 5.112.1. '
                   'All section references are to the Welfare and Institutions Code. § 300.')
        payload = build_case_reader_payload({}, [DisplayText(fixture, '', [], [])])
        expected = sorted((v.start_offset, v.end_offset, v.lookup_text) for v in payload.cited_links)
        reader = self.reader()
        reader._set_reader_text(fixture)
        pump_until(lambda: len(reader._reader_citation_link_tags) == len(expected))
        links = list(reader._reader_statute_link_lookup.values()) + list(reader._reader_rule_link_lookup.values())
        self.assertEqual(sorted((v.start_offset, v.end_offset, v.lookup_text) for v in links), expected)
        for mode in ('general', 'appeal', 'case', 'brief'):
            plan = prepare_answer(fixture, mode, [], _AgentAnswerTextFormatter().format,
                                  OpenLawLensWindow._external_url_links)
            self.assertEqual(sorted((s.start, s.end, s.target.lookup_text)
                                    for s in plan.styles if s.kind in ('statute', 'rule')), expected)

    def test_statute_and_rule_lookup_supersession_precedes_cache_write(self):
        for kind in ('statute', 'rule'):
            calls = []
            window = SimpleNamespace(_case_load_generation=4, _research_cache_generation=7,
                                     reader_buffer=Gtk.TextBuffer(), client=Mock())
            for name in ('_clear_reader_citation_links', '_hide_case_completion', '_set_status',
                         '_set_reader_header', '_set_reader_busy'):
                setattr(window, name, Mock())
            window._start_background_worker = lambda task, **kw: calls.append((task, kw))
            setattr(window, f'_apply_{kind}_lookup_result', Mock())
            window._apply_error = Mock()
            getattr(OpenLawLensWindow, f'_start_{kind}_lookup')(window, 'synthetic')
            self.assertEqual(window._case_load_generation, 5)
            window._case_load_generation += 1
            task, callbacks = calls[0]
            callbacks['on_success']({})
            callbacks['on_error'](ValueError('delayed'))
            getattr(window, f'_apply_{kind}_lookup_result').assert_not_called()
            window._apply_error.assert_not_called()
            window.client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
