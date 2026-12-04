import typing

from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotRendering import BotRendering
from bot_ek0x45 import EklipZBot
from Models.Move import Move
from Models.GatherTreeNode import GatherTreeNode
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase


class GatherLeafMoveTrackingTests(TestBase):
    """Pure state-machine coverage for cross-turn gather-leaf continuation tracking."""

    def __init__(self, methodName: str = ...) -> None:
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    @staticmethod
    def _build_map_text() -> str:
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

    def _load_bot_on_open_map(self) -> typing.Tuple[MapBase, EklipZBot]:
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
        bot.skip_leaf_gather_move_update_for_resume = False
        bot.last_leaf_moves.clear()
        bot.last_leaf_gather_move = None
        return gameMap, bot

    @staticmethod
    def _move(bot: EklipZBot, sourceX: int, sourceY: int, destX: int, destY: int, moveHalf: bool = False) -> Move:
        return Move(bot._map.GetTile(sourceX, sourceY), bot._map.GetTile(destX, destY), moveHalf)

    def test_played_gather_leaf_move_becomes_last_leaf_gather_move(self):
        _, bot = self._load_bot_on_open_map()
        candidate = self._move(bot, 1, 0, 2, 0)
        actual = self._move(bot, 1, 0, 2, 0, moveHalf=True)
        bot.last_leaf_moves.append(candidate)
        bot._map.turn = 201
        bot.history.move_history[200] = [actual]

        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIs(candidate, bot.last_leaf_gather_move, 'source/dest match must ignore move_half')
        self.assertEqual([], bot.last_leaf_moves)

    def test_unplayed_gather_leaf_move_does_not_become_last_leaf_gather_move(self):
        _, bot = self._load_bot_on_open_map()
        candidate = self._move(bot, 1, 0, 2, 0)
        actual = self._move(bot, 3, 0, 4, 0)
        bot.last_leaf_moves.append(candidate)
        bot._map.turn = 201
        bot.history.move_history[200] = [actual]

        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIsNone(bot.last_leaf_gather_move)
        self.assertEqual([], bot.last_leaf_moves)

    def test_non_gather_move_drops_last_leaf_gather_move(self):
        _, bot = self._load_bot_on_open_map()
        continuation = self._move(bot, 1, 0, 2, 0)
        nonGatherMoveOutOfContinuation = self._move(bot, 2, 0, 3, 0)
        bot.last_leaf_gather_move = continuation
        bot._map.turn = 201
        bot.history.move_history[200] = [nonGatherMoveOutOfContinuation]

        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIsNone(bot.last_leaf_gather_move)
        self.assertEqual([], bot.last_leaf_moves)

    def test_new_round_resets_last_leaf_gather_move(self):
        _, bot = self._load_bot_on_open_map()
        continuation = self._move(bot, 1, 0, 2, 0)
        bot.last_leaf_gather_move = continuation
        bot.last_leaf_moves.append(self._move(bot, 1, 0, 2, 0))
        bot._map.turn = 200
        bot.history.move_history[199] = [self._move(bot, 1, 0, 2, 0)]

        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIsNone(bot.last_leaf_gather_move)
        self.assertEqual([], bot.last_leaf_moves)

    def test_txtmap_resume_skip_preserves_state_on_cycle_start(self):
        _, bot = self._load_bot_on_open_map()
        continuation = self._move(bot, 1, 0, 2, 0)
        bot.last_leaf_gather_move = continuation
        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))

        bot.last_leaf_gather_move = None
        bot._map.turn = 200
        bot.load_resume_data(resumeData)
        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIsNotNone(
            bot.last_leaf_gather_move,
            'the serialized post-init input state is authoritative even when the txtmap turn is cycleTurn 0')
        self.assertFalse(bot.skip_leaf_gather_move_update_for_resume)

    def test_first_move_after_txtmap_resume_reconciles_on_next_turn(self):
        _, bot = self._load_bot_on_open_map()
        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        bot._map.turn = 200
        bot.load_resume_data(resumeData)
        BotGatherOps.update_last_leaf_gather_move(bot)
        self.assertFalse(bot.skip_leaf_gather_move_update_for_resume)

        candidate = self._move(bot, 1, 0, 2, 0)
        bot.last_leaf_moves.append(candidate)
        bot.history.move_history[200] = [self._move(bot, 1, 0, 2, 0)]
        bot._map.turn = 201
        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIs(candidate, bot.last_leaf_gather_move)
        self.assertEqual([], bot.last_leaf_moves)

    def test_last_leaf_gather_move_survives_txtmap_round_trip(self):
        _, bot = self._load_bot_on_open_map()
        continuation = self._move(bot, 1, 0, 2, 0)
        bot.last_leaf_gather_move = continuation

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        self.assertIn('bot_last_leaf_gather_move', resumeData)

        bot.last_leaf_gather_move = None
        bot.load_resume_data(resumeData)

        self.assertIsNotNone(bot.last_leaf_gather_move)
        self.assertEqual((1, 0), (bot.last_leaf_gather_move.source.x, bot.last_leaf_gather_move.source.y))
        self.assertEqual((2, 0), (bot.last_leaf_gather_move.dest.x, bot.last_leaf_gather_move.dest.y))
        self.assertTrue(bot.skip_leaf_gather_move_update_for_resume)

        BotGatherOps.update_last_leaf_gather_move(bot)

        self.assertIsNotNone(bot.last_leaf_gather_move, 'the first post-resume init must not drop the restored continuation')
        self.assertFalse(bot.skip_leaf_gather_move_update_for_resume)

    def test_continuation_leaf_set_only_contains_descendant_leaves(self):
        gameMap, bot = self._load_bot_on_open_map()
        rootNode = GatherTreeNode(gameMap.GetTile(3, 0), None)
        continuationNode = GatherTreeNode(gameMap.GetTile(2, 0), gameMap.GetTile(3, 0))
        outerLeafNode = GatherTreeNode(gameMap.GetTile(1, 0), gameMap.GetTile(2, 0))
        otherBranchLeafNode = GatherTreeNode(gameMap.GetTile(3, 1), gameMap.GetTile(3, 0))
        rootNode.children = [continuationNode, otherBranchLeafNode]
        continuationNode.children = [outerLeafNode]
        bot.last_leaf_gather_move = self._move(bot, 1, 0, 2, 0)

        continuationLeafIndices = BotGatherOps._get_last_leaf_continuation_tile_indices(bot, [rootNode])

        self.assertEqual({outerLeafNode.tile.tile_index}, continuationLeafIndices)
        self.assertNotIn(otherBranchLeafNode.tile.tile_index, continuationLeafIndices)

    def test_continuation_leaf_set_contains_continuation_tile_when_it_is_leaf(self):
        gameMap, bot = self._load_bot_on_open_map()
        rootNode = GatherTreeNode(gameMap.GetTile(3, 0), None)
        continuationNode = GatherTreeNode(gameMap.GetTile(2, 0), gameMap.GetTile(3, 0))
        otherBranchLeafNode = GatherTreeNode(gameMap.GetTile(3, 1), gameMap.GetTile(3, 0))
        rootNode.children = [continuationNode, otherBranchLeafNode]
        bot.last_leaf_gather_move = self._move(bot, 1, 0, 2, 0)

        continuationLeafIndices = BotGatherOps._get_last_leaf_continuation_tile_indices(bot, [rootNode])

        self.assertEqual({continuationNode.tile.tile_index}, continuationLeafIndices)

    def test_continuation_leaf_set_empty_when_last_leaf_dest_not_in_tree(self):
        gameMap, bot = self._load_bot_on_open_map()
        rootNode = GatherTreeNode(gameMap.GetTile(3, 0), None)
        otherBranchLeafNode = GatherTreeNode(gameMap.GetTile(3, 1), gameMap.GetTile(3, 0))
        rootNode.children = [otherBranchLeafNode]
        bot.last_leaf_gather_move = self._move(bot, 1, 0, 2, 0)

        self.assertEqual(set(), BotGatherOps._get_last_leaf_continuation_tile_indices(bot, [rootNode]))

    def test_continuation_leaf_set_empty_when_last_leaf_dest_is_root(self):
        gameMap, bot = self._load_bot_on_open_map()
        rootNode = GatherTreeNode(gameMap.GetTile(2, 0), None)
        otherBranchLeafNode = GatherTreeNode(gameMap.GetTile(3, 1), gameMap.GetTile(2, 0))
        rootNode.children = [otherBranchLeafNode]
        bot.last_leaf_gather_move = self._move(bot, 1, 0, 2, 0)

        self.assertEqual(set(), BotGatherOps._get_last_leaf_continuation_tile_indices(bot, [rootNode]))
