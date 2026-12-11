"""Segment-persistence proofs for flow-expansion gather+capture schedules.

Covers the phase-3 segment round trip: executable ``flow_paths`` segmentation is
derived into ``PersistedExpansionPlanOption.segment_starts`` (fifth serialize
section), survives ``serialize_persisted_options`` -> ``deserialize_persisted_options``
-> ``advance_and_revalue_options`` / ``restore_segmented_option``, and the shared
``classify_last_move`` decides whether the actually-submitted move consumed an
independent later segment head, invalidated the plan, or left it untouched.

Surviving moves are replayed through GameSimulatorHost on a fresh authoritative
map via FlowExpansionProof.replay_flow_moves so submitted move legality, sent-army,
capture, ownership and turn-bonus arithmetic are proven by the sim itself.
"""

import unittest

from BotModules.BotRendering import BotRendering
from BotModules.BotSerialization import BotSerialization
from BehaviorAlgorithms.ExpansionPlanPersistence import (
    PersistedExpansionPlanOption,
    ReinjectedPlanOption,
    advance_and_revalue_options,
    classify_last_move,
    deserialize_persisted_options,
    extract_persisted_option,
    restore_segmented_option,
    serialize_persisted_options,
)
from FlowExpansionProof import ProofCoord, replay_flow_moves
from MapMatrix import MapMatrix
from Models import Move
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


class FlowExpansionSegmentPersistenceTests(TestBase):
    """Segmented gather+capture schedule persistence proofs."""

    @staticmethod
    def _map_data(width: int, height: int, cells: dict[tuple[int, int], str]) -> str:
        """Build map text from typed (x, y) -> token cells on a 5-char pitch."""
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

    # proof: fixture geometry shared by the segment-persistence cases.  Two fork
    # legs off the a5 root (8,6) plus two independent single-tile donors, so the
    # committed schedule has four independent executable segment heads.
    _CELLS = {
        (8, 6): 'a5', (7, 6): 'b1', (8, 7): 'b1',
        (5, 5): 'a4', (5, 6): 'b1',
        (4, 4): 'a3', (4, 5): 'b1',
    }

    def _segmented_plan(self, map: MapBase, player: int) -> ReinjectedPlanOption:
        """Build a four-segment ReinjectedPlanOption on the shared fixture.

        Flat order is the submission order; each tuple is one executable segment
        (a gather/capture leg).  Segment heads are at flat indices 0,1,2,3 so a
        later donor head can be consumed without touching the fork legs.
        """
        m = lambda sx, sy, dx, dy, half=False: Move(
            map.At(sx, sy), map.At(dx, dy), half)
        # seg0 fork main (half), seg1 fork side (full), seg2 donor D1 (full),
        # seg3 donor D2 (full).  paths flatten exactly to the flat move list.
        seg0 = (m(8, 6, 7, 6, True),)
        seg1 = (m(8, 6, 8, 7),)
        seg2 = (m(5, 5, 5, 6),)
        seg3 = (m(4, 4, 4, 5),)
        paths = (seg0, seg1, seg2, seg3)
        moves = [mv for seg in paths for mv in seg]
        return ReinjectedPlanOption(
            moves, [], 20.0, 4, paths)

    def _round_trip(self, plan: ReinjectedPlanOption, turn: int = 100):
        """extract -> serialize -> deserialize a live segmented option."""
        opt = extract_persisted_option(plan, turn)
        self.assertIsNotNone(opt)
        self.assertTrue(opt.segment_starts)
        raw = serialize_persisted_options([opt])
        back = deserialize_persisted_options(raw)
        self.assertEqual(1, len(back))
        self.assertEqual(opt.segment_starts, back[0].segment_starts)
        self.assertEqual(opt.ordered_moves, back[0].ordered_moves)
        self.assertEqual(opt.half_move_indices, back[0].half_move_indices)
        return opt, back[0], raw

    # ------------------------------------------------------------------
    # Group 1: an independent LATER segment head is consumed in place.
    # ------------------------------------------------------------------

    def test_later_segment_head_advances_and_replays(self):
        mapData = self._map_data(10, 9, self._CELLS)
        map, general, _enemy = self._load(mapData)
        player = general.player
        plan = self._segmented_plan(map, player)
        _opt, rec, _raw = self._round_trip(plan)

        # The actually-submitted move is the independent later donor head
        # (5,5)->(5,6) at flat index 2 - NOT the first flat move.  The shared
        # classifier must match it as a segment head and pop only that segment.
        last = Move(map.At(5, 5), map.At(5, 6))
        match, invalid = classify_last_move(plan.flow_paths, last)
        self.assertFalse(invalid)
        self.assertEqual(2, match)

        out = advance_and_revalue_options(
            map, [rec], last, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(1, len(out))
        reinjected = out[0]
        # The donor head is gone; the two fork legs and the other donor survive
        # as three independent segments (the consumed segment leaves no stub).
        self.assertEqual(3, len(reinjected.get_move_list()))
        self.assertEqual(3, len(reinjected.flow_paths))
        flat = [(mv.source.x, mv.source.y, mv.dest.x, mv.dest.y, mv.move_half)
                for mv in reinjected.get_move_list()]
        self.assertNotIn((5, 5, 5, 6, False), flat)
        # The fork's half main departure keeps its half flag through revalue.
        self.assertTrue(reinjected.get_move_list()[0].move_half)

        # Rebuild the exact committed option (no revalue) and confirm the same
        # segmentation + half flags + delay round-trip for curPath restore.
        restored = restore_segmented_option(map, rec, required_delay=0)
        self.assertIsNotNone(restored)
        self.assertEqual(4, len(restored.get_move_list()))
        self.assertEqual(4, len(restored.flow_paths))
        self.assertTrue(restored.get_move_list()[0].move_half)
        self.assertFalse(restored.get_move_list()[1].move_half)

        # Replay the surviving three moves on a fresh authoritative map: the sim
        # resolves the fork's half/full split and both donor captures exactly.
        truth, general2, _e2 = self._load(mapData)
        p2 = general2.player
        replay_moves = [
            Move(truth.At(8, 6), truth.At(7, 6), True),
            Move(truth.At(8, 6), truth.At(8, 7), False),
            Move(truth.At(4, 4), truth.At(4, 5), False),
        ]
        replay_flow_moves(self, truth, p2, replay_moves, {
            (8, 6): (p2, 1), (7, 6): (p2, 1), (8, 7): (p2, 1),
            (4, 4): (p2, 1), (4, 5): (p2, 1)})

    # ------------------------------------------------------------------
    # Group 2: interior/terminal sources and wrong-half spends invalidate.
    # ------------------------------------------------------------------

    def test_nonhead_source_that_is_also_a_head_invalidates(self):
        # A move departing FROM a non-head tile invalidates the plan even when
        # that tile is also another segment's head source - the dependency that
        # was supposed to feed it never ran, so the branch cannot be trusted.
        mapData = self._map_data(10, 9, self._CELLS)
        map, general, _enemy = self._load(mapData)
        player = general.player
        plan = self._segmented_plan(map, player)
        _opt, rec, _raw = self._round_trip(plan)

        # Multi-tile segment: make seg2 a two-move chain so (5,6) is an interior
        # (non-head) source AND the terminal dest of seg2.  A move out of (5,6)
        # must invalidate even though (5,6) could head a hypothetical segment.
        m = lambda sx, sy, dx, dy, half=False: Move(map.At(sx, sy), map.At(dx, dy), half)
        chain = ReinjectedPlanOption(
            [m(5, 5, 5, 6), m(5, 6, 5, 7), m(8, 6, 7, 6, True), m(8, 6, 8, 7)],
            [], 20.0, 4,
            ((m(5, 5, 5, 6), m(5, 6, 5, 7)), (m(8, 6, 7, 6, True),), (m(8, 6, 8, 7),)))
        paths = chain.flow_paths
        # (5,6)->(5,7) departs from an interior non-head source -> invalid.
        interior = Move(map.At(5, 6), map.At(5, 7))
        match, invalid = classify_last_move(paths, interior)
        self.assertTrue(invalid)
        self.assertIsNone(match)
        # A move out of the terminal dest (5,7) also invalidates.
        terminal = Move(map.At(5, 7), map.At(5, 8))
        _m2, inv2 = classify_last_move(paths, terminal)
        self.assertTrue(inv2)

        _o2, rec2, _r2 = self._round_trip(chain)
        out = advance_and_revalue_options(
            map, [rec2], interior, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(0, len(out))

    def test_wrong_half_and_unrelated_subcases(self):
        mapData = self._map_data(10, 9, self._CELLS)
        map, general, _enemy = self._load(mapData)
        player = general.player
        plan = self._segmented_plan(map, player)
        _opt, rec, _raw = self._round_trip(plan)

        # Wrong-half: same coords as the seg0 half head (8,6)->(7,6) but full.
        # Spending army from that head with different half-ness invalidates.
        wrong_half = Move(map.At(8, 6), map.At(7, 6), False)
        _m, inv = classify_last_move(plan.flow_paths, wrong_half)
        self.assertTrue(inv)
        out_wrong = advance_and_revalue_options(
            map, [rec], wrong_half, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(0, len(out_wrong))

        # Unrelated: a move touching no plan tile leaves the option alone for
        # normal revaluation - it survives unadvanced (all four moves remain).
        unrelated = Move(map.At(0, 0), map.At(0, 1))
        _m3, inv3 = classify_last_move(plan.flow_paths, unrelated)
        self.assertFalse(inv3)
        self.assertIsNone(_m3)
        out_unrel = advance_and_revalue_options(
            map, [rec], unrelated, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(1, len(out_unrel))
        self.assertEqual(4, len(out_unrel[0].get_move_list()))

    # ------------------------------------------------------------------
    # Serialization shape: fifth section, legacy 3/4-section compat, restore.
    # ------------------------------------------------------------------

    def test_segment_starts_fifth_section_and_legacy_compat(self):
        mapData = self._map_data(10, 9, self._CELLS)
        map, general, _enemy = self._load(mapData)
        player = general.player
        plan = self._segmented_plan(map, player)
        _opt, rec, raw = self._round_trip(plan)

        # Fifth section carries the sorted unique segment starts after the
        # optional halves section; halves present -> '0' in section 3.
        sections = raw.split('|')[1].split(':')
        self.assertEqual('0', sections[3])
        self.assertEqual('0,1,2,3', sections[4])

        # Legacy three-section record (no halves, no segments) parses unchanged.
        plain = PersistedExpansionPlanOption(
            ordered_moves=[(1, 2, 3, 4)], rough_tiles=[(5, 6)],
            expected_value=1.5, length=1, selected_turn=99)
        raw_plain = serialize_persisted_options([plain])
        self.assertEqual(3, len(raw_plain.split('|')[1].split(':')))
        back_plain = deserialize_persisted_options(raw_plain)
        self.assertEqual(frozenset(), back_plain[0].half_move_indices)
        self.assertEqual((), back_plain[0].segment_starts)

        # Segmented-but-no-halves uses an EMPTY fourth section then the starts.
        nohalf = PersistedExpansionPlanOption(
            ordered_moves=[(8, 6, 7, 6), (8, 6, 8, 7)], rough_tiles=[],
            expected_value=2.0, length=2, selected_turn=100,
            segment_starts=(0, 1))
        raw_nohalf = serialize_persisted_options([nohalf])
        secs = raw_nohalf.split('|')[1].split(':')
        self.assertEqual('', secs[3])
        self.assertEqual('0,1', secs[4])
        back_nohalf = deserialize_persisted_options(raw_nohalf)
        self.assertEqual((0, 1), back_nohalf[0].segment_starts)
        self.assertEqual(frozenset(), back_nohalf[0].half_move_indices)

    def test_restore_segmented_option_rejects_bad_topology(self):
        mapData = self._map_data(10, 9, self._CELLS)
        map, general, _enemy = self._load(mapData)
        player = general.player
        plan = self._segmented_plan(map, player)
        _opt, rec, _raw = self._round_trip(plan)

        # Off-board quad -> None (no corrupt plan).
        bad = PersistedExpansionPlanOption(
            ordered_moves=[(8, 6, 7, 6), (99, 99, 98, 98)], rough_tiles=[],
            expected_value=1.0, length=2, selected_turn=100, segment_starts=(0, 1))
        self.assertIsNone(restore_segmented_option(map, bad))
        # Segment starts that do not partition the move list -> None.
        bad2 = PersistedExpansionPlanOption(
            ordered_moves=[(8, 6, 7, 6), (8, 6, 8, 7)], rough_tiles=[],
            expected_value=1.0, length=2, selected_turn=100, segment_starts=(0, 5))
        self.assertIsNone(restore_segmented_option(map, bad2))

        # required_delay is preserved on the restored option.
        restored = restore_segmented_option(map, rec, required_delay=3)
        self.assertEqual(3, restored.requiredDelay)
        self.assertEqual(rec.expected_value, restored.econValue)
        self.assertEqual(rec.length, restored.length)

    # ------------------------------------------------------------------
    # Group 3: live bot assigns a segmented curPath + persisted options,
    # dump_turn_data_to_string -> txtmap resume restores them as a
    # ReinjectedPlanOption with segments, priority, delay and the
    # flow_cur_path_advanced_turn guard that prevents a same-turn
    # double-advance.  Prior-turn move metadata is hydrated only for the
    # matching board turn.
    # ------------------------------------------------------------------

    @staticmethod
    def _find_segment_moves(bot, player: int, count: int) -> list[Move]:
        """Discover `count` legal capture moves on friendly tiles for curPath.

        Each returned Move departs a player-owned tile with enough army to
        capture an adjacent non-friendly tile, so the restored plan's moves are
        replayable on a fresh authoritative map.
        """
        moves: list[Move] = []
        seen_sources: set[int] = set()
        for src in bot._map.get_all_tiles():
            if len(moves) >= count:
                break
            if src.player != player or src.army < 4 or src.isGeneral:
                continue
            if src.tile_index in seen_sources:
                continue
            for dst in src.adjacents:
                if dst.player == player or dst.isMountain or dst.isGeneral:
                    continue
                # full send leaves army-1 behind; require it to beat dst army so
                # the move is a real capture on a fresh map (enemy or neutral).
                if src.army - 1 > dst.army:
                    moves.append(Move(src, dst, False))
                    seen_sources.add(src.tile_index)
                    break
        return moves

    def test_live_bot_curpath_and_prior_move_round_trip(self):
        mapFile = ('GameContinuationEntries/'
                   'should_not_play_city_defense_when_city_right_by_general_wtf___tlcZQJVRh---1--161.txtmap')
        map, general, _enemyGeneral = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=161)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map, player_with_viewer=general.player, playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        player = general.player

        # Commit a segmented plan (independent single-move segments) to curPath
        # and mirror it into persisted_expansion_options so both the curPath and
        # the prior-move metadata paths are exercised on one dump.
        seg_moves = self._find_segment_moves(bot, player, 3)
        self.assertGreaterEqual(len(seg_moves), 2,
                                'fixture needs >=2 friendly capture moves for segments')
        paths = tuple((mv,) for mv in seg_moves)
        flat_moves = list(seg_moves)
        cur_plan = ReinjectedPlanOption(flat_moves, [], 12.0, len(flat_moves), paths)
        bot.curPath = cur_plan
        bot.curPathPrio = 7

        # persisted_expansion_options carry the same segmentation so
        # bot_flow_prior_move is emitted; selected_turn = current turn.
        persisted = extract_persisted_option(cur_plan, bot._map.turn)
        self.assertIsNotNone(persisted)
        self.assertTrue(persisted.segment_starts)
        bot.persisted_expansion_options = [persisted]

        # The prior board turn's submitted move is what next turn's reinjection
        # and the init_turn cache advance classify against.
        prior_turn = bot._map.turn - 1
        prior_src = bot._map.GetTile(0, 0)
        prior_dst = bot._map.GetTile(1, 0)
        if prior_src is not None and prior_dst is not None:
            # History can contain None pass markers alongside real submissions;
            # scoped serialization must preserve the real move instead of crashing
            # on the pass marker.
            bot.history.move_history[prior_turn] = [None, Move(prior_src, prior_dst, False)]

        dumped = BotRendering.dump_turn_data_to_string(bot)
        resumeData = {}
        for line in dumped.split('\n'):
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            resumeData[key] = value

        # curPath serialized as the segmented record + prio/delay/turn, NOT the
        # legacy Path string.
        self.assertIn('bot_cur_flow_path', resumeData)
        self.assertNotIn('bot_cur_path', resumeData)
        self.assertEqual('7', resumeData['bot_cur_flow_path_prio'])
        self.assertEqual(str(bot._map.turn), resumeData['bot_cur_flow_path_turn'])
        self.assertIn('bot_flow_prior_move', resumeData)
        prior_key, _, prior_moves_raw = resumeData['bot_flow_prior_move'].partition(':')
        self.assertEqual(str(prior_turn), prior_key)

        # The live first-25 failure mode is a pass-only prior turn: dumping must
        # succeed and simply omit the scoped prior-move key.
        bot.history.move_history[prior_turn] = [None]
        pass_only_dump = BotRendering.dump_turn_data_to_string(bot)
        self.assertNotIn('bot_flow_prior_move=', pass_only_dump)

        rawMap.resume_data.update(resumeData)
        reloadHost = GameSimulatorHost(
            map, player_with_viewer=general.player, playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        reloadBot = self.get_debug_render_bot(reloadHost, general.player)

        # curPath restored as a segmented ReinjectedPlanOption with the same
        # move count, segment count, priority and delay - no legacy Path nodes.
        self.assertIsInstance(reloadBot.curPath, ReinjectedPlanOption)
        self.assertEqual(len(flat_moves), len(reloadBot.curPath.get_move_list()))
        self.assertEqual(len(paths), len(reloadBot.curPath.flow_paths))
        self.assertEqual(7, reloadBot.curPathPrio)
        # flow_cur_path_advanced_turn was stamped with the dumped board turn, so
        # the init_turn reconcile guard (advanced_turn != map.turn) is False and
        # the already-advanced snapshot is NOT advanced a second time.
        self.assertEqual(bot._map.turn, reloadBot.flow_cur_path_advanced_turn)

        # The scoped prior-turn move hydrated into the fresh History only for
        # the matching board turn.
        self.assertIn(prior_turn, reloadBot.history.move_history)
        self.assertEqual(1, len(reloadBot.history.move_history[prior_turn]))

        # Replay the restored moves on a fresh authoritative map.  An empty
        # expected map still exercises _queue_and_run's per-move submission
        # assertions (exact source/dest/half through the sim) and the living-
        # general check, proving the restored segment heads are legal moves that
        # execute - and, because flow_cur_path_advanced_turn already equals this
        # board turn, the reconcile above proves they were not advanced twice.
        truth, generalT, _eT = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)
        pT = generalT.player
        replay_moves = [
            Move(truth.At(mv.source.x, mv.source.y), truth.At(mv.dest.x, mv.dest.y), mv.move_half)
            for mv in reloadBot.curPath.get_move_list()]
        replay_flow_moves(self, truth, pT, replay_moves, {})

    # ------------------------------------------------------------------
    # Group 4: segmented revalue applies per-tile city/round growth so a
    # delayed departure is priced on the army the tile will actually have.
    # ------------------------------------------------------------------

    def test_resume_revalues_city_growth_before_departure(self):
        # Two independent own->enemy captures feed a third hop whose source is
        # a city/general-bearing tile.  Revalue projects each surviving move at
        # its absolute turn (map.turn + step + 1) and lazily grows both
        # endpoints, matching FlowExpansionCaptureOptimizer._validate_schedule:
        # an OWN city departure becomes affordable only because it collected
        # its even-turn bonus, while an ENEMY city departure is correctly
        # rejected because the defender collected the same bonus first.
        base = {(4, 4): 'a4', (4, 5): 'b1', (6, 4): 'a4', (6, 5): 'b1'}

        def _three_seg_plan(mp, pl):
            mv = lambda sx, sy, dx, dy: Move(mp.At(sx, sy), mp.At(dx, dy), False)
            segs = ((mv(4, 4, 4, 5),), (mv(6, 4, 6, 5),), (mv(8, 4, 8, 5),))
            return ReinjectedPlanOption(
                [x for s in segs for x in s], [], 15.0, 3, segs)

        def _fresh_moves(mp, opt):
            return [Move(mp.At(mv.source.x, mv.source.y),
                         mp.At(mv.dest.x, mv.dest.y), mv.move_half)
                    for mv in opt.get_move_list()]

        # --- own city: aC2 grows +1 before its delayed departure -> send 2 ---
        ownCells = {**base, (8, 4): 'aC2', (8, 5): 'b1'}
        mapData = self._map_data(12, 9, ownCells)
        map, general, _e = self._load(mapData)
        player = general.player
        _opt, rec, _raw = self._round_trip(_three_seg_plan(map, player))
        out = advance_and_revalue_options(
            map, [rec], None, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(1, len(out))
        own = out[0]
        self.assertEqual(3, len(own.get_move_list()))
        self.assertEqual(3, len(own.flow_paths))
        # Without the growth tick the aC2 city (army 2) could only send 1 and
        # never beat b1; the projected +1 lets it send 2 and capture.
        self.assertEqual(2, own.get_move_list()[2].army_moved)
        truth, g2, _e2 = self._load(mapData)
        replay_flow_moves(self, truth, g2.player, _fresh_moves(truth, own), {
            (4, 4): (g2.player, 1), (4, 5): (g2.player, 2),
            (6, 4): (g2.player, 1), (6, 5): (g2.player, 2),
            (8, 4): (g2.player, 1), (8, 5): (g2.player, 1)})

        # --- enemy city control: a3->bC1 ties after the defender's tick ---
        foeCells = {**base, (8, 4): 'a3', (8, 5): 'bC1'}
        mapData2 = self._map_data(12, 9, foeCells)
        map2, general2, _e3 = self._load(mapData2)
        player2 = general2.player
        _o2, rec2, _r2 = self._round_trip(_three_seg_plan(map2, player2))
        out2 = advance_and_revalue_options(
            map2, [rec2], None, player2, MapMatrix(map2, 0.0), 5.0)
        self.assertEqual(1, len(out2))
        foe = out2[0]
        # The bC1 city collects the same even-turn bonus, so the delayed a3
        # send of 2 only ties it - the doomed third hop is truncated away and
        # the two funded captures are retained as two segments.
        self.assertEqual(2, len(foe.get_move_list()))
        self.assertEqual(2, len(foe.flow_paths))
        truth2, g3, _e4 = self._load(mapData2)
        replay_flow_moves(self, truth2, g3.player, _fresh_moves(truth2, foe), {
            (4, 4): (g3.player, 1), (4, 5): (g3.player, 2),
            (6, 4): (g3.player, 1), (6, 5): (g3.player, 2),
            (8, 4): (g3.player, 3), (8, 5): (1, 2)})
        # Counterfactual: actually submit the intended third hop.  The sim
        # resolves the tie as a failed capture - the enemy city holds at 0
        # army while our a3 drains to 1 - proving the revalue rejection matched
        # ground truth rather than a modeling error.
        truth3, g4, _e5 = self._load(mapData2)
        intended = [
            Move(truth3.At(4, 4), truth3.At(4, 5), False),
            Move(truth3.At(6, 4), truth3.At(6, 5), False),
            Move(truth3.At(8, 4), truth3.At(8, 5), False)]
        replay_flow_moves(self, truth3, g4.player, intended, {
            (4, 4): (g4.player, 1), (4, 5): (g4.player, 2),
            (6, 4): (g4.player, 1), (6, 5): (g4.player, 2),
            (8, 4): (g4.player, 1), (8, 5): (1, 0)})


if __name__ == '__main__':
    unittest.main()


# FlowExpansionSegmentPersistence baseline history
# 0f 7p 0ig 26-12-08 post flow expand route optimization
