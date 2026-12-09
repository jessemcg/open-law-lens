"""Real stdio paging, confined browser state machine, and synthetic Library persistence."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from open_law_lens.browser_recovery import REASON_AMBIGUOUS_RESULTS
from open_law_lens.cache import JsonCache
from open_law_lens.client import CourtListenerClient
from open_law_lens.library import CaseLibrary
from open_law_lens.computer_use_mcp import ComputerUseInspectionError, ComputerUseMCPClient, ComputerUsePolicyError
from open_law_lens.scholar_recovery_service import recover_official_copy
from test_browser_recovery import _FakeClient, node

SERVER = textwrap.dedent('''\
    import json, sys, time
    from pathlib import Path
    data = json.loads(Path(sys.argv[1]).read_text())
    log = Path(sys.argv[2]); mode = data['mode']
    body = data['search']; total = len(body); cut = data['cut']
    navigated = False; snapshot = 0
    argspec = {
        'doctor': {}, 'list_windows': {}, 'focused_window': {}, 'activate_window': {'window_id': 'integer'},
        'perform_action': {'element_index':'integer', 'window_id':'integer', 'snapshot_id':'string', 'pid':'integer'},
        'press_key': {'key':'string', 'window_id':'integer'},
        'get_app_state': {'window_id':'integer','include_screenshot':'boolean','max_nodes':'integer','max_depth':'integer'},
        'get_tree_page': {'snapshot_id':'string','offset':'integer'},
    }
    tools = [{'name':name, 'inputSchema':{'type':'object', 'properties':{
              arg:{'type':typ} for arg,typ in args.items()}},
              'annotations': {'readOnlyHint': name == 'get_tree_page'}} for name, args in argspec.items()]
    for line in sys.stdin:
        req = json.loads(line); method = req['method']
        if 'id' not in req: continue
        if method == 'initialize':
            out = {'protocolVersion':'2024-11-05','serverInfo':{'name':'fixture','version':'0.7.60'}}
        elif method == 'tools/list': out = {'tools': tools}
        else:
            name = req['params']['name']; args = req['params']['arguments']
            with log.open('a') as stream: stream.write(json.dumps([name,args]) + '\\n')
            title = 'In re Rylei S. - Google Scholar' if navigated else 'Google Scholar'
            if name == 'doctor':
                out = {'readiness': {k: True for k in ('can_register_mcp_tools','can_build_accessibility_tree',
                       'can_query_windows','can_focus_windows','can_send_development_input')}}
                out['windowing'] = {'computer_use_linux_gnome_shell_extension': {'ok': mode != 'no_focus'}}
            elif name == 'list_windows': out = {'windows':[{'window_id':7,'title':title}]}
            elif name == 'focused_window': out = {'focused_window': {'window_id':7}}
            elif name == 'get_app_state':
                assert args['window_id'] == 7 and args['include_screenshot'] is False
                snapshot += 1
                too_shallow = not navigated and any(n.get('depth', 0) > args['max_depth'] for n in body)
                at_node_cap = (not navigated and mode in {'node_cap', 'node_cap_forever', 'wrong_window_cap'}
                               and (args['max_nodes'] <= 2000 or mode == 'node_cap_forever'))
                out = {'snapshot_id':str(snapshot), 'tree_scoped': True,
                       'accessibility_tree_truncated': mode == 'traversal' or too_shallow or at_node_cap,
                       'accessibility_tree_raw_count': args['max_nodes'] if at_node_cap else 250,
                       'window_context': {'window_id':8 if mode == 'wrong_window_cap' else 7,'title':title,'pid':92},
                       'accessibility_tree': data['opinion'] if navigated else body[:cut]}
                if not navigated:
                    if mode == 'spill_error':
                        out['message'] = 'tree too large to return inline, prototype spill failed'
                    elif mode == 'partial_without_spill':
                        out['accessibility_tree_partial'] = True
                    else:
                        out['accessibility_tree_spill'] = {'path': '/never/open/private.json',
                            'node_count': total, 'inline_node_count': cut, 'bytes': 40 if mode == 'wire_limit' else 1800}
            elif name == 'get_tree_page':
                assert args['snapshot_id'] == str(snapshot)
                offset = args['offset']; end = min(total, offset + 2)
                nodes = body[offset:end]
                out = {'snapshot_id':str(snapshot), 'node_count':total, 'offset':offset,
                        'next_offset':end if end < total else None, 'nodes':nodes}
                if mode == 'stale': out['snapshot_id'] = 'old'
                if mode == 'no_progress': out['next_offset'] = offset
                if mode == 'short': out['next_offset'] = None
                if mode == 'duplicate': out['nodes'][0] = body[offset - 1]
                if mode == 'wrong_count': out['node_count'] += 1
                if mode == 'wrong_offset': out['offset'] += 1
                if mode == 'too_deep': out['nodes'][0]['depth'] = 100
                if mode == 'slow': time.sleep(0.15)
                if mode == 'wire_limit': out['padding'] = 'x' * 800
                if mode == 'partial':
                    print('{', end='', flush=True); time.sleep(5)
            elif name == 'perform_action':
                if mode == 'flatpak' and 'window_id' in args:
                    error = {'action':name, 'ok':False, 'received':args, 'message': 'element_index 6 comes from the latest get_app_state snapshot of pid 91, not the target pid 92. Call get_app_state for the target app and use an index from that result.'}
                    print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{'structuredContent':error,'isError':True}}),flush=True)
                    continue
                target = {'pid':91} if mode == 'flatpak' else {'window_id':7}
                assert args == {**target,'snapshot_id':str(snapshot),'element_index':6}
                navigated = mode != 'action_denied'
                out = {'ok':navigated}
            elif name == 'press_key': out = {'ok':mode != 'key_denied' or args['key'] != 'Ctrl+C'}
            else: out = {'ok':True}
            out = {'structuredContent':out}
        print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':out}), flush=True)
''')


class PagedRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='oll-scholar-pages-')
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.data = self.directory / 'fixture.json'
        self.log = self.directory / 'calls.jsonl'
        self.server = self.directory / 'mcp.py'; self.server.write_text(SERVER)
        self.enterContext(patch.dict(os.environ, OPEN_LAW_LENS_STORAGE='standalone', XDG_RUNTIME_DIR=temp.name,
                                    XDG_CURRENT_DESKTOP='GNOME', XDG_SESSION_TYPE='wayland'))

    def mcp(self, mode, **kwargs):
        tree = _FakeClient._search_tree()
        cut = 4
        if mode == 'flatpak':
            tree[6]['actions'] = ['jump']
        if mode == 'deep_firefox':
            # The result link itself fits; unrelated deeper descendants still
            # make a depth-14 traversal incomplete, as in the live Firefox tree.
            parent = 3
            for depth in range(4, 19):
                index = len(tree)
                tree.append(dict(node(index, 'section', parent=parent), depth=depth))
                parent = index
        if mode == 'ambiguous':
            cut = len(tree)  # first page alone wrongly looks unique
            tree += [node(8,'group','result-block-2', parent=3), node(9,'heading','In re Rylei S.',parent=8),
                     node(10,'link','In re Rylei S.', states=['showing','visible'], parent=9),
                     node(11,'static text','81 Cal.App.5th 309',parent=8)]
        self.log.unlink(missing_ok=True)
        self.data.write_text(json.dumps({'search':tree, 'cut':cut, 'opinion':_FakeClient._opinion_tree(), 'mode':mode}))
        return ComputerUseMCPClient(command=[sys.executable, '-I', str(self.server), str(self.data), str(self.log)], **kwargs)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_qualifying_result_after_first_page_imports_and_reextracts(self):
        result, client, clipboard = self.recover('success')
        self.assertTrue(result.ok, result.reason)
        self.assertIn('The fixture is affirmed.', result.authority.text)
        self.assertEqual(len(client.library.list_case_entries()), 1)
        calls = self.calls(); names = [name for name, _ in calls]
        self.assertIn('get_tree_page', names)
        self.assertLess(names.index('get_tree_page'), names.index('perform_action'))
        self.assertEqual([args['key'] for name, args in calls if name == 'press_key'], ['Ctrl+A','Ctrl+C'])
        clipboard.assert_called_once()

    def test_proxy_rejection_only_retargets_verified_instance_and_same_link(self):
        for verified in (False, True):
            with self.subTest(verified=verified), patch('open_law_lens.computer_use_mcp._same_flatpak_proxy', return_value=verified) as check:
                result, _, clipboard = self.recover('flatpak')
                check.assert_called_once_with(91, 92)
                self.assertEqual(result.ok, verified)
                calls = [args for name, args in self.calls() if name == 'perform_action']
                self.assertEqual(len(calls), 2 if verified else 1)
                if verified:
                    self.assertEqual(calls[1], {'pid':91, 'snapshot_id':calls[0]['snapshot_id'], 'element_index':6})
                else:
                    clipboard.assert_not_called()

    def test_flatpak_proxy_identity_requires_same_instance_and_proxy_process(self):
        from open_law_lens.computer_use_mcp import _same_flatpak_proxy
        group = '0::/user.slice/app.slice/app-flatpak-org.mozilla.firefox-123.scope'
        for pid in ('91', '92'):
            path = self.directory / pid; path.mkdir(); (path / 'cgroup').write_text(group)
        comm = self.directory / '91/comm'; comm.write_text('xdg-dbus-proxy')
        self.assertTrue(_same_flatpak_proxy(91, 92, self.directory))
        comm.write_text('other'); self.assertFalse(_same_flatpak_proxy(91, 92, self.directory))
        comm.write_text('xdg-dbus-proxy'); (self.directory / '92/cgroup').write_text(group.replace('123','124'))
        self.assertFalse(_same_flatpak_proxy(91, 92, self.directory))

    def test_deep_firefox_results_require_complete_traversal_before_open(self):
        with self.mcp('deep_firefox', max_depth=14) as mcp:
            with self.assertRaises(ComputerUseInspectionError):
                mcp.get_app_state(window_id=7)
            with self.assertRaises(ComputerUsePolicyError):
                mcp.perform_action(element_index=6)
        result, _, clipboard = self.recover('deep_firefox')
        self.assertTrue(result.ok, result.reason)
        clipboard.assert_called_once()

    def test_node_cap_expands_once_and_recovers_with_complete_snapshot(self):
        result, _, clipboard = self.recover('node_cap')
        self.assertTrue(result.ok, result.reason)
        calls = self.calls()
        budgets = [args['max_nodes'] for name, args in calls if name == 'get_app_state']
        self.assertEqual(budgets[:2], [2000, 4000])
        self.assertTrue(all(n == 4000 for n in budgets[2:]))
        self.assertEqual([name for name, _ in calls].count('perform_action'), 1)
        self.assertEqual(next(args['snapshot_id'] for name, args in calls if name == 'perform_action'), '3')
        clipboard.assert_called_once()

    def test_incomplete_search_stops_at_one_candidate_pass_without_input(self):
        for mode, budgets in (('node_cap_forever', [2000, 4000]),
                              ('traversal', [2000]), ('wrong_window_cap', [2000])):
            with self.subTest(mode=mode):
                result, _, clipboard = self.recover(mode)
                self.assertEqual(result.reason_code, 'inspection_incomplete')
                self.assertEqual(result.stage, 'search')
                calls = self.calls()
                self.assertEqual([args['max_nodes'] for name, args in calls if name == 'get_app_state'], budgets)
                self.assertFalse({name for name, _ in calls} & {'perform_action', 'press_key', 'activate_window'})
                clipboard.assert_not_called()

    def test_explicit_snapshot_cap_is_not_widened(self):
        with self.mcp('node_cap') as mcp:
            with self.assertRaises(ComputerUseInspectionError):
                mcp.get_app_state(window_id=7, max_nodes=2000)
            with self.assertRaises(ComputerUsePolicyError):
                mcp.perform_action(element_index=6)
        self.assertEqual([args['max_nodes'] for name, args in self.calls() if name == 'get_app_state'], [2000])

    def test_conflicting_match_on_later_page_sends_no_keys_or_semantic_input(self):
        result, client, clipboard = self.recover('ambiguous')
        self.assertFalse(result.ok); self.assertEqual(result.reason_code, REASON_AMBIGUOUS_RESULTS)
        self.assertEqual(client.library.list_case_entries(), [])
        names = {name for name, _ in self.calls()}
        self.assertIn('get_tree_page', names)
        self.assertFalse(names & {'perform_action','press_key','activate_window'})
        clipboard.assert_not_called()

    def test_action_or_final_key_failure_does_not_read_or_import_stale_clipboard(self):
        for mode in ('action_denied','key_denied'):
            with self.subTest(mode=mode):
                result, client, clipboard = self.recover(mode)
                self.assertFalse(result.ok)
                self.assertEqual(result.stage, 'opinion' if mode == 'action_denied' else 'copy')
                self.assertIn('title link' if mode == 'action_denied' else 'Ctrl+C', result.reason)
                clipboard.assert_not_called()
                self.assertEqual(client.library.list_case_entries(), [])

    def test_gnome_preflight_failure_leaves_browser_clipboard_and_library_untouched(self):
        result, client, clipboard = self.recover('no_focus')
        self.assertEqual(result.stage, 'desktop')
        self.assertEqual(result.reason_code, 'gnome_targeting_unavailable')
        self.assertEqual(result.reason, 'GNOME cannot focus the browser window. Run open-law-lens setup-browser-recovery in a terminal. Your current copy is unchanged.')
        clipboard.assert_not_called()
        self.assertFalse(client.library.path.exists())
        self.assertEqual({name for name, _ in self.calls()}, {'doctor', 'list_windows'})

    def recover(self, mode):
        client = CourtListenerClient(cache=JsonCache(self.directory / 'cache'), library=CaseLibrary(self.directory / 'library.sqlite3'))
        if mode != 'no_focus':
            client.library.ensure()
        copied = ('81 Cal.App.5th 309 (2022)\n\nIn re Rylei S.\n\nOPINION\n\n'
                  '*310 The first synthetic page is present.\n\n*311 The second synthetic page is present.\n\n'
                  '*312 The fixture is affirmed.')
        with patch('open_law_lens.browser_recovery.ComputerUseMCPClient', return_value=self.mcp(mode)), \
             patch('open_law_lens.browser_readiness.local_prerequisites', return_value=()), \
             patch('open_law_lens.browser_recovery.launch_scholar_url', return_value=('Browser','fixture.desktop')) as launch, \
             patch('open_law_lens.scholar_recovery_service.read_regular_clipboard', return_value=copied) as clipboard, \
             patch('open_law_lens.client.urlopen', side_effect=AssertionError('Unexpected network')):
            result = recover_official_copy(client, query='81 Cal.App.5th 309', citation='81 Cal.App.5th 309', case_name='In re Rylei S.')
        if mode == 'no_focus':
            launch.assert_not_called()
        return result, client, clipboard

    def test_malformed_or_incomplete_paging_is_not_a_snapshot_for_actions(self):
        for mode in ('stale','no_progress','short','duplicate','wrong_count','wrong_offset','too_deep',
                     'traversal','spill_error','partial_without_spill'):
            with self.subTest(mode=mode), self.mcp(mode) as mcp:
                with self.assertRaises(ComputerUsePolicyError): mcp.call_tool('get_tree_page', {'offset':0})
                with self.assertRaises(ComputerUseInspectionError): mcp.get_app_state(window_id=7)
                with self.assertRaises(ComputerUsePolicyError): mcp.perform_action(element_index=0)
                self.assertFalse(any(name == 'perform_action' for name, _ in self.calls()))
                if mode in {'traversal','spill_error'}:
                    self.assertFalse(any(name == 'get_tree_page' for name, _ in self.calls()))

    def test_snapshot_deadline_cancellation_and_byte_budgets_span_pages(self):
        for mode, limits in [('slow', {'call_timeout':0.24}), ('partial', {'call_timeout':0.2}),
                             ('wire_limit', {'max_response_bytes':2700}), ('success', {'max_nodes':7})]:
            with self.subTest(mode=mode), self.mcp(mode, **limits) as mcp, self.assertRaises(ComputerUseInspectionError):
                mcp.get_app_state(window_id=7)
        with self.mcp('slow', cancelled=lambda: self.log.exists() and 'get_tree_page' in self.log.read_text()) as mcp:
            with self.assertRaises(ComputerUseInspectionError):
                mcp.get_app_state(window_id=7)
            with self.assertRaises(ComputerUsePolicyError): mcp.perform_action(element_index=0)
