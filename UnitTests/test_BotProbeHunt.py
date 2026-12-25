from types import SimpleNamespace

from BotModules import BotProbeHunt
from TestBase import TestBase


class ProbeHuntTests(TestBase):
    def test_committed_probe_needs_enough_army_to_reach_fog(self) -> None:
        """A committed probe cannot spend its final moving army before reaching fog."""

        def run_case(source_army: int):
            cells = ['aG1', 'a2', '', '', 'bG1']
            row = ''.join(cell.ljust(5) for cell in cells)
            raw = (
                '|' + '    |' * 5 + '\n'
                + row + '\n'
                + '|' + '    |' * 5 + '\n'
                + 'turn=10\nplayer_index=0\nbot_target_player=1\n'
            )
            map, general, enemy_general = self.load_map_and_generals_from_string(
                raw, turn=10, player_index=0, fill_out_tiles=False)
            source = map.At(1, 0)
            transit = map.At(2, 0)
            waypoint = map.At(3, 0)
            source.army = source_army
            transit.discovered = True
            waypoint.discovered = False
            lines = []
            bot = SimpleNamespace(
                _map=map,
                general=general,
                is_all_in_losing=True,
                targetPlayer=enemy_general.player,
                armyTracker=SimpleNamespace(armies={}),
                viewInfo=SimpleNamespace(add_info_line=lines.append),
            )
            state = BotProbeHunt.ProbeHuntState()
            state.target_tile_index = waypoint.tile_index
            move = BotProbeHunt._get_probe_move_from(bot, source, state, set())
            return move, source, transit

        with self.subTest(army=2):
            move, source, transit = run_case(2)
            self.assertIsNone(move)

        with self.subTest(army=4):
            move, source, transit = run_case(4)
            self.assertIsNotNone(move)
            self.assertEqual(source, move.source)
            self.assertEqual(transit, move.dest)
