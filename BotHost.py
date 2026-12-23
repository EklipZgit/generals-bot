import argparse
import gc
import inspect
import signal
import time
from multiprocessing.context import DefaultContext, DefaultContext
from multiprocessing.managers import SyncManager

import logbook
import multiprocessing
import sys
import traceback
import typing

import DebugHelper
from ArmyAnalyzer import ArmyAnalyzer
from Models import Move
from MapMatrix import MapMatrix
from PerformanceTimer import PerformanceTimer, NS_CONVERTER
from Sim.TextMapLoader import TextMapLoader
from base import bot_base
from base.client.generals import ChatUpdate
from base.client.map import MapBase, Tile
from bot_ek0x45 import EklipZBot
from BotModules.BotComms import BotComms
from BotModules.BotRendering import BotRendering
from BotModules import BotFfaKillGather

from Viewer.ViewerProcessHost import ViewerHost

FORCE_NO_VIEWER = False     # if you want the bot GUI to stop distracting you from work but you dont want to stop and restart all the bot shells with noUI, flip this flag and it will force the GUI off :)
FORCE_PRIVATE = False       # if you're making changes that are gonna break the bot and want to force it to only play in private rooms temporarily but dont want to kill all the shell loops, flip this flag, and it will keep restarting and wait for the flag to be flipped back before queuing again (except private games).


class BotHostBase(object):
    def __init__(
        self,
        name: str,
        placeMoveFunc: typing.Callable[[Tile, Tile, bool], None],
        pingTileFunc: typing.Callable[[Tile], None],
        sendChatFunc: typing.Callable[[str, bool], None],
        gameType: str,
        noUi: bool = True,
        alignBottom: bool = False,
        alignRight: bool = False,
        throw: bool = False,
        noLog: bool = False,
        useTestViewerPositions: bool = False,
        ctx: DefaultContext | None = None,
        mgr: SyncManager | None = None,
    ):
        """

        @param name:
        @param placeMoveFunc:
        @param gameType:
        @param noUi:
        @param alignBottom:
        @param alignRight:
        @param throw: whether to let exceptions from the bot throw, or just log them.
        (Generally throw in sim / tests, but not in game or else we dont write the bad map state etc)
        """
        self._name = name
        self._game_type = gameType

        self.place_move_func: typing.Callable[[Tile, Tile, bool], None] = placeMoveFunc

        self.ping_tile_func: typing.Callable[[Tile], None] = pingTileFunc

        self.send_chat_func: typing.Callable[[str, bool], None] = sendChatFunc

        self.eklipz_bot: EklipZBot = EklipZBot()
        self.has_viewer: bool = not FORCE_NO_VIEWER and not noUi

        self.align_bottom: bool = alignBottom
        self.align_right: bool = alignRight
        self._viewer: ViewerHost | None = None
        self.rethrow: bool = throw
        self.noLog: bool = noLog
        self.use_test_viewer_positions: bool = useTestViewerPositions
        self.ctx: DefaultContext | None = ctx
        self.mgr: SyncManager | None = mgr

        self.bot_client: typing.Any | None = None
        self._game_over_notified: bool = False

        self._chess_clock_start_holding_sent: bool = False
        self._chess_clock_stop_holding_sent: bool = False

    def run_viewer_loop(self):
        logbook.info("attempting to start viewer loop")
        self._viewer.start()

    # UnitTests/test_ViewerHostFailFast.py::test_has_viewer_exited_tracks_process_liveness
    # disables a dead renderer so later moves do not wait on its initialization or send path.
    def _disable_viewer_if_exited(self) -> None:
        """Disable a viewer process that exited without a user-requested close."""
        if (
                self.has_viewer
                and self._viewer is not None
                and self._viewer.has_viewer_exited()
                and self._viewer._closed_by_user is not True):
            logbook.error(
                f'VIEWER EXITED WITHOUT USER CLOSE '
                f'(closedByUser={self._viewer._closed_by_user}), '
                'disabling viewer for rest of game so moves are never blocked')
            self.has_viewer = False

    def make_move(self, currentMap: MapBase, updateReceivedTime: float):
        """
        Submit a move with automatic cyclic GC permanently disabled.

        Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
        automatic generational collections otherwise fire unpredictably in the middle of move
        selection. The matching manual collection happens in _make_move_with_gc_disabled after
        the move has been sent and the txtmap has been written. gc.disable() is idempotent;
        automatic collection deliberately stays off for the lifetime of the bot process.
        """
        gc.disable()
        self._make_move_with_gc_disabled(currentMap, updateReceivedTime)

    def _make_move_with_gc_disabled(self, currentMap: MapBase, updateReceivedTime: float):
        """Execute the ordinary move submission path while the caller has automatic GC disabled."""
        # todo most of this logic / timing / whatever should move into EklipZbot...
        timer: PerformanceTimer = self.eklipz_bot.perf_timer
        now = (time.time_ns() / NS_CONVERTER)
        diff = now - updateReceivedTime

        if currentMap.is_chess_clock:
            logbook.info(f'CHESS CLOCK receiving turn {currentMap.turn}, update diff {diff:.5f}, (now {now:.5f} - updateReceivedTime {updateReceivedTime:.5f})')
        elif diff > 0.3:
            logbook.info(f'MISSED MOVE receiving turn {currentMap.turn}, update diff {diff:.5f}, (now {now:.5f} - updateReceivedTime {updateReceivedTime:.5f})')
            self.receive_update_no_move(currentMap, updateReceivedTime)
            return
        else:
            logbook.info(f'receiving turn {currentMap.turn}, update diff {diff:.5f}, (now {now:.5f} - updateReceivedTime {updateReceivedTime:.5f})')

        timer.record_update(currentMap.turn, updateReceivedTime)

        if not self.eklipz_bot.isInitialized:
            self.eklipz_bot.initialize_from_map_for_first_time(currentMap)
        # self.eklipz_bot._map = currentMap

        with timer.begin_move(currentMap.turn) as moveTimer:
            self._log_turn_start_map_identity_state(currentMap)

            if currentMap.is_chess_clock and self.bot_client is not None and not self._chess_clock_start_holding_sent:
                self.bot_client.send_start_holding_clear_moves()
                self.eklipz_bot.holding_clear_moves = True
                self._chess_clock_start_holding_sent = True

            if currentMap.is_chess_clock:
                move: Move | None = None
                try:
                    move = self.eklipz_bot.find_move(is_lag_move=False)
                except:
                    errMsg = traceback.format_exc()
                    self.eklipz_bot.viewInfo.add_info_line(f'ERROR: {errMsg}')
                    logbook.error(f'ERROR: IN EKBOT.find_move() turn {self.eklipz_bot._map.turn}:')
                    logbook.error(errMsg)
                    if self.rethrow:
                        raise

                if move is None:
                    self.eklipz_bot.viewInfo.add_info_line('Chess clock: no move returned')
                    logbook.info('Chess clock: no move returned')
            else:
                gap = timer.get_elapsed_since_update(currentMap.turn)
                quickTurn = gap > 0.05
                move: Move | None = None
                if gap > 0.15:
                    with moveTimer.begin_event(f'LAG GAP Init turn {currentMap.turn} - no move chance / dropped move'):
                        self.eklipz_bot.init_turn()
                        self.eklipz_bot.viewInfo.add_info_line(f'LAG GAP OF {gap:.4f}, SKIPPING MOVE :(')
                        matrix = MapMatrix(self.eklipz_bot._map, True, emptyVal=False)
                        self.eklipz_bot.viewInfo.add_map_zone(matrix, (255, 140, 0), alpha=60)
                else:
                    try:
                        move = self.eklipz_bot.find_move(is_lag_move=quickTurn)
                    except:
                        errMsg = traceback.format_exc()
                        self.eklipz_bot.viewInfo.add_info_line(f'ERROR: {errMsg}')
                        logbook.error(f'ERROR: IN EKBOT.find_move() turn {self.eklipz_bot._map.turn}:')
                        logbook.error(errMsg)
                        if self.rethrow:
                            raise

            if currentMap.is_chess_clock:
                duration = time.perf_counter() - moveTimer.move_beginning_time
            else:
                duration = timer.get_elapsed_since_update(currentMap.turn)
            self.eklipz_bot.viewInfo.lastMoveDuration = duration

            if move is not None:
                if move.source.army == 1 or move.source.army == 0 or move.source.player != self.eklipz_bot.general.player:
                    logbook.info(
                        f"!!!!!!!!! {move.source.x},{move.source.y} -> {move.dest.x},{move.dest.y} was a bad move from enemy / 1 tile!!!! This turn will do nothing :(")
                else:
                    with moveTimer.begin_event(f'Sending move {str(move)} to server'):
                        self.place_move_func(move.source, move.dest, move.move_half)
            elif currentMap.is_chess_clock and not self.eklipz_bot.holding_clear_moves:
                if self.bot_client is not None:
                    self.bot_client.send_clear_moves()

            tilePings = BotComms.get_queued_tile_pings(self.eklipz_bot)
            for tilePing in tilePings:
                self.ping_tile_func(tilePing)

            teamChatMessages = BotComms.get_queued_teammate_messages(self.eklipz_bot)
            for teamChatMessage in teamChatMessages:
                self.send_chat_func(teamChatMessage, True)

            allChatMessages = BotComms.get_queued_all_chat_messages(self.eklipz_bot)
            for allChatMessage in allChatMessages:
                self.send_chat_func(allChatMessage, False)

            if not self.eklipz_bot.no_file_logging:
                with moveTimer.begin_event(f'Dump {currentMap.turn}.txtmap to disk'):
                    self.save_txtmap(currentMap)

            # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
            # automatic GC stays disabled, so explicitly reclaim the cyclic per-turn garbage
            # only after the move has been sent and the txtmap has been written.
            # A full generation-2 collection scans every live object and measured 102.8ms on turn 150;
            # generation 0 contains the garbage created by this turn without re-scanning the whole heap.
            with moveTimer.begin_event(f'Manual GC after {currentMap.turn}.txtmap write'):
                gc.collect(0)

            self._disable_viewer_if_exited()
            if self.has_viewer and self._viewer is not None:
                with moveTimer.begin_event(f'Sorting perfevents for {currentMap.turn} update to Viewer'):
                    self.eklipz_bot.viewInfo.perfEvents.extend(moveTimer.get_events_organized_longest_to_shortest(limit=30, indentSize=2))
                with moveTimer.begin_event(f'Sending turn {currentMap.turn} update to Viewer'):
                    # self.eklipz_bot.viewInfo.perfEvents.extend(moveTimer.get_events_organized_longest_to_shortest(limit=40, indentSize=2))
                    self._viewer.send_update_to_viewer(self.eklipz_bot.viewInfo, currentMap, currentMap.complete)

            logbook.info(f'MOVE {currentMap.turn} TIMINGS:\r\n' + '\r\n'.join(moveTimer.get_events_organized_longest_to_shortest(limit=1000, indentSize=3)))
            ArmyAnalyzer.dump_times()
            ArmyAnalyzer.reset_times()
            self.eklipz_bot._map.distance_mapper.dump_times()
            self.eklipz_bot._map.distance_mapper.reset_times()

            with moveTimer.begin_event(f'Main thread check for pygame exit'):
                if self.is_viewer_closed_by_user():
                    currentMap.complete = True
                    currentMap.result = False
                    self.notify_game_over()

    def receive_update_no_move(self, currentMap: MapBase, updateReceivedTime: float):
        if currentMap.is_chess_clock:
            return

        timer: PerformanceTimer = self.eklipz_bot.perf_timer

        timer.record_update(currentMap.turn, updateReceivedTime)

        if not self.eklipz_bot.isInitialized:
            self.eklipz_bot.initialize_from_map_for_first_time(currentMap)
        # self.eklipz_bot._map = currentMap

        with timer.begin_move(currentMap.turn) as moveTimer:
            self._log_turn_start_map_identity_state(currentMap)
            try:
                with moveTimer.begin_event(f'Init turn {currentMap.turn} - no move chance / dropped move'):
                    self.eklipz_bot.init_turn()
            except:
                errMsg = traceback.format_exc()
                self.eklipz_bot.viewInfo.add_info_line(f'ERROR: {errMsg}')
                logbook.error('ERROR: IN EKBOT.init_turn():')
                logbook.error(errMsg)
                if self.rethrow:
                    raise

            duration = timer.get_elapsed_since_update(currentMap.turn)
            self.eklipz_bot.viewInfo.lastMoveDuration = duration
            self.eklipz_bot.viewInfo.add_info_line(f'Missed move chance turn {currentMap.turn}')
            matrix = MapMatrix(self.eklipz_bot._map, True, emptyVal=False)
            self.eklipz_bot.viewInfo.add_map_zone(matrix, (255, 70, 0), alpha=60)

            if not self.eklipz_bot.no_file_logging:
                with moveTimer.begin_event(f'Dump {currentMap.turn}.txtmap to disk'):
                    self.save_txtmap(currentMap)

            self._disable_viewer_if_exited()
            if self.has_viewer and self._viewer is not None:
                # with moveTimer.begin_event(f'Prep vi for render {currentMap.turn}'):
                #     self.eklipz_bot.prep_view_info_for_render(None)
                with moveTimer.begin_event(f'Sending turn {currentMap.turn} update to Viewer (no move)'):
                    BotRendering.prep_view_info_for_render(self.eklipz_bot, None)
                    self.eklipz_bot.viewInfo.perfEvents.extend(moveTimer.get_events_organized_longest_to_shortest(limit=30, indentSize=2))
                    self._viewer.send_update_to_viewer(self.eklipz_bot.viewInfo, currentMap, currentMap.complete)

            with moveTimer.begin_event(f'Main thread check for pygame exit'):
                if self.is_viewer_closed_by_user():
                    currentMap.complete = True
                    currentMap.result = False
                    self.notify_game_over()

        # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
        # a full generation-2 collect scans every tracked object for 80-100ms on midgame boards.
        # Collect only the newest per-turn cycles here; automatic generational GC still reclaims older cycles.
        if self.has_viewer:
            gc.collect(0)

    def _log_turn_start_map_identity_state(self, currentMap: MapBase):
        """
        Logs player/general identity state at the beginning of a turn to diagnose map/player index corruption.
        """
        logbook.info(f'TURN_START_IDENTITY turn={currentMap.turn} map.player_index={currentMap.player_index}')
        for generalIndex, generalTile in enumerate(currentMap.generals):
            if generalTile is None:
                # Log noise: ~1.2% of a live game log was 16 'gIdx N = None' lines per turn. Uncomment when debugging general identity.
                # logbook.info(f'TURN_START_IDENTITY gIdx {generalIndex} = None')
                pass
            else:
                logbook.info(f'TURN_START_IDENTITY gIdx {generalIndex} = {generalTile.x},{generalTile.y} p{generalTile.player}')

        logbook.info(f'TURN_START_IDENTITY player_index_by_color={currentMap._player_index_by_color}')
        for player in currentMap.players:
            score = currentMap.scores[player.index]
            playerGeneral = player.general
            if playerGeneral is None:
                playerGeneralText = 'None'
            else:
                playerGeneralText = f'{playerGeneral.x},{playerGeneral.y} p{playerGeneral.player}'
            logbook.info(
                f'TURN_START_IDENTITY player {player.index} team={player.team} dead={player.dead} '
                f'scoreTotal={score.total} scoreTiles={score.tiles} scoreDead={score.dead} '
                f'general={playerGeneralText}'
            )

    def save_txtmap(self, map: MapBase):
        if self.noLog and DebugHelper.IS_RUNNING_UNIT_TESTS:
            return
        try:
            try:
                mapStr = TextMapLoader.dump_map_to_string(map)
            except:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                lines = traceback.format_exception(exc_type, exc_value, exc_traceback)

                logbook.info(f'failed to dump map, {lines}')
                mapStr = f'failed to dump map, {lines}'

            ekBotData = BotRendering.dump_turn_data_to_string(self.eklipz_bot)

            mapStr = f'{mapStr}\n{ekBotData}'

            mapFilePath = "{}//{}.txtmap".format(self.eklipz_bot.logDirectory, map.turn)

            with open(mapFilePath, 'w') as mapFile:
                mapFile.write(mapStr)
        except:
            logbook.error(traceback.format_exc())

    def initialize_viewer(self, skip_file_logging: bool = False, onClick: typing.Callable[[Tile, bool], None] | None = None):
        window_title = f'{self._game_type} {self._name.split("_")[-1]}'
        if self._game_type == 'test':
            window_title = self.get_test_name_from_stack()
        self._viewer = ViewerHost(window_title, alignTop=not self.align_bottom, alignLeft=not self.align_right, useTestPositions=self.use_test_viewer_positions, useConfigTestAlignment=self.use_test_viewer_positions, noLog=skip_file_logging, onClick=onClick, ctx=self.ctx, mgr=self.mgr)

    def is_viewer_closed_by_user(self) -> bool:
        if self.has_viewer and self._viewer is not None and self._viewer.check_viewer_closed_by_user():
            return True
        return False

    def is_viewer_closed(self) -> bool:
        if self.has_viewer and self._viewer is not None and self._viewer.check_viewer_closed():
            return True
        return False

    def check_for_viewer_events(self):
        if self.has_viewer and self._viewer is not None and self._viewer.check_viewer_closed():
            self._viewer.handle_viewer_events()

    def notify_game_over(self):
        # UnitTests/test_BotHost.py::BotHostLifecycleTests.test_game_over_notification_is_idempotent:
        # Game end can be reached through both the websocket result path and the host run loop returning;
        # viewer shutdown side effects must happen only once no matter how many of those paths fire.
        if self._game_over_notified:
            return
        self._game_over_notified = True

        # UnitTests/test_BotHost.py::BotHostLifecycleTests.test_game_over_before_first_map_closes_viewer_without_final_update:
        # Queue cancellation and websocket startup failures can end the client before the first map exists;
        # that lifecycle still owns viewer cleanup but must not invent a final frame for a game that never started.
        current_map = self.eklipz_bot._map
        if current_map is not None:
            current_map.complete = True
        # Close the FFA kill-gather feature's private WRP worker so no process leaks.
        BotFfaKillGather.shutdown(self.eklipz_bot)
        if self.has_viewer and self._viewer is not None:
            if current_map is not None:
                self._viewer.send_update_to_viewer(
                    self.eklipz_bot.viewInfo,
                    current_map,
                    isComplete=True)
            self._viewer.kill()

    def handle_chat_message(self, chatUpdate: ChatUpdate):
        BotComms.notify_chat_message(self.eklipz_bot, chatUpdate)

    def handle_tile_ping(self, pingedTile: Tile):
        BotComms.notify_tile_ping(self.eklipz_bot, pingedTile)

    def get_test_name_from_stack(self) -> str:
        """
        Extracts the test name from the current call stack by looking for a function name starting with 'test_'.
        Returns the test name if found, otherwise returns 'Unknown Test'.
        """
        stack = inspect.stack()
        for frame_info in stack:
            func_name = frame_info.function
            if func_name.startswith('test_'):
                return func_name
        return 'Unknown Test'


class BotHostLiveServer(BotHostBase):
    def __init__(
            self,
            name: str,
            gameType: str,
            roomId: str | None,
            userId: str | None,
            isPublic: bool,
            noUi: bool,
            alignBottom: bool,
            alignRight: bool,
            noLog: bool,
            noTextLog: bool = False,
            ctx: DefaultContext | None = None,
            mgr: SyncManager | None = None,
            server: str | None = None
    ):
        super().__init__(name, self.place_move, self.ping_server_tile, self.send_server_chat, gameType, noUi, alignBottom, alignRight, noLog=noLog, ctx=ctx, mgr=mgr)

        if FORCE_PRIVATE and self._game_type != 'private':
            raise AssertionError('Bot forced private only for the moment')

        # also creates the viewer, for now. Need to move that out to view sim games
        self.bot_client = bot_base.GeneralsClientHost(
            self.make_move,
            self.receive_update_no_move,
            handleChatMessage=self.handle_chat_message,
            handleTilePing=self.handle_tile_ping,
            name=self._name,
            userId=userId,
            gameType=self._game_type,
            privateRoomID=roomId,
            public_server=isPublic,
            server=server)

        self.eklipz_bot.clear_moves_func = self.bot_client.send_clear_moves
        self.eklipz_bot.stop_holding_clear_moves_func = self.bot_client.send_stop_holding_clear_moves
        self.eklipz_bot.surrender_func = self.bot_client.send_surrender

    # returns whether the placed move was valid
    def place_move(self, source: Tile, dest: Tile, move_half=False):
        if source.army == 1 or source.army == 0:
            logbook.info(
                f"BOT PLACED BAD MOVE! {source.x},{source.y} to {dest.x},{dest.y}. Will send anyway, i guess.")
        else:
            logbook.info(f"Placing move: {source.x},{source.y} to {dest.x},{dest.y}")
        self.bot_client.place_move(source, dest, move_half=move_half)

    def ping_server_tile(self, pingTile: Tile):
        self.bot_client.ping_tile(pingTile)

    def send_server_chat(self, chatMessage: str, teamChat: bool):
        self.bot_client.send_chat(chatMessage, teamChat)

    # consumes main thread until game complete
    def run(self):
        addlThreads = []

        # Start Game Viewer
        if self.has_viewer:
            logbook.info("attempting to initialize viewer")
            self.initialize_viewer()
            self.run_viewer_loop()

        logbook.info("attempting to run bot_client")
        try:
            self.bot_client.run(addlThreads)
        except KeyboardInterrupt:
            logbook.info('keyboard interrupt received, killing viewer if any')
            self.notify_game_over()
        except:
            logbook.info('unknown error occurred in bot_client.run(), notifying game over. Error was:')
            logbook.info(traceback.format_exc())

            self.notify_game_over()
        else:
            # UnitTests/test_BotHost.py::BotHostLifecycleTests.test_normal_bot_client_return_notifies_game_over:
            # Normal game results make bot_client.run return without raising; that path still must publish the
            # final frame/completion sentinel and shut down viewer-side workers instead of leaving os._exit to kill them.
            self.notify_game_over()


def run_bothost(name, gameType, roomId, userId, isPublic, noUi, alignBottom, alignRight, noLog: bool = False, noTextLog: bool = False, server: str | None = None):
    loggingProc = None
    mgr = None
    ctx: DefaultContext = multiprocessing.get_context('spawn')
    # if not noLog:
    import BotLogging
    mgr = ctx.Manager()
    queue = mgr.Queue(-1)
    level = logbook.INFO
    if noLog or noTextLog:
        level = logbook.ERROR

    BotLogging.set_up_logger(level, queue=queue)

    loggingProc = ctx.Process(target=BotLogging.run_log_output_process, args=[BotLogging.LOGGING_QUEUE, level], daemon=True)

    loggingProc.start()

    def signal_handler(sig, frame):
        if loggingProc is not None:
            # loggingProc.join()
            loggingProc.kill()
        print('You pressed Ctrl+C!')
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)

    try:
        logbook.info("newing up bot host")
        host = BotHostLiveServer(name, gameType, roomId, userId, isPublic, noUi, alignBottom, alignRight, noLog=noLog, noTextLog=noTextLog, ctx=ctx, mgr=mgr, server=server)

        logbook.info("running bot host")
        host.run()
    finally:
        print('Ended!')
        if loggingProc is not None:
            loggingProc.join(1.5)
            loggingProc.kill()
        print('logger kilt')


if __name__ == '__main__':
    # raise AssertionError("stop")
    parser = argparse.ArgumentParser()
    parser.add_argument('-name', metavar='str', type=str, default='helpImAlive2',
                        help='Name of Bot')
    parser.add_argument('-userID', metavar='str', type=str, default='--',
                        help='User ID to use')
    parser.add_argument('-g', '--gameType', metavar='str', type=str,
                        choices=["private", "custom", "1v1", "ffa", "team", "bigteam"],
                        default="private", help='Game Type: private, custom, 1v1, ffa, team, or bigteam')
    parser.add_argument('-roomID', metavar='str', type=str, default="testing", help='Private Room ID (optional)')
    # parser.add_argument('--roomID', metavar='str', type=str, help='Private Room ID (optional)')
    parser.add_argument('--right', action='store_true')
    parser.add_argument('--bottom', action='store_true')
    parser.add_argument('--no-ui', action='store_true', help="Hide UI (no game viewer)")
    parser.add_argument('--no-log', action='store_true', help="Skip all logging")
    parser.add_argument('--no-text-log', action='store_true', help="Skip bot text logging but keep txtmaps and PNGs")
    # UnitTests/test_ServerSelection.py::test_every_parser_accepts_server_and_defaults_to_bot
    server_group = parser.add_mutually_exclusive_group()
    server_group.add_argument(
        '-server', '--server', choices=('local', 'bot', 'na'), default='bot',
        help='Server destination (default: bot)')
    server_group.add_argument(
        '--public', dest='server', action='store_const', const='na',
        help='Compatibility alias for -server na')
    args = vars(parser.parse_args())

    name: str = args['name']
    userId: str | None = args['userID']
    if userId == '--':
        userId = None
    gameType: str = args['gameType']
    roomId = args['roomID']
    isPublic: bool = args['server'] == 'na'
    noUi = args['no_ui']
    noLog = args['no_log']
    noTextLog = args['no_text_log']
    alignBottom: bool = args['bottom']
    alignRight: bool = args['right']

    run_bothost(name, gameType, roomId, userId, isPublic, noUi, alignBottom, alignRight, noLog, noTextLog, server=args['server'])
