import unittest.mock

from Behavior.ArmyInterceptionModels import ThreatBlockInfo
from BehaviorAlgorithms.WrpHuntOption import WrpHuntOption
from BotModules.BotRendering import BotRendering
from BotModules.BotStealthAllIn import BotStealthAllIn, StealthAllInState, StealthWrpJob
from BotModules.BotTargeting import BotTargeting
from ExpandUtils import find_optimal_expansion_path_to_move_first
from Models import Move
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase


class StealthAllInResumeTests(TestBase):
    """Round-trip the committed stealth/WRP route through txtmap serialization."""

    def __init__(self, methodName: str = ...) -> None:
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    @staticmethod
    def _build_map_text() -> str:
        """Open 7x7 map with generals at opposite corners."""
        rows = (
            'A......',
            '.......',
            '.......',
            '.......',
            '.......',
            '.......',
            '......B')
        tileTextByCell = {
            '.': '   ',
            'A': 'aG1',
            'B': 'bG1',
        }
        border = '|  ' * len(rows[0])
        mapRows = [''.join(tileTextByCell[cell] for cell in row) for row in rows]
        return '\n'.join((border, *mapRows, border, 'aTiles=1', 'bTiles=1'))

    def _load_bot_on_open_map(self):
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=1,
            player_index=0,
            respect_undiscovered=True)
        gameMap.resume_data = {}
        gameMap.resume_data_is_txtmap = False
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            botInitOnly=True)
        bot = self.get_debug_render_bot(simHost, gameMap.player_index)
        return gameMap, bot

    def test_committed_wrp_route_survives_txtmap_round_trip(self):
        """A committed route dumped mid-all-in resumes executing the remaining steps."""
        gameMap, bot = self._load_bot_on_open_map()
        # Committed routes always reference the bot's vision map (bot._map), which is what
        # load_resume_data parses tile coordinates against - not the simulator's true map.
        headTile = bot._map.GetTile(1, 0)
        midTile = bot._map.GetTile(2, 0)
        tailTile = bot._map.GetTile(3, 0)
        headTile.player = 0
        headTile.army = 50

        flankPath = Path()
        flankPath.add_next(headTile)
        committedRoute = Path()
        committedRoute.add_next(headTile)
        committedRoute.add_next(midTile)
        committedRoute.add_next(tailTile)

        bot.targetPlayer = 1
        bot.targetPlayerExpectedGeneralLocation = bot._map.GetTile(6, 5)
        bot.stealth_all_in = StealthAllInState(
            launch_tile=headTile,
            entry_tile=headTile,
            flank_path=flankPath,
            launch_turn=gameMap.turn,
            wrp_job=None,
            committed_route=committedRoute,
            committed_turn=gameMap.turn,
            last_route_move=None,
            used_normal_gather_fallback_turns=2,
            generation=3,
            is_undefendable_hunt=False,
            is_truncated_front=True,
            is_offensive_evasion=True)
        bot.stealth_all_in_generation = 7

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        self.assertIn('bot_stealth_committed_route', resumeData)
        self.assertIn('bot_stealth_is_truncated_front', resumeData)

        # Simulate loading a fresh bot from the txtmap: clear stealth state, then reload.
        bot.stealth_all_in = None
        bot.stealth_all_in_generation = 0
        bot.load_resume_data(resumeData)

        restored = bot.stealth_all_in
        self.assertIsNotNone(restored, 'committed WRP route did not resume from txtmap')
        self.assertEqual(
            [headTile, midTile, tailTile],
            restored.committed_route.tileList)
        self.assertIs(headTile, restored.launch_tile)
        self.assertIs(headTile, restored.entry_tile)
        self.assertEqual([headTile], restored.flank_path.tileList)
        self.assertEqual(gameMap.turn, restored.launch_turn)
        self.assertEqual(gameMap.turn, restored.committed_turn)
        self.assertEqual(3, restored.generation)
        self.assertEqual(7, bot.stealth_all_in_generation)
        self.assertEqual(2, restored.used_normal_gather_fallback_turns)
        self.assertFalse(restored.is_undefendable_hunt)
        self.assertTrue(restored.is_truncated_front)
        self.assertTrue(restored.is_offensive_evasion)
        self.assertIsNone(restored.wrp_job)
        self.assertIsNone(restored.last_route_move)

        # The resumed route must keep executing: the next committed move is head -> mid.
        move = BotStealthAllIn.get_committed_route_move(
            bot,
            threat=None,
            defense_critical_tiles=set(),
            king_kill_path=None,
            race_chance=0.0)
        self.assertIsNotNone(move)
        self.assertIs(headTile, move.source)
        self.assertIs(midTile, move.dest)
        self.assertEqual([midTile, tailTile], restored.committed_route.tileList)
        self.assertIn(
            f"STEALTH_ALLIN_ROUTE_MOVE turn={gameMap.turn} move={move} "
            f"remaining={restored.committed_route.length} replay=False",
            bot.viewInfo.infoLines)

    @staticmethod
    def _build_open_map_text(width: int, height: int) -> str:
        """Open rectangular map with generals at opposite corners."""
        rows = []
        for y in range(height):
            row = ''
            for x in range(width):
                if x == 0 and y == 0:
                    row += 'aG1'
                elif x == width - 1 and y == height - 1:
                    row += 'bG1'
                else:
                    row += '   '
            rows.append(row)
        border = '|  ' * width
        return '\n'.join((border, *rows, border, 'aTiles=1', 'bTiles=1'))

    def _load_bot_on_map(self, width: int, height: int, turn: int):
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_open_map_text(width, height),
            turn=turn,
            player_index=0,
            respect_undiscovered=True)
        gameMap.resume_data = {}
        gameMap.resume_data_is_txtmap = False
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            botInitOnly=True)
        bot = self.get_debug_render_bot(simHost, gameMap.player_index)
        return gameMap, bot

    def test_hunt_hysteresis_survives_txtmap_round_trip(self):
        """The undefendable-hunt hysteresis memory round-trips through txtmap serialization."""
        gameMap, bot = self._load_bot_on_open_map()
        bot.stealth_hunt_last_evaluation_turn = 182
        bot.stealth_hunt_last_evaluated_army = 58
        bot.stealth_hunt_last_evaluated_enemy_defense = 53

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        self.assertIn('bot_stealth_hunt_last_evaluation_turn', resumeData)
        self.assertIn('bot_stealth_hunt_last_evaluated_army', resumeData)
        self.assertIn('bot_stealth_hunt_last_evaluated_enemy_defense', resumeData)

        bot.stealth_hunt_last_evaluation_turn = -1
        bot.stealth_hunt_last_evaluated_army = 0
        bot.stealth_hunt_last_evaluated_enemy_defense = -1
        bot.load_resume_data(resumeData)

        self.assertEqual(182, bot.stealth_hunt_last_evaluation_turn)
        self.assertEqual(58, bot.stealth_hunt_last_evaluated_army)
        self.assertEqual(53, bot.stealth_hunt_last_evaluated_enemy_defense)

    def test_hunt_hysteresis_breaks_on_enemy_defense_drop_and_city_capture(self):
        """The 5-turn hysteresis skips quiet turns but breaks on defense collapse/city capture."""
        gameMap, bot = self._load_bot_on_map(7, 7, 100)
        bot.targetPlayer = 1
        bot.targetPlayerExpectedGeneralLocation = bot._map.GetTile(3, 3)

        def call_hunt():
            return BotStealthAllIn.get_undefendable_hunt_option(
                bot,
                threat=None,
                defense_critical_tiles=set(),
                turn_budget=50)

        # quiet board inside the hysteresis window: same defense, no city capture,
        # largest army (1) well under 58 * 1.2 -> skip, stamp untouched.
        bot.stealth_hunt_last_evaluation_turn = 98
        bot.stealth_hunt_last_evaluated_army = 58
        bot.stealth_hunt_last_evaluated_enemy_defense = 53
        with unittest.mock.patch.object(
                type(bot.opponent_tracker),
                'get_approximate_fog_army_risk',
                return_value=53), unittest.mock.patch.object(
                BotTargeting,
                'get_target_player_possible_general_location_tiles_sorted',
                return_value=[]):
            self.assertIsNone(call_hunt())
            self.assertEqual(
                98,
                bot.stealth_hunt_last_evaluation_turn,
                'quiet turn inside the hysteresis window must skip the evaluation')

            # a sharp enemy fog-defense drop (53 -> 7, the live t184 city capture collapse)
            # breaks the hysteresis even though our stack did not grow 1.2x.
            bot.stealth_hunt_last_evaluated_enemy_defense = 53
            with unittest.mock.patch.object(
                    type(bot.opponent_tracker),
                    'get_approximate_fog_army_risk',
                    return_value=7):
                self.assertIsNone(call_hunt())
            self.assertEqual(
                100,
                bot.stealth_hunt_last_evaluation_turn,
                'a >15% enemy defense drop must break the hysteresis')
            self.assertEqual(7, bot.stealth_hunt_last_evaluated_enemy_defense)

            # an enemy city capture this turn also breaks the hysteresis.
            bot.stealth_hunt_last_evaluation_turn = 98
            bot.stealth_hunt_last_evaluated_enemy_defense = 53
            bot._map.players[1].cityGainedTurn = 100
            self.assertIsNone(call_hunt())
            self.assertEqual(
                100,
                bot.stealth_hunt_last_evaluation_turn,
                'enemy cityGainedTurn == turn must break the hysteresis')

    def _seed_completed_hunt_job(
        self,
        bot,
        route_tiles,
        candidates,
        initial_army: int,
        submit_turn: int = -1,
    ) -> StealthWrpJob:
        job = StealthWrpJob(
            generation=1,
            start_tile_index=route_tiles[0].tile_index,
            done=True,
            result_tile_indexes=[tile.tile_index for tile in route_tiles],
            target_tile_indexes=[tile.tile_index for tile in candidates],
            initial_army=initial_army,
            time_limit=3.0,
            submit_turn=submit_turn)
        bot.stealth_hunt_job = job
        bot.stealth_hunt_target_player = 1
        return job

    def test_async_wrp_hunt_reanchors_when_stack_moved_along_route(self):
        """A completed async WRP job commits from the route step the stack marched to."""
        gameMap, bot = self._load_bot_on_map(10, 10, 100)
        visionMap = bot._map
        bot.targetPlayer = 1
        bot.targetPlayerExpectedGeneralLocation = visionMap.GetTile(3, 3)
        route_tiles = [visionMap.GetTile(x, 0) for x in range(3, 8)]
        candidates = [visionMap.GetTile(6, 0), visionMap.GetTile(7, 0), visionMap.GetTile(8, 0)]
        # the async job was submitted rooted at (3,0), but by completion the rest of the
        # turn pipeline already marched the 100-stack one step along the route to (4,0).
        route_tiles[0].player = 0
        route_tiles[0].army = 1
        route_tiles[1].player = 0
        route_tiles[1].army = 100
        job = self._seed_completed_hunt_job(bot, route_tiles, candidates, 100)
        bot.alt_en_gen_positions = [[], list(candidates)]

        with unittest.mock.patch.object(
                type(bot.opponent_tracker),
                'get_approximate_fog_army_risk',
                return_value=5):
            option = BotStealthAllIn.get_undefendable_hunt_option(
                bot,
                threat=None,
                defense_critical_tiles=set(),
                turn_budget=2)

        self.assertIsNotNone(option, 're-anchored hunt should certify a knapsack option')
        self.assertEqual(2, option.length)
        self.assertIsNone(bot.stealth_all_in, 'an offered hunt must not commit before selection')
        move = BotStealthAllIn.commit_hunt_option(bot, option)
        self.assertIsNotNone(move, 'committing the selected option should return a route move')
        self.assertIs(route_tiles[1], move.source)
        self.assertIs(route_tiles[2], move.dest)
        committed = bot.stealth_all_in
        self.assertIsNotNone(committed, 'the re-anchored hunt should have committed')
        self.assertNotIn(
            route_tiles[0],
            committed.committed_route.tileList,
            'the walked route step must be trimmed off the committed route')
        # committing already played the first step, so the head (4,0) is popped off the
        # remaining route - what matters is the walked shell (3,0) is nowhere in it.
        self.assertEqual(route_tiles[2:], committed.committed_route.tileList)

    def test_completed_hunt_rejects_new_defense_reservation(self):
        """A completed route is rejected when defense newly reserves any remaining tile."""
        for use_blocking_info in (False, True):
            with self.subTest(use_blocking_info=use_blocking_info):
                _, bot = self._load_bot_on_map(10, 10, 100)
                bot.targetPlayer = 1
                vision_map = bot._map
                route_tiles = [vision_map.GetTile(x, 0) for x in range(3, 8)]
                candidates = [vision_map.GetTile(7, 0), vision_map.GetTile(8, 0)]
                route_tiles[0].player = 0
                route_tiles[0].army = 100
                bot.alt_en_gen_positions = [[], candidates]
                self._seed_completed_hunt_job(bot, route_tiles, candidates, 100)

                defense_critical_tiles = set()
                if use_blocking_info:
                    bot.blocking_tile_info[route_tiles[3]] = ThreatBlockInfo(
                        route_tiles[3], amount_needed_to_block=1)
                else:
                    defense_critical_tiles = {route_tiles[3]}

                option = BotStealthAllIn.get_undefendable_hunt_option(
                    bot,
                    threat=None,
                    defense_critical_tiles=defense_critical_tiles,
                    turn_budget=2)

                self.assertIsNone(option)
                self.assertIsNone(bot.stealth_all_in)
                self.assertIn(
                    'WRP skip 6,0: route now reserved',
                    bot.viewInfo.infoLines)

    def test_reserved_hunt_launch_skips_search(self):
        """Defense can reserve the only qualifying stack before WRP does any work."""
        _, bot = self._load_bot_on_map(10, 10, 100)
        bot.targetPlayer = 1
        vision_map = bot._map
        launch = vision_map.GetTile(3, 0)
        launch.player = 0
        launch.army = 100
        bot.alt_en_gen_positions = [[], [vision_map.GetTile(7, 0), vision_map.GetTile(8, 0)]]
        generation_before = bot.stealth_all_in_generation

        option = BotStealthAllIn.get_undefendable_hunt_option(bot, None, {launch}, 10)

        self.assertIsNone(option)
        self.assertIsNone(bot.stealth_hunt_job)
        self.assertEqual(generation_before, bot.stealth_all_in_generation)
        self.assertIn('WRP skip 3,0: defense reserve', bot.viewInfo.infoLines)

    def test_packed_hunt_goes_before_expansion_but_after_city(self):
        """The first-move urgency tier ranks a packed hunt above expansion and below city capture."""
        _, bot = self._load_bot_on_map(10, 10, 100)
        vision_map = bot._map
        for tile in (vision_map.GetTile(3, 0), vision_map.GetTile(3, 2), vision_map.GetTile(3, 4)):
            tile.player = 0
            tile.army = 100
        vision_map.GetTile(4, 2).player = 1
        city_tile = vision_map.GetTile(4, 4)
        city_tile.player = 1
        city_tile.isCity = True

        hunt_route = Path.from_move(Move(vision_map.GetTile(3, 0), vision_map.GetTile(4, 0)))
        normal = Path.from_move(Move(vision_map.GetTile(3, 2), vision_map.GetTile(4, 2)))
        city = Path.from_move(Move(vision_map.GetTile(3, 4), city_tile))
        hunt = WrpHuntOption(hunt_route, 5, 1, False, 70, 20.0, 15, 86.0, 1)
        normal.econValue = 2.2
        city.econValue = 3.0

        def select(options):
            return find_optimal_expansion_path_to_move_first(
                vision_map,
                options,
                set(),
                set(),
                lambda option, negatives: option.econValue,
                5,
                0,
                [0],
                None)

        self.assertIs(hunt, select([normal, hunt]))
        self.assertIs(city, select([normal, hunt, city]))

    def test_async_wrp_hunt_reanchors_when_stack_moved_off_route(self):
        """A stack moved off the route bridges back on before the first unrevealed candidate."""
        gameMap, bot = self._load_bot_on_map(10, 10, 100)
        visionMap = bot._map
        route_tiles = [visionMap.GetTile(x, 0) for x in range(3, 8)]
        candidates = [visionMap.GetTile(7, 0), visionMap.GetTile(8, 0)]
        for candidate in candidates:
            candidate.discovered = False
        # the stack left the job start tile sideways: (3,0) is a 1-army shell and the
        # real 100-stack sits at (4,2), off the route row entirely.
        route_tiles[0].player = 0
        route_tiles[0].army = 1
        moved_tile = visionMap.GetTile(4, 2)
        moved_tile.player = 0
        moved_tile.army = 100
        job = self._seed_completed_hunt_job(bot, route_tiles, candidates, 100)

        wrp_path = Path()
        for tile in route_tiles:
            wrp_path.add_next(tile)
        army_tile, bridged_path = BotStealthAllIn._reanchor_hunt_route_to_moved_stack(
            bot,
            job,
            wrp_path,
            candidates,
            threat=None)

        self.assertIs(moved_tile, army_tile)
        bridged_tiles = bridged_path.tileList
        self.assertIs(moved_tile, bridged_tiles[0])
        self.assertIs(route_tiles[-1], bridged_tiles[-1])
        # (6,0), route index 3, is the first route tile adjacent to candidate (7,0).
        first_unrevealed_reveal_idx = 3
        joined_route_indexes = [
            idx for idx, tile in enumerate(route_tiles) if tile in bridged_tiles]
        self.assertTrue(joined_route_indexes, 'the bridge must rejoin the original route')
        first_join_route_idx = min(joined_route_indexes)
        self.assertLessEqual(
            first_join_route_idx,
            first_unrevealed_reveal_idx,
            'the bridge must rejoin at or before the first unrevealed candidate reveal')
        for tail_tile in route_tiles[first_unrevealed_reveal_idx:]:
            self.assertIn(
                tail_tile,
                bridged_tiles,
                'the post-join route tail covering the unrevealed candidates must survive')
