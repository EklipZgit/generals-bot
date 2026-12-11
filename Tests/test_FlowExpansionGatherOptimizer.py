"""Behavioral tests for BehaviorAlgorithms/FlowExpansionGatherOptimizer.py.

order_flow_expansion_gathers and prune_flow_expansion_gathers are exercised
directly on real txtmap fixtures; every emitted schedule is replayed through
GameSimulatorHost on a fresh authoritative map via FlowExpansionProof.
replay_flow_moves so submitted source/dest/half flags and exact end
(owner, army) are verified by the real simulator - no mocks.
"""

import unittest

from BehaviorAlgorithms.FlowExpansionGatherOptimizer import (
    FlowExpansionGatherSchedule,
    order_flow_expansion_gathers,
    prune_flow_expansion_gathers,
)
from FlowExpansionProof import ProofCoord, replay_flow_moves
from Models import Move
from TestBase import TestBase
from base.client.tile import Tile


class FlowExpansionGatherOptimizerTests(TestBase):
    """Direct gather-router calls on real txtmap fixtures."""

    @staticmethod
    def _map_data(width: int, height: int, cells: dict[tuple[int, int], str]) -> str:
        cells = dict(cells)
        free = [(x, y) for y in range(height) for x in range(width) if (x, y) not in cells]
        assert len(free) >= 2, 'fixture map needs two free cells for generals'
        cells[free[0]] = 'aG1'
        cells[free[1]] = 'bG1'
        border = '|' + '    |' * width
        rows = [border]
        for y in range(height):
            rows.append(''.join(cells.get((x, y), '').ljust(5) for x in range(width)))
        rows.append(border)
        return '\n'.join(rows) + '\nbot_target_player=1\n'

    def _load(self, mapData: str):
        return self.load_map_and_generals_from_string(mapData, turn=100, fill_out_tiles=False)

    @staticmethod
    def _can_enter_all(_src: Tile, _dst: Tile) -> bool:
        return True

    @staticmethod
    def _sig(m: Move) -> tuple[int, int, int, int, bool]:
        return (m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)

    def _schedule(self, mapData: str, route_coords: tuple[tuple[ProofCoord, ...], ...],
                  unused: tuple[ProofCoord, ...] = (),
                  crossing: tuple[ProofCoord, ...] = ()):
        """Build route_paths Move geometry on the analysis map and route gathers."""
        map, general, _enemy = self._load(mapData)
        player = general.player
        route_paths = tuple(
            tuple(Move(map.At(a[0], a[1]), map.At(b[0], b[1]))
                  for a, b in zip(seg, seg[1:]))
            for seg in route_coords)
        unused_friendly = {map.GetTile(x, y) for x, y in unused}
        crossing_friendly = {map.GetTile(x, y) for x, y in crossing}
        for t in (set(unused_friendly) | set(crossing_friendly)):
            t.visible = True
        schedule = order_flow_expansion_gathers(
            player, route_paths, unused_friendly, crossing_friendly,
            lambda t: t.army, self._can_enter_all)
        return map, player, schedule

    def _replay(self, mapData: str, schedule: FlowExpansionGatherSchedule,
                expected: dict[ProofCoord, tuple[int, int]]):
        truth, general, _enemy = self._load(mapData)
        player = general.player
        moves = [Move(truth.At(m.source.x, m.source.y), truth.At(m.dest.x, m.dest.y),
                      m.move_half)
                 for m in schedule.moves]
        replay_flow_moves(self, truth, player, moves, expected)

    def test_donor_routes_before_anchor_capture(self):
        # (5,6)a5 is an unused friendly donor feeding anchor (5,5)a1; without
        # the gather (5,5) cannot capture the b1 spine, so the gather move must
        # run before launch.
        cells = {(5, 5): 'a1', (4, 5): 'b1', (3, 5): 'b1', (5, 6): 'a5'}
        mapData = self._map_data(9, 9, cells)
        _map, _p, schedule = self._schedule(
            mapData, (((5, 5), (4, 5), (3, 5)),), unused=((5, 6),))
        sig = [self._sig(m) for m in schedule.moves]
        self.assertEqual([
            (5, 6, 5, 5, False),
            (5, 5, 4, 5, False),
            (4, 5, 3, 5, False),
        ], sig)
        # gather chain is its own leading segment, capture spine follows.
        self.assertEqual(2, len(schedule.paths))
        self.assertEqual([(5, 6, 5, 5, False)],
                         [self._sig(m) for m in schedule.paths[0]])
        self._replay(mapData, schedule, {
            (5, 6): (_p, 1), (5, 5): (_p, 1), (4, 5): (_p, 1), (3, 5): (_p, 1)})

    def test_prune_removes_dead_gather_closure_and_backstop(self):
        # Two stacked own->own gather segments feed a spine whose hostile
        # target is unreachable (missing_army>0).  With allowance 3 the
        # (5,7)->(5,6)->(5,5) closure contributes 4+4=8? -> assert actual.
        cells = {(5, 5): 'a1', (4, 5): 'b1', (3, 5): 'b1',
                 (5, 6): 'a5', (5, 7): 'a5'}
        mapData = self._map_data(9, 9, cells)
        map, general, _e = self._load(mapData)
        player = general.player
        # Hand-build a schedule: feeder (5,7)->(5,6), gather (5,6)->(5,5),
        # then the capture spine.
        def mv(a, b):
            return Move(map.At(*a), map.At(*b))
        cap = (mv((5, 5), (4, 5)), mv((4, 5), (3, 5)))
        g1 = (mv((5, 7), (5, 6)),)
        g2 = (mv((5, 6), (5, 5)),)
        sched = FlowExpansionGatherSchedule(
            paths=(g1, g2, cap), moves=g1 + g2 + cap)
        # missing_army=1 (one planned hostile target uncaptured), allowance=9:
        # closure contribution = (5-1)+(5-1)=8 < 9 -> both gather segs pruned,
        # leaving only the capture spine (now underfunded but is_affordable
        # is the caller's projection gate; here we assert pruning shape).
        out = prune_flow_expansion_gathers(
            sched, player, missing_army=1, allowance=9,
            army_at=lambda t: t.army, is_affordable=lambda _m: True)
        self.assertEqual(1, len(out.paths))
        self.assertEqual([self._sig(m) for m in cap],
                         [self._sig(m) for m in out.moves])
        # Backstop: is_affordable=False must keep every segment.
        kept = prune_flow_expansion_gathers(
            sched, player, missing_army=1, allowance=9,
            army_at=lambda t: t.army, is_affordable=lambda _m: False)
        self.assertEqual(3, len(kept.paths))
        # Strict "less than": the g2+g1 closure contributes 8 which is NOT <
        # allowance 8, so g2 survives; the cheaper g1 feeder alone (contrib 4)
        # is then pruned on its own reverse-scan pass, leaving g2+cap.
        strict = prune_flow_expansion_gathers(
            sched, player, missing_army=1, allowance=8,
            army_at=lambda t: t.army, is_affordable=lambda _m: True)
        self.assertEqual(2, len(strict.paths))
        self.assertEqual(
            [self._sig(m) for m in g2 + cap],
            [self._sig(m) for m in strict.moves])

    def test_junction_city_and_crossing_schedule(self):
        # Compact extended fixture: two feeder chains merge at junction donor
        # (6,5) before anchor (5,5); the (6,6) city source sorts its chain after
        # the city-free (8,5) chain under the (city_count, army, head) heap;
        # the dependent (6,5)->(5,5) junction move runs last of the gathers.
        # (4,5) is an owned target-side pass-through crossing anchor, so the
        # (4,6) crossing donor is inserted exactly before (4,5) departs, never
        # re-sorted ahead of the ordinary gathers.
        cells = {
            (5, 5): 'a1', (4, 5): 'a2', (3, 5): 'b1',
            (8, 5): 'a3', (7, 5): 'a2', (6, 5): 'a1',
            (6, 6): 'aC2', (6, 7): 'a3', (4, 6): 'a4',
        }
        mapData = self._map_data(12, 12, cells)
        _map, _p, schedule = self._schedule(
            mapData, (((5, 5), (4, 5), (3, 5)),),
            unused=((8, 5), (7, 5), (6, 5), (6, 6), (6, 7)),
            crossing=((4, 5), (4, 6)))
        sig = [self._sig(m) for m in schedule.moves]
        self.assertEqual([
            (8, 5, 7, 5, False), (7, 5, 6, 5, False),      # chain A (no city)
            (6, 7, 6, 6, False), (6, 6, 6, 5, False),      # chain B (city src)
            (6, 5, 5, 5, False),                          # junction onward dep
            (5, 5, 4, 5, False),                          # friendly prefix
            (4, 6, 4, 5, False),                          # crossing at anchor
            (4, 5, 3, 5, False),                          # capture departure
        ], sig)
        # Segmentation: 3 ordinary gathers + prefix + crossing + capture tail.
        self.assertEqual(6, len(schedule.paths))
        self.assertEqual({0, 1, 2, 4}, schedule.gather_indices)
        # paths flatten exactly to moves.
        self.assertEqual(sig, [self._sig(m) for p in schedule.paths for m in p])
        self._replay(mapData, schedule, {
            (8, 5): (_p, 1), (7, 5): (_p, 1), (6, 5): (_p, 1),
            (6, 6): (_p, 4), (6, 7): (_p, 1),
            (5, 5): (_p, 1), (4, 5): (_p, 1), (4, 6): (_p, 1),
            (3, 5): (_p, 10)})

    def test_split_segments_and_prefix_crossing(self):
        # Composer regression proof: route_paths arrives as FOUR geometry
        # segments - a friendly own->own trunk prefix, then a fork expressed
        # as half-main / full-side / main-tail continuations.  The composer
        # must (a) keep each original geometry segment as its own executable
        # path instead of merging the fork tail into one disconnected run,
        # and (b) insert the (5,6) crossing donor feeding crossing anchor
        # (5,5) immediately BEFORE (5,5)'s own->own prefix departure, not at
        # the tail after it already left.  Ordinary donors (9,5)/(7,6) run
        # before launch.
        cells = {
            (8, 5): 'a2', (7, 5): 'a2', (6, 5): 'a2', (5, 5): 'a2', (4, 5): 'a20',
            (5, 6): 'a4', (9, 5): 'a3', (7, 6): 'a3',
            (3, 5): 'b1', (4, 4): 'b1', (2, 5): 'b1',
        }
        mapData = self._map_data(13, 13, cells)
        map, general, _e = self._load(mapData)
        player = general.player

        def mv(a, b, half=False):
            return Move(map.At(*a), map.At(*b), half)

        route_paths = (
            (mv((8, 5), (7, 5)), mv((7, 5), (6, 5)),
             mv((6, 5), (5, 5)), mv((5, 5), (4, 5))),
            (mv((4, 5), (3, 5), True),),
            (mv((4, 5), (4, 4)),),
            (mv((3, 5), (2, 5)),),
        )
        unused_friendly = {map.GetTile(x, y) for x, y in ((9, 5), (7, 6))}
        crossing_friendly = {map.GetTile(x, y) for x, y in ((5, 5), (5, 6))}
        for t in (set(unused_friendly) | set(crossing_friendly)):
            t.visible = True
        schedule = order_flow_expansion_gathers(
            player, route_paths, unused_friendly, crossing_friendly,
            lambda t: t.army, self._can_enter_all)

        sig = [self._sig(m) for m in schedule.moves]
        self.assertEqual([
            (9, 5, 8, 5, False), (7, 6, 7, 5, False),   # ordinary gathers
            (8, 5, 7, 5, False),                        # prefix seg 0
            (7, 5, 6, 5, False), (6, 5, 5, 5, False),    # prefix seg 1
            (5, 6, 5, 5, False),                        # crossing at anchor
            (5, 5, 4, 5, False),                        # anchor prefix depart
            (4, 5, 3, 5, True),                         # half main fork
            (4, 5, 4, 4, False),                        # full side fork
            (3, 5, 2, 5, False),                        # main tail
        ], sig)
        # Nine executable segments: 2 ordinary gathers + 3 prefix cuts +
        # 1 crossing gather + 3 fork geometry segments kept separate.
        self.assertEqual(9, len(schedule.paths))
        self.assertEqual({0, 1, 4}, schedule.gather_indices)
        # The crossing donor is its own segment immediately before the
        # (5,5)->(4,5) prefix departure segment, never emitted at the tail.
        self.assertEqual([(5, 6, 5, 5, False)],
                         [self._sig(m) for m in schedule.paths[4]])
        self.assertEqual([(5, 5, 4, 5, False)],
                         [self._sig(m) for m in schedule.paths[5]])
        # The three fork legs stay distinct executable segments (indices 6-8)
        # instead of collapsing into one merged tail run.
        self.assertEqual([(4, 5, 3, 5, True)],
                         [self._sig(m) for m in schedule.paths[6]])
        self.assertEqual([(4, 5, 4, 4, False)],
                         [self._sig(m) for m in schedule.paths[7]])
        self.assertEqual([(3, 5, 2, 5, False)],
                         [self._sig(m) for m in schedule.paths[8]])
        self.assertEqual(sig, [self._sig(m) for p in schedule.paths for m in p])
        self._replay(mapData, schedule, {
            (9, 5): (player, 1), (7, 6): (player, 1),
            (8, 5): (player, 1), (7, 5): (player, 1), (6, 5): (player, 1),
            (5, 5): (player, 1), (5, 6): (player, 1), (4, 5): (player, 1),
            (3, 5): (player, 1), (4, 4): (player, 14), (2, 5): (player, 12)})

    def test_crossing_gather_waits_until_after_split(self):
        # Crossing-AFTER-split variant of test_split_segments_and_prefix_crossing:
        # the crossing anchor (2,5) departs only AFTER the fork's half-main and
        # full-side moves have both run, so its crossing donor (2,6)->(2,5) must
        # be inserted after both fork departures and immediately before the
        # anchor's own departure - never re-sorted ahead of the split.  Ordinary
        # donor (5,5)->(4,5) still gathers first.
        cells = {
            (4, 5): 'a12', (3, 5): 'b1', (4, 4): 'b1',
            (2, 5): 'a2', (2, 6): 'a4', (1, 5): 'b1',
            (5, 5): 'a3',
        }
        mapData = self._map_data(9, 9, cells)
        map, general, _e = self._load(mapData)
        player = general.player

        def mv(a, b, half=False):
            return Move(map.At(*a), map.At(*b), half)

        route_paths = (
            (mv((4, 5), (3, 5), True),),              # half main into b1
            (mv((4, 5), (4, 4)),),                   # full side into b1
            (mv((3, 5), (2, 5)), mv((2, 5), (1, 5))),  # main through crossing anchor
        )
        unused_friendly = {map.GetTile(x, y) for x, y in ((5, 5),)}
        crossing_friendly = {map.GetTile(x, y) for x, y in ((2, 5), (2, 6))}
        for t in (set(unused_friendly) | set(crossing_friendly)):
            t.visible = True
        schedule = order_flow_expansion_gathers(
            player, route_paths, unused_friendly, crossing_friendly,
            lambda t: t.army, self._can_enter_all)

        sig = [self._sig(m) for m in schedule.moves]
        self.assertEqual([
            (5, 5, 4, 5, False),   # ordinary gather first
            (4, 5, 3, 5, True),    # half main fork
            (4, 5, 4, 4, False),   # full side fork
            (3, 5, 2, 5, False),   # main into crossing anchor
            (2, 6, 2, 5, False),   # crossing donor before departure
            (2, 5, 1, 5, False),   # anchor departure capture
        ], sig)
        # Six executable segments: gather + half + side + main->crossing +
        # crossing donor + depart.  gather_indices marks only the two donors.
        self.assertEqual(6, len(schedule.paths))
        self.assertEqual({0, 4}, schedule.gather_indices)
        self.assertEqual([(5, 5, 4, 5, False)],
                         [self._sig(m) for m in schedule.paths[0]])
        self.assertEqual([(4, 5, 3, 5, True)],
                         [self._sig(m) for m in schedule.paths[1]])
        self.assertEqual([(4, 5, 4, 4, False)],
                         [self._sig(m) for m in schedule.paths[2]])
        self.assertEqual([(3, 5, 2, 5, False)],
                         [self._sig(m) for m in schedule.paths[3]])
        self.assertEqual([(2, 6, 2, 5, False)],
                         [self._sig(m) for m in schedule.paths[4]])
        self.assertEqual([(2, 5, 1, 5, False)],
                         [self._sig(m) for m in schedule.paths[5]])
        self.assertEqual(sig, [self._sig(m) for p in schedule.paths for m in p])
        self._replay(mapData, schedule, {
            (5, 5): (player, 1), (4, 5): (player, 1),
            (3, 5): (player, 1), (4, 4): (player, 5),
            (2, 6): (player, 1), (2, 5): (player, 1),
            (1, 5): (player, 8)})


if __name__ == '__main__':
    unittest.main()


# FlowExpansionGatherOptimizer baseline history
# 0f 5p 0ig 26-12-08 post flow expand route optimization
