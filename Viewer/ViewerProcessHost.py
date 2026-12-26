import os
import sys
import time

import queue
import traceback
import typing
from multiprocessing import Queue
from multiprocessing.context import DefaultContext
import multiprocessing as mp
from multiprocessing.managers import SyncManager
from multiprocessing.process import BaseProcess
from threading import Thread

import logbook

import BotLogging
from ViewInfo import ViewInfo
from base.client.map import MapBase, Tile

_TRUTHY_ENV_VALUES = frozenset(('1', 'true', 'yes', 'on'))
_FALSY_ENV_VALUES = frozenset(('0', 'false', 'no', 'off'))
_AGENT_OR_CI_ENV_VARS = (
    'DEVIN_SESSION_ID',
    'DEVIN_PROJECT_DIR',
    'CLAUDECODE',
    'CLAUDE_CODE',
    'CODEX_CI',
    'CODEX_SANDBOX',
    'WINDSURF_SESSION',
    'CASCADE_SESSION',
    'CURSOR_AGENT',
    'ZED_ENVIRONMENT',
    'ZED_TERM',
    'CI',
    'GITHUB_ACTIONS',
    'AI_AGENT',
)
_TEST_RUNNER_ARGV_MARKERS = (
    '_jb_unittest_runner',
    '_jb_pytest_runner',
    'rununittestbaseline',
    'unittest',
    'pytest',
)


def _is_test_runner_process(modules=None, argv=None, environ=None) -> bool:
    """Whether this process is a unit-test / pytest runner (not a live bot).

    Live BotHost.py imports neither unittest nor pytest nor TestBase, so a
    real game process returns False here and keeps its viewer normally.
    """
    if modules is None:
        modules = sys.modules
    if argv is None:
        argv = sys.argv
    if environ is None:
        environ = os.environ
    if ('unittest' in modules or 'pytest' in modules
            or 'Tests.TestBase' in modules or 'TestBase' in modules):
        return True
    if environ.get('PYTEST_CURRENT_TEST'):
        return True
    if argv:
        argv0 = str(argv[0]).lower()
        if any(marker in argv0 for marker in _TEST_RUNNER_ARGV_MARKERS):
            return True
        for i, arg in enumerate(argv):
            if (arg == '-m' and i + 1 < len(argv)
                    and str(argv[i + 1]).lower() in ('unittest', 'pytest')):
                return True
    return False


def is_bypass_ui_enabled(environ=None, modules=None, argv=None) -> bool:
    """Default-safe UI-bypass policy.

    An explicit bypass_ui/BYPASS_UI env value always wins (truthy -> bypass,
    falsy -> keep UI). When unset, UI is bypassed everywhere EXCEPT a live
    bot process and a PyCharm IDE Run/Debug launch carrying no agent/CI env
    markers — so automated agents and CLI test runs can never pop a pygame
    window, while a human's PyCharm Run still shows the viewer.
    """
    if environ is None:
        environ = os.environ
    if modules is None:
        modules = sys.modules
    if argv is None:
        argv = sys.argv
    raw = environ.get('bypass_ui')
    if raw is None:
        raw = environ.get('BYPASS_UI')
    if raw is not None:
        norm = raw.strip().lower()
        if norm in _TRUTHY_ENV_VALUES:
            return True
        if norm in _FALSY_ENV_VALUES:
            return False
        # Unrecognized explicit value: fall through to auto-detection.
    if not _is_test_runner_process(modules=modules, argv=argv, environ=environ):
        return False
    isPyCharmRun = (
        environ.get('PYCHARM_HOSTED') == '1'
        and not environ.get('TERMINAL_EMULATOR')
        and not any(environ.get(v) for v in _AGENT_OR_CI_ENV_VARS)
    )
    return not isPyCharmRun


# Statically evaluated at module load: when bypass_ui is true, no test/debug tooling should ever open a viewer window.
_INITIAL_BYPASS_UI: bool = is_bypass_ui_enabled()
BYPASS_UI: bool = _INITIAL_BYPASS_UI


class ViewerHost(object):
    def __init__(
            self,
            window_title: str,
            cell_width: int | None = None,
            cell_height: int | None = None,
            alignTop: bool = True,
            alignLeft: bool = True,
            useTestPositions: bool = False,
            useConfigTestAlignment: bool = False,
            ctx: DefaultContext | None = None,
            mgr: SyncManager | None = None,
            onClick: typing.Callable[[Tile, bool], None] | None = None,
            minUpdateSleep: float = 0.0,
            noLog: bool = False
    ):
        if BYPASS_UI is not _INITIAL_BYPASS_UI:
            # A test patched BYPASS_UI directly (e.g. mock.patch(..., False)):
            # honor the patched value verbatim.
            self._bypass = bool(BYPASS_UI)
        else:
            self._bypass = is_bypass_ui_enabled()
        if self._bypass:
            self.on_click: typing.Callable[[Tile, bool], None] | None = onClick
            self._started: bool = False
            self._recieved_init_ack: bool = False
            self._closed_by_user: bool | None = True
            return

        if ctx is None:
            logbook.info("getting spawn context")
            ctx = mp.get_context('spawn')

        self.on_click: typing.Callable[[Tile, bool], None] | None = onClick
        self.ctx: DefaultContext = ctx
        self.mgr: SyncManager = mgr
        if self.mgr is None:
            logbook.info("getting mp manager")
            self.mgr = SyncManager(ctx=ctx)
            self.mgr.start(initializer=_watch_manager_owner)
            logbook.info("getting mgr queues")
        self._update_queue: "Queue[typing.Tuple[ViewInfo | None, MapBase | None, bool]]" = self.mgr.Queue()
        self._viewer_event_queue: "Queue[typing.Tuple[str, typing.Any]]" = self.mgr.Queue()
        self._closed_by_user: bool | None = None
        logbook.info("newing up viewer process")
        self.process: BaseProcess = self.ctx.Process(target=_run_main_viewer_loop, args=(self._update_queue, self._viewer_event_queue, window_title, cell_width, cell_height, noLog, alignTop, alignLeft, useTestPositions, useConfigTestAlignment, BotLogging.LOGGING_QUEUE, minUpdateSleep), daemon=True)
        self.no_log: bool = noLog
        self._started: bool = False
        self._recieved_init_ack: bool = False

    def __getstate__(self):
        raise AssertionError('this should never get serialized')

    def __setstate__(self, state):
        raise AssertionError('this should never get de-serialized')

    def start(self):
        if self._bypass:
            return
        logbook.info("starting viewer process")
        self.process.start()
        self._started = True

    def kill(self):
        if self._bypass:
            return
        logbook.info("putting Complete viewer update in queue")
        try:
            self._update_queue.put((None, None, True))
        except BrokenPipeError:
            pass

        logbook.info("joining viewer")
        if self.process.is_alive():
            self.process.join(1.0)
            logbook.info("killing viewer")
            self.process.kill()

    def check_viewer_closed(self) -> bool:
        if self._bypass:
            return True
        if not self._started:
            return True

        if self.process is None:
            return True

        # if not self.process.is_alive():
        #     return True

        self.handle_viewer_events()
        if self._closed_by_user is not None:
            # if not closedByUser:
            #     raise AssertionError('pygame viewer indicated it was NOT closed by the user themselves and closed due to failure')
            return True

    def check_viewer_closed_by_user(self) -> bool:
        if self._bypass:
            return False
        if self.check_viewer_closed():
            if self._closed_by_user:
                return True

        return False

    # UnitTests/test_ViewerHostFailFast.py::test_has_viewer_exited_tracks_process_liveness
    # keeps exited viewer processes from being treated as a usable renderer.
    def has_viewer_exited(self) -> bool:
        """Return whether a started viewer has closed or its process has exited."""
        if self._bypass:
            return False
        if not self._started:
            return False

        self.handle_viewer_events()
        return self._closed_by_user is not None or not self.process.is_alive()

    def send_update_to_viewer(self, viewInfo: ViewInfo, map: MapBase, isComplete: bool = False):
        if self._bypass:
            return
        try:
            # if map.turn == 94:  # Proved the problem was contents of viewInfo
            #     viewInfo = None
            obj = (viewInfo, map, isComplete)
            # import dill
            # try:
            #     print('TESTING MAP')
            #     TestPickle.test_pickle_v2(map)
            #
            #     print('TESTING VIEW INFO')
            #     TestPickle.test_pickle_v2(viewInfo)
            #     # string = dill.dumps(obj)
            #     # logbook.info('DILL dumped???')
            #     # logbook.info(string)
            #     # logbook.info('DILL loading:')
            #     # dill.loads(string)
            # except:
            #     # logbook.info(f'DILL LOAD ERROR: ' + traceback.format_exc())
            #     # pass

            self._update_queue.put(obj)
        except BrokenPipeError as ex:
            if ex.winerror == 232:
                logbook.info('multi processing is shutting down, got a BrokenPipeError from the viewer, unable to send (final?) update to viewer.')
            else:
                logbook.info(f'outer update publish catch, error: ')
                logbook.info(traceback.format_exc())
        except:
            logbook.error(f'outer update publish catch, error: ')
            logbook.error(traceback.format_exc())
        if not self._recieved_init_ack:
            self.wait_viewer_initialized()
            self._recieved_init_ack: bool = True

    def handle_viewer_events(self):
        if self._bypass:
            return
        try:
            while True:
                eventType, eventValue = self._viewer_event_queue.get(block=False)
                if eventType == 'INITIALIZED':
                    self._recieved_init_ack: bool = True
                if eventType == 'CLOSED':
                    closedByUser = eventValue
                    self._closed_by_user = closedByUser
                if eventType == 'ERROR':
                    logbook.error(eventValue)

                if self.on_click is not None:
                    if eventType == 'LEFT_CLICK':
                        self.on_click(eventValue, False)
                    elif eventType == 'RIGHT_CLICK':
                        self.on_click(eventValue, True)
        except queue.Empty:
            pass
        except BrokenPipeError:
            if self._closed_by_user is None:
                self._closed_by_user = False

    def wait_viewer_initialized(self) -> None:
        """Wait for viewer initialization and fail fast if it closes or exits."""
        if self._bypass:
            return
        if self._recieved_init_ack:
            return

        start = time.perf_counter()
        while time.perf_counter() - start < 15.0:
            try:
                eventType, eventValue = self._viewer_event_queue.get(block=True, timeout=0.5)
                if eventType == 'ERROR':
                    logbook.error(eventValue)
                    continue
                # UnitTests/test_ViewerHostFailFast.py::test_closed_event_fails_initialization_immediately
                # preserves the viewer's close reason instead of waiting for the initialization timeout.
                if eventType == 'CLOSED':
                    self._closed_by_user = eventValue
                    raise Exception(
                        f"VIEWER CLOSED BEFORE INITIALIZING closedByUser={eventValue}")
                if eventType != 'INITIALIZED':
                    raise Exception("UNEXPECTED VIEWER EVENT: " + eventType)
                self._recieved_init_ack = True
                break
            except queue.Empty:
                # UnitTests/test_ViewerHostFailFast.py::test_dead_process_fails_initialization_immediately
                # aborts the wait as soon as the child exits rather than consuming 15 seconds.
                if not self.process.is_alive():
                    raise Exception("VIEWER PROCESS EXITED BEFORE INITIALIZING")
                time.sleep(0.05)
                pass
            except BrokenPipeError:
                if self._closed_by_user is None:
                    self._closed_by_user = False

        if not self._recieved_init_ack:
            raise Exception("VIEWER FAILED TO INITIALIZE")


class DebugLiveViewerHost(object):
    def __init__(
            self,
            viewInfo: ViewInfo,
            titleString: str | None,
            minUpdateSleep: float = 0.1,
            pauseOnRightClick: bool = True,
            onClick: typing.Callable[[Tile | None, bool], None] | None = None,
            startPaused: bool = False,
            cell_width=45,
            cell_height=45,
            noLog: bool = False
    ):
        if not titleString:
            try:
                titleString = os.environ.get('PYTEST_CURRENT_TEST').split(':')[-1].split(' ')[0]
            except:
                titleString = traceback.format_exc()

        self.viewer_host: ViewerHost = ViewerHost(titleString, cell_width=None, cell_height=None, alignTop=False, alignLeft=False, noLog=noLog, onClick=self.on_click, minUpdateSleep=minUpdateSleep)
        self.viewer_host.noLog = True
        self.viewer_host.start()

        self.map: MapBase = viewInfo.map

        self.view_info: ViewInfo = viewInfo

        self._extra_on_click: typing.Callable[[Tile | None, bool], None] | None = onClick
        self._pause_on_right_click: bool = pauseOnRightClick
        self._clicked: bool = False
        self.paused: bool = startPaused

    def trigger_update(
            self,
            clearViewInfoAfter: bool = False,
            waitClick: bool = False,
            bypassPause: bool = False
    ):
        if self.viewer_host._bypass:
            if clearViewInfoAfter:
                self.view_info.clear_for_next_turn()
            return
        self.viewer_host.send_update_to_viewer(self.view_info, self.map, isComplete=False)

        if waitClick:
            while not self.viewer_host.check_viewer_closed() and not self._clicked:
                self.viewer_host.send_update_to_viewer(self.view_info, self.map, isComplete=False)
                time.sleep(0.1)

            self._clicked = False

        if not bypassPause:
            self._hold_while_paused()

        if clearViewInfoAfter:
            self.view_info.clear_for_next_turn()

    def on_click(self, tile: Tile, isRightClick: bool):
        if isRightClick and self._pause_on_right_click:
            if self.paused:
                self.paused = False
            else:
                self.paused = True
        else:
            self._clicked = True

        if self._extra_on_click:
            self._extra_on_click(tile, isRightClick)

    def send_final_result_and_close(self, msg, closeDelay: float | None = None):
        """
        Not sending a close delay means it will wait for a click before actually closing.
        Sending a close delay means wait that long after final update, then auto close.

        @param msg:
        @param closeDelay:
        @return:
        """
        if self.viewer_host._bypass:
            return
        waitClick = False
        if closeDelay is None:
            waitClick = True
        self.view_info.infoText = msg
        self.trigger_update(waitClick=waitClick)

        if closeDelay:
            closeStart = time.perf_counter()
            while not self.viewer_host.check_viewer_closed() and not self._clicked and (time.perf_counter() - closeStart < closeDelay or self.paused):
                # self.viewer_host.send_update_to_viewer(self.view_info, self.map, isComplete=False)
                time.sleep(0.1)

        self.kill()

    def kill(self):
        self.viewer_host.kill()

    def _hold_while_paused(self):
        if self.viewer_host._bypass:
            self._clicked = False
            return
        while not self.viewer_host.check_viewer_closed() and self.paused and not self._clicked:
            # self.viewer_host.send_update_to_viewer(self.view_info, self.map, isComplete=False)
            time.sleep(0.1)

        self._clicked = False


# UnitTests/test_ViewerHostFailFast.py::ViewerHostShutdownTests.test_private_manager_exits_when_owner_is_terminated:
# The manager ignores SIGINT and its normal shutdown finalizer lives in the test runner.
def _watch_manager_owner() -> None:
    """Exit a private viewer manager if its owning process is terminated."""
    owner = mp.parent_process()
    assert owner is not None

    def exit_when_owner_exits() -> None:
        """Wait on the owner's process sentinel before exiting the orphaned server."""
        owner.join()
        os._exit(0)

    Thread(target=exit_when_owner_exits, daemon=True).start()


def _run_main_viewer_loop(
        update_queue,
        viewer_event_queue,
        window_title,
        cell_width,
        cell_height,
        noLog,
        alignTop,
        alignLeft,
        useTestPositions,
        useConfigTestAlignment,
        loggingQueue,
        minUpdateSleep: float
):
    if not noLog:
        BotLogging.set_up_logger(logbook.INFO, mainProcess=False, queue=loggingQueue)
    else:
        BotLogging.set_up_logger(logbook.ERROR, mainProcess=False, queue=loggingQueue)

    logbook.info("MAIN VIEWER LOOP PROC importing GeneralsViewer")
    from base.viewer import GeneralsViewer
    logbook.info("MAIN VIEWER LOOP PROC newing up GeneralsViewer")
    viewer = GeneralsViewer(update_queue, viewer_event_queue, window_title, cell_width=cell_width, cell_height=cell_height, no_log=noLog, min_sleep_time=minUpdateSleep, use_test_positions=useTestPositions, use_config_test_alignment=useConfigTestAlignment)

    logbook.info("running run_main_viewer_loop...?")
    viewer.run_main_viewer_loop(alignTop, alignLeft)


def get_renderable_view_info(map: MapBase) -> ViewInfo:
    viewInfo = ViewInfo(1, map)
    viewInfo.playerTargetScores = [0 for p in map.players]
    return viewInfo


def render_view_info_debug(titleString: str, infoString: str, map: MapBase, viewInfo: ViewInfo):
    viewer = ViewerHost(titleString, cell_width=None, cell_height=None, alignTop=False, alignLeft=False, noLog=True)
    viewer.noLog = True
    if viewer._bypass:
        return
    if infoString is not None:
        viewInfo.infoText = infoString
    viewer.start()
    viewer.send_update_to_viewer(viewInfo, map, isComplete=False)
    while not viewer.check_viewer_closed():
        viewer.send_update_to_viewer(viewInfo, map, isComplete=False)
        time.sleep(0.1)


def start_debug_live_renderer(map: MapBase, minUpdateTime: float = 0.001, startPaused: bool = True) -> DebugLiveViewerHost:
    viewInfo = ViewInfo(2, map)
    host = DebugLiveViewerHost(viewInfo, 'algo debug', minUpdateTime, startPaused=startPaused)
    host.trigger_update(bypassPause=True)

    return host