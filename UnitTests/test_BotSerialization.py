from Army import Army
from BehaviorAlgorithms.LaunchPlanOption import CommittedFogLaunch, CommittedGatherBranch, FogLaunchContact, FogLaunchDeadline
from BotModules.BotRendering import BotRendering
from Models.Move import Move
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase


class BotSerializationTests(TestBase):
    """Direct bot resume-state round-trip coverage."""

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

    def _load_bot_on_open_map(self):
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=71,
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

    def test_last_moved_tiles_survive_txtmap_resume(self):
        gameMap, bot = self._load_bot_on_open_map()
        firstTile = bot._map.GetTile(1, 0)
        secondTile = bot._map.GetTile(2, 0)
        trackedTile = bot._map.GetTile(3, 0)
        firstTile.lastMovedTurn = 70
        secondTile.lastMovedTurn = 69
        trackedTile.lastMovedTurn = 70
        trackedArmy = Army(trackedTile, 'R')
        trackedArmy.value = 10
        trackedArmy.last_seen_turn = 71
        trackedArmy.last_moved_turn = 65
        bot.armyTracker.armies[trackedTile] = trackedArmy

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))

        self.assertIn('LastMovedTiles', resumeData)
        firstTile.lastMovedTurn = -1
        secondTile.lastMovedTurn = -1
        trackedTile.lastMovedTurn = -1
        bot.load_resume_data(resumeData)

        self.assertEqual(70, firstTile.lastMovedTurn,
            'tile movement recency is cross-turn decision state and must resume from LastMovedTiles')
        self.assertEqual(69, secondTile.lastMovedTurn)
        self.assertEqual(
            70,
            trackedTile.lastMovedTurn,
            'the authoritative tile timestamp must override the legacy army.last_moved_turn fallback')

    def test_fog_launch_restores_contact_and_exact_ordered_segment(self) -> None:
        _, bot = self._load_bot_on_open_map()
        moves = [Move(bot._map.At(1, 0), bot._map.At(2, 0)),
                 Move(bot._map.At(2, 1), bot._map.At(2, 0)),
                 Move(bot._map.At(2, 0), bot._map.At(3, 0))]
        contact = FogLaunchContact(79, 63, 1, len(moves))
        bot.curPath = CommittedFogLaunch(moves, 11.0, contact)
        bot.fog_launch_deadline = FogLaunchDeadline(1, 76)
        resumeData = TextMapLoader.load_data_from_string(BotRendering.dump_turn_data_to_string(bot))
        bot.curPath = None
        bot.fog_launch_deadline = None
        bot.load_resume_data(resumeData)
        self.assertIsInstance(bot.curPath, CommittedFogLaunch)
        self.assertEqual(FogLaunchDeadline(1, 76), bot.fog_launch_deadline)
        self.assertEqual(contact, bot.curPath.contact)
        self.assertEqual((tuple(moves),), bot.curPath.flow_paths)
        self.assertEqual(moves[0], bot.curPath.get_first_move())

        legacyContact = FogLaunchContact(79, 63, 1, 1)
        bot.curPath = CommittedFogLaunch(moves, 11.0, legacyContact)
        resumeData = TextMapLoader.load_data_from_string(BotRendering.dump_turn_data_to_string(bot))
        bot.curPath = None
        bot.load_resume_data(resumeData)
        self.assertIsNone(bot.curPath, 'legacy prebaked gather-plus-march curPaths must re-bid instead of resuming')

    def test_gather_branch_restores_exact_ordered_segment(self) -> None:
        _, bot = self._load_bot_on_open_map()
        moves = (Move(bot._map.At(1, 0), bot._map.At(2, 0)),
                 Move(bot._map.At(2, 0), bot._map.At(3, 0)))
        bot.curPath = CommittedGatherBranch(moves)
        resumeData = TextMapLoader.load_data_from_string(BotRendering.dump_turn_data_to_string(bot))
        bot.curPath = None
        bot.load_resume_data(resumeData)
        self.assertIsInstance(bot.curPath, CommittedGatherBranch)
        self.assertEqual((moves,), bot.curPath.flow_paths)
