"""Regression tests for viewer initialization and process-exit handling."""
import queue
import time
import unittest
from collections import deque
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from typing import Any, cast
from unittest import mock

from base.client.map import MapBase
from base.viewer import GeneralsViewer, MAX_RENDERED_BACKLOG_FRAMES
from ViewInfo import ViewInfo
from Viewer.ViewerProcessHost import ViewerHost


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


if __name__ == "__main__":
    unittest.main()
