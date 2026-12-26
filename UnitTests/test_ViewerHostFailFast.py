"""Regression tests for viewer initialization and process-exit handling."""
import io
import json
import os
import queue
import subprocess
import sys
import time
import unittest
from collections import deque
from contextlib import redirect_stderr
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from typing import Any, cast
from unittest import mock

import logbook

from base.client.map import MapBase
from base.viewer import GeneralsViewer, MAX_RENDERED_BACKLOG_FRAMES
from ViewInfo import ViewInfo
from Viewer import ViewerProcessHost
from Viewer.ViewerProcessHost import ViewerHost, _run_main_viewer_loop

if sys.platform == 'win32':
    import _winapi

# PROCESS_TERMINATE is the documented Windows access right 0x0001; _winapi does not export a named constant.
_PROCESS_TERMINATE = 0x0001


class FakeProcess:
    """Expose process liveness without starting a child process."""

    __slots__ = ("_alive",)

    def __init__(self, alive: bool) -> None:
        """Initialize the process liveness state."""
        self._alive = alive

    def is_alive(self) -> bool:
        """Return whether this fake process is alive."""
        return self._alive


def make_viewer_host(
        alive: bool,
        events: queue.Queue[tuple[str, Any]] | None = None) -> ViewerHost:
    """Create a ViewerHost with only the state used by the fail-fast paths."""
    viewer = cast(ViewerHost, ViewerHost.__new__(ViewerHost))
    viewer._bypass = False
    viewer._started = True
    viewer._recieved_init_ack = False
    viewer._closed_by_user = None
    viewer.on_click = None
    event_queue = events if events is not None else queue.Queue()
    viewer._viewer_event_queue = cast(Queue[tuple[str, Any]], event_queue)
    viewer.process = cast(BaseProcess, FakeProcess(alive))
    return viewer


class ViewerHostFailFastTests(unittest.TestCase):
    """Verify dead viewers cannot stall initialization or move handling."""

    __slots__ = ()

    def test_dead_process_fails_initialization_immediately(self) -> None:
        """Initialization does not wait for the full timeout after process exit."""
        viewer = make_viewer_host(alive=False)
        start_time = time.perf_counter()

        with self.assertRaisesRegex(
                Exception,
                "VIEWER PROCESS EXITED BEFORE INITIALIZING"):
            viewer.wait_viewer_initialized()

        self.assertLess(time.perf_counter() - start_time, 2.0)

    def test_closed_event_fails_initialization_immediately(self) -> None:
        """A CLOSED event records its reason and aborts initialization."""
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        events.put(("CLOSED", False))
        viewer = make_viewer_host(alive=True, events=events)
        start_time = time.perf_counter()

        with self.assertRaisesRegex(
                Exception,
                "VIEWER CLOSED BEFORE INITIALIZING"):
            viewer.wait_viewer_initialized()

        self.assertFalse(viewer._closed_by_user)
        self.assertLess(time.perf_counter() - start_time, 2.0)

    def test_has_viewer_exited_tracks_process_liveness(self) -> None:
        """The host reports dead processes and ignores healthy empty queues."""
        dead_viewer = make_viewer_host(alive=False)
        live_viewer = make_viewer_host(alive=True)

        self.assertTrue(dead_viewer.has_viewer_exited())
        self.assertFalse(live_viewer.has_viewer_exited())


class FakeViewerMap:
    """Minimal map stand-in for viewer-loop tests that never reach rendering."""

    __slots__ = ("complete",)

    def __init__(self, complete: bool = False) -> None:
        """Initialize the completion state exposed after the viewer loop exits."""
        self.complete = complete


class ViewerUpdateLoopTests(unittest.TestCase):
    """Verify backed-up viewer updates are collapsed and GC stays off the full heap."""

    __slots__ = ()

    @staticmethod
    def make_loop_viewer(
            inbound: queue.Queue[tuple[Any, Any, bool]],
            events: queue.Queue[tuple[str, Any]]) -> GeneralsViewer:
        """Create a viewer with only the state run_main_viewer_loop reads initialized."""
        viewer = cast(GeneralsViewer, GeneralsViewer.__new__(GeneralsViewer))
        viewer._inbound_update_queue = cast(Queue[tuple[ViewInfo | None, MapBase | None, bool]], inbound)
        viewer._pending_render_updates = deque()
        viewer._event_queue = cast(Queue[tuple[str, Any]], events)
        viewer._killed = False
        viewer.noLog = True
        viewer._min_sleep_time = 0.0
        viewer._receivedUpdate = True
        viewer.has_rendered_initial = False
        now = time.perf_counter()
        viewer.last_update_received = now
        viewer.last_render_time = now
        return viewer

    def test_short_backlog_preserves_every_frame_in_fifo_order(self) -> None:
        """A transient small backlog must not drop screenshots the renderer can plausibly catch up."""
        inbound: queue.Queue[tuple[Any, Any, bool]] = queue.Queue()
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        viewer = self.make_loop_viewer(inbound, events)
        view_info = cast(ViewInfo, object())
        first_map = cast(MapBase, FakeViewerMap())
        second_map = cast(MapBase, FakeViewerMap())
        third_map = cast(MapBase, FakeViewerMap())
        inbound.put((view_info, first_map, False))
        inbound.put((view_info, second_map, False))
        inbound.put((view_info, third_map, False))

        first_result = viewer._get_next_update_managing_backlog(block=True, timeout=0.01)
        second_result = viewer._get_next_update_managing_backlog(block=True, timeout=0.01)
        third_result = viewer._get_next_update_managing_backlog(block=True, timeout=0.01)

        self.assertIs(first_map, first_result[1])
        self.assertIs(second_map, second_result[1])
        self.assertIs(third_map, third_result[1])
        self.assertTrue(inbound.empty())

    def test_large_backlog_collapses_to_newest_renderable_update(self) -> None:
        """A sustained backlog still jumps forward instead of replaying hopeless stale frames."""
        inbound: queue.Queue[tuple[Any, Any, bool]] = queue.Queue()
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        viewer = self.make_loop_viewer(inbound, events)
        view_info = cast(ViewInfo, object())
        maps = [cast(MapBase, FakeViewerMap()) for _ in range(MAX_RENDERED_BACKLOG_FRAMES + 1)]
        for frame_map in maps:
            inbound.put((view_info, frame_map, False))

        result_view_info, result_map, is_complete = viewer._get_next_update_managing_backlog(block=True, timeout=0.01)

        self.assertIs(result_view_info, view_info)
        self.assertIs(result_map, maps[-1])
        self.assertFalse(is_complete)
        self.assertTrue(inbound.empty())
        self.assertEqual(0, len(viewer._pending_render_updates))

    def test_backlog_drain_preserves_newest_renderable_update_before_complete(self) -> None:
        """A completion must jump to the final frame even when the backlog is small."""
        inbound: queue.Queue[tuple[Any, Any, bool]] = queue.Queue()
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        viewer = self.make_loop_viewer(inbound, events)
        view_info = cast(ViewInfo, object())
        stale_map = cast(MapBase, FakeViewerMap())
        middle_map = cast(MapBase, FakeViewerMap())
        newest_map = cast(MapBase, FakeViewerMap())
        inbound.put((view_info, stale_map, False))
        inbound.put((view_info, middle_map, False))
        inbound.put((view_info, newest_map, False))
        inbound.put((None, None, True))

        result_view_info, result_map, is_complete = viewer._get_next_update_managing_backlog(block=True, timeout=0.01)

        self.assertIs(result_view_info, view_info)
        self.assertIs(result_map, newest_map)
        self.assertTrue(is_complete)
        self.assertTrue(inbound.empty())

    def test_initial_frame_is_saved_before_waiting_for_next_update(self) -> None:
        """The first consumed map must produce a PNG instead of skipping turn one forever."""
        inbound: queue.Queue[tuple[Any, Any, bool]] = queue.Queue()
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        viewer = self.make_loop_viewer(inbound, events)
        viewer.noLog = False
        viewer._receivedUpdate = False
        view_info = cast(ViewInfo, object())
        first_map = cast(MapBase, FakeViewerMap())
        inbound.put((view_info, first_map, False))
        inbound.put((None, None, True))

        with mock.patch.object(viewer, '_initViewier'), \
                mock.patch.object(viewer, 'updateGrid'), \
                mock.patch.object(viewer, '_drawGrid'), \
                mock.patch.object(viewer, 'save_image') as save_image, \
                mock.patch.object(viewer, 'send_closed_event'), \
                mock.patch('base.viewer.logbook.info'), \
                mock.patch('base.viewer.pygame.event.get', return_value=[]), \
                mock.patch('base.viewer.pygame.quit'), \
                mock.patch('base.viewer.time.sleep'):
            viewer.run_main_viewer_loop()

        save_image.assert_called_once_with()

    def test_viewer_loop_collapses_backlog_and_only_collects_generation_zero(self) -> None:
        """Three already-queued frames must cost at most one render/GC pass, never a full-gen GC."""
        inbound: queue.Queue[tuple[Any, Any, bool]] = queue.Queue()
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        viewer = self.make_loop_viewer(inbound, events)
        viewer.noLog = False
        view_info = cast(ViewInfo, object())
        first_map = cast(MapBase, FakeViewerMap())
        second_map = cast(MapBase, FakeViewerMap())
        final_map = cast(MapBase, FakeViewerMap(complete=True))
        inbound.put((view_info, first_map, False))
        inbound.put((view_info, second_map, False))
        inbound.put((view_info, final_map, True))

        with mock.patch.object(viewer, '_initViewier'), \
                mock.patch.object(viewer, 'updateGrid'), \
                mock.patch.object(viewer, '_drawGrid'), \
                mock.patch.object(viewer, 'save_image'), \
                mock.patch.object(viewer, 'send_closed_event'), \
                mock.patch('base.viewer.logbook.info'), \
                mock.patch('base.viewer.gc.collect') as gc_collect, \
                mock.patch('base.viewer.pygame.event.get', return_value=[]), \
                mock.patch('base.viewer.pygame.quit'), \
                mock.patch('base.viewer.time.sleep'):
            viewer.run_main_viewer_loop()

        self.assertLessEqual(gc_collect.call_count, 1, 'stale queued frames must be collapsed into one render pass')
        self.assertGreater(gc_collect.call_count, 0, 'the cyclic per-frame map graph still needs generation-zero collection')
        for call in gc_collect.call_args_list:
            self.assertEqual((0,), call.args, 'viewer GC must never scan the full heap on the per-frame render path')


def run_standalone_viewer_with_large_log() -> None:
    """Run the viewer entrypoint with a log large enough to fill an unread pipe."""
    message = 'viewer shutdown regression ' * 16384
    stderr = io.StringIO()
    with redirect_stderr(stderr), mock.patch('base.viewer.GeneralsViewer') as viewer:
        viewer.return_value.run_main_viewer_loop.side_effect = lambda *_: logbook.info(message)
        _run_main_viewer_loop(queue.Queue(), queue.Queue(), 'shutdown', None, None, False,
                              True, True, False, False, None, 0.0)
    if stderr.getvalue():
        raise AssertionError('Standalone viewer logs leaked to stderr')


def create_private_viewer_manager(ready: Connection) -> None:
    """Report the PID of a real private ViewerHost manager and wait to be stopped."""
    with mock.patch('Viewer.ViewerProcessHost.BYPASS_UI', False):
        viewer = ViewerHost('shutdown')
    ready.send(viewer.mgr._process.pid)
    ready.recv()


class ViewerHostShutdownTests(unittest.TestCase):
    """Verify disposable viewer processes cannot survive test-runner termination."""

    __slots__ = ()

    def test_standalone_viewer_exits_with_no_log_subscriber(self) -> None:
        """A standalone viewer must exit cleanly without writing its logs to the test output."""
        ctx = get_context('spawn')
        process = ctx.Process(target=run_standalone_viewer_with_large_log)
        process.start()
        try:
            process.join(5.0)
            self.assertEqual(
                0,
                process.exitcode,
                'standalone viewer did not exit cleanly; unread logging output can block process shutdown')
        finally:
            if process.is_alive():
                process.kill()
            process.join()
            process.close()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows process-handle regression')
    def test_private_manager_exits_when_owner_is_terminated(self) -> None:
        """A private manager must exit when the owning test process is terminated."""
        ctx = get_context('spawn')
        ready, child_ready = ctx.Pipe()
        owner = ctx.Process(target=create_private_viewer_manager, args=(child_ready,))
        child_closed = False
        manager_handle: int | None = None
        try:
            owner.start()
            child_ready.close()
            child_closed = True
            self.assertTrue(ready.poll(5.0), 'private manager owner did not report its manager PID')
            manager_pid = ready.recv()
            manager_handle = _winapi.OpenProcess(
                _winapi.SYNCHRONIZE | _PROCESS_TERMINATE,
                False,
                manager_pid)
            owner.terminate()
            owner.join(5.0)
            self.assertIsNotNone(owner.exitcode, 'test owner process did not exit after termination')
            self.assertEqual(
                _winapi.WAIT_OBJECT_0,
                _winapi.WaitForSingleObject(manager_handle, 3000),
                'private viewer manager survived termination of its owning process')
        finally:
            if manager_handle is not None:
                if _winapi.WaitForSingleObject(manager_handle, 0) != _winapi.WAIT_OBJECT_0:
                    _winapi.TerminateProcess(manager_handle, 1)
                    _winapi.WaitForSingleObject(manager_handle, 3000)
                _winapi.CloseHandle(manager_handle)
            if owner.is_alive():
                owner.kill()
            owner.join()
            owner.close()
            ready.close()
            if not child_closed:
                child_ready.close()


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_HOOK_PATH = os.path.join(_REPO_ROOT, '.devin', 'hooks', 'enforce_bypass_ui.py')


class BypassUiPolicyTests(unittest.TestCase):
    """Verify the default-safe UI-bypass policy can never open a pygame window."""

    __slots__ = ()

    @staticmethod
    def _is_bypass(environ, modules, argv):
        return ViewerProcessHost.is_bypass_ui_enabled(
            environ=environ, modules=modules, argv=argv)

    def test_truthy_bypass_ui_wins_even_under_pycharm(self) -> None:
        """Any truthy bypass_ui spelling bypasses, even with PYCHARM_HOSTED=1."""
        for value in ('True', 'true', 'TRUE', '1', 'yes', 'on', 'On'):
            with self.subTest(value=value):
                self.assertTrue(self._is_bypass(
                    {'bypass_ui': value, 'PYCHARM_HOSTED': '1'},
                    {'unittest'}, ['python', '-m', 'unittest']))
        # Uppercase BYPASS_UI is honored when lowercase bypass_ui is absent.
        self.assertTrue(self._is_bypass(
            {'BYPASS_UI': 'true'}, {'unittest'}, ['python', '-m', 'unittest']))

    def test_falsy_bypass_ui_never_bypasses(self) -> None:
        """An explicit falsy bypass_ui keeps the UI even inside a test process."""
        for value in ('False', 'false', 'FALSE', '0', 'no', 'off', 'Off'):
            with self.subTest(value=value):
                self.assertFalse(self._is_bypass(
                    {'bypass_ui': value}, {'unittest'}, ['python', '-m', 'unittest']))

    def test_unset_bypass_ui_in_test_process_defaults_to_bypass(self) -> None:
        """Unset bypass_ui inside a test runner bypasses UI by default."""
        self.assertTrue(self._is_bypass(
            {}, {'unittest'}, ['python', '-m', 'unittest']))

    def test_unset_bypass_ui_pycharm_run_keeps_ui(self) -> None:
        """A clean PyCharm Run/Debug launch (no agent/terminal markers) keeps UI."""
        self.assertFalse(self._is_bypass(
            {'PYCHARM_HOSTED': '1'}, {'unittest'}, ['python', '-m', 'unittest']))

    def test_unset_bypass_ui_pycharm_plus_agent_marker_bypasses(self) -> None:
        """PYCHARM_HOSTED=1 combined with any agent/terminal env var still bypasses."""
        for var in ('ZED_TERM', 'CLAUDECODE', 'TERMINAL_EMULATOR', 'DEVIN_SESSION_ID'):
            with self.subTest(var=var):
                self.assertTrue(self._is_bypass(
                    {'PYCHARM_HOSTED': '1', var: '1'},
                    {'unittest'}, ['python', '-m', 'unittest']))

    def test_unset_bypass_ui_live_bot_process_keeps_ui(self) -> None:
        """A live bot process (no test modules, BotHost argv) keeps its viewer."""
        self.assertFalse(self._is_bypass({}, set(), ['BotHost.py']))

    def _probe_testbase_globals(self, extra_env):
        """Import Tests.TestBase in a fresh interpreter and read its bypass flags."""
        env = dict(os.environ)
        strip = ('bypass_ui', 'BYPASS_UI', 'PYCHARM_HOSTED', 'TERMINAL_EMULATOR',
                 'PYTEST_CURRENT_TEST') + tuple(ViewerProcessHost._AGENT_OR_CI_ENV_VARS)
        for var in strip:
            env.pop(var, None)
        env['PYTHONPATH'] = os.path.join(_REPO_ROOT, 'Tests') + os.pathsep + _REPO_ROOT
        env.update(extra_env)
        code = ("import Tests.TestBase as T;"
                "print('GLOBALS', T.TestBase.GLOBAL_BYPASS_REAL_TIME_TEST,"
                " T.TestBase.GLOBAL_BYPASS_RENDERING)")
        proc = subprocess.run(
            [sys.executable, '-c', code], env=env,
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for line in proc.stdout.splitlines():
            if line.startswith('GLOBALS '):
                _, rt, ren = line.split()
                return rt == 'True', ren == 'True'
        self.fail('TestBase probe did not print GLOBALS line: ' + proc.stdout)

    def test_testbase_globals_follow_bypass_policy_in_subprocess(self) -> None:
        """TestBase GLOBAL_BYPASS_* flags mirror is_bypass_ui_enabled() per env."""
        # bypass_ui completely unset + no PyCharm -> bypass on.
        rt, ren = self._probe_testbase_globals({})
        self.assertTrue(rt)
        self.assertTrue(ren)
        # Explicit lowercase truthy bypass_ui beats PYCHARM_HOSTED=1.
        rt, ren = self._probe_testbase_globals({'bypass_ui': 'true', 'PYCHARM_HOSTED': '1'})
        self.assertTrue(rt)
        self.assertTrue(ren)
        # Unset bypass_ui + clean PyCharm run -> UI kept (both flags False).
        rt, ren = self._probe_testbase_globals({'PYCHARM_HOSTED': '1'})
        self.assertFalse(rt)
        self.assertFalse(ren)

    def test_run_sim_and_start_viewers_noop_when_bypass_enabled(self) -> None:
        """run_sim forces run_real_time off and start_viewers early-returns."""
        from Sim.GameSimulator import GameSimulatorHost
        host = GameSimulatorHost.__new__(GameSimulatorHost)
        host.bot_hosts = []
        host._between_turns_funcs = []
        host.sim = mock.Mock()
        host.sim.players = []
        host.sim.is_game_over.return_value = True
        host.give_players_perfect_initial_city_information = mock.Mock()
        host.start_viewers = mock.Mock()
        host.execute_turn = mock.Mock(return_value=0)
        with mock.patch.object(
                ViewerProcessHost, 'is_bypass_ui_enabled', return_value=True):
            result = host.run_sim(run_real_time=True, turns=1)
        self.assertEqual(result, 0)
        host.start_viewers.assert_not_called()
        _, kwargs = host.execute_turn.call_args
        self.assertFalse(kwargs['run_real_time'])

        # start_viewers must return before touching any bot host.
        host2 = GameSimulatorHost.__new__(GameSimulatorHost)
        host2.bot_hosts = [object()]  # would AttributeError if the loop ran
        with mock.patch.object(
                ViewerProcessHost, 'is_bypass_ui_enabled', return_value=True):
            host2.start_viewers()

    def _run_hook(self, command: str):
        payload = json.dumps({'tool_input': {'command': command}})
        proc = subprocess.run(
            [sys.executable, _HOOK_PATH], input=payload,
            capture_output=True, text=True, timeout=30)
        return proc.returncode, proc.stdout

    def test_hook_allows_compliant_and_non_test_commands(self) -> None:
        """The hook permits bypass_ui=True runs, the baseline runner, py_compile, git."""
        allowed = [
            'bypass_ui=True python3.14 -m unittest UnitTests.test_Foo',
            'PYTHONPATH=x bypass_ui=True python3.14 Tests/test_Bar.py',
            'python3.14 RunUnittestBaseline.py Tests.test_Baz',
            'python3.14 -m py_compile UnitTests/test_Foo.py',
            'git status',
            'python3.14 scratch/probe.py',
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                code, out = self._run_hook(cmd)
                self.assertEqual(code, 0, out)

    def test_hook_blocks_test_runs_without_bypass_ui(self) -> None:
        """The hook blocks test runs missing bypass_ui=True or spoofing UI."""
        blocked = [
            'python3.14 -m unittest UnitTests.test_Foo',
            'python3.14 Tests/test_Bar.py',
            'bypass_ui=False python3.14 -m unittest UnitTests.test_Foo',
            'bypass_ui=0 python3.14 -m pytest tests/',
            'PYCHARM_HOSTED=1 python3.14 -m unittest UnitTests.test_Foo',
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                code, out = self._run_hook(cmd)
                self.assertEqual(code, 2, (cmd, out))
                self.assertIn('block', out)


if __name__ == "__main__":
    unittest.main()
