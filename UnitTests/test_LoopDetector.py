import typing

from Algorithms.LoopDetector import LoopDetector
from DistanceMapperImpl import UNREACHABLE
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile, TILE_MOUNTAIN, TILE_OBSTACLE


class LoopDetectorUnitTests(TestBase):
    """
    Unit tests for Algorithms/LoopDetector.

    The 'loop' model: bidirectional BFS between two target tiles; the tiles where the two
    frontier waves meet within one layer of each other are 'crossing' tiles; contiguous
    crossing sections (connected within <= 2 pathable moves) are 'loop paths'.
    loop count = len(paths) - 1. The loop circumference is the rubber band length around
    the impassable breaker between two loop paths.
    """

    def _coords(self, loopPath: typing.List[typing.Tuple[Tile, int]]) -> typing.Set[typing.Tuple[int, int]]:
        return {(t.x, t.y) for (t, _depth) in loopPath}

    def _path_containing(self, loopPaths: typing.List[typing.List[typing.Tuple[Tile, int]]], x: int, y: int) -> int:
        """Index of the loop path containing tile (x, y), or -1."""
        for i, loopPath in enumerate(loopPaths):
            for t, _depth in loopPath:
                if t.x == x and t.y == y:
                    return i
        return -1

    def test_open_3x3__single_loop_path__no_loop(self):
        testData = """
|    |    |
C40

          aG1
|    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        #   C . .
        #   . . .
        #   . . G
        # open map: the two BFS waves meet on a single contiguous anti-diagonal -
        # one loop path means 0 loops (nothing abusable).
        loopPaths = detector.get_loop_path_crossings(map.GetTile(0, 0), map.GetTile(2, 2))
        self.assertEqual(1, len(loopPaths))
        self.assertEqual({(0, 2), (1, 1), (2, 0)}, self._coords(loopPaths[0]))
        for _t, depth in loopPaths[0]:
            self.assertEqual(2, depth)

    def test_center_mountain_3x3__two_loop_paths__circumference_8(self):
        testData = """
|    |    |
C40
     M
          aG1
|    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        #   C . .
        #   . M .
        #   . . G
        # the mountain splits the meeting front into two arms (0,2) and (2,0);
        # (1,1) is blocked so it never becomes a crossing.
        loopPaths = detector.get_loop_path_crossings(map.GetTile(0, 0), map.GetTile(2, 2))
        self.assertEqual(2, len(loopPaths))
        pathCoords = [self._coords(p) for p in loopPaths]
        self.assertIn({(0, 2)}, pathCoords)
        self.assertIn({(2, 0)}, pathCoords)
        for loopPath in loopPaths:
            for _t, depth in loopPath:
                self.assertEqual(2, depth)

        # around the single mountain = 8 moves to get back to where you started
        self.assertEqual(8, detector.get_loop_circumference(
            map.GetTile(0, 0), map.GetTile(2, 2), loopPaths[0], loopPaths[1]))
        self.assertEqual(8, detector.get_max_loop_circumference(map.GetTile(0, 0), map.GetTile(2, 2)))

    def test_center_mountain_5x5__circumference_8(self):
        testData = """
|    |    |    |    |
C40

          M

                    aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        #   C . . . .
        #   . . . . .
        #   . . M . .
        #   . . . . .
        #   . . . . G
        # same single-mountain loop as the 3x3 - it is still 8 moves around the breaker
        loopPaths = detector.get_loop_path_crossings(map.GetTile(0, 0), map.GetTile(4, 4))
        self.assertEqual(2, len(loopPaths))
        self.assertEqual(8, detector.get_max_loop_circumference(map.GetTile(0, 0), map.GetTile(4, 4)))

    def test_double_wall__three_loop_paths__max_circumference_14(self):
        testData = """
|    |    |    |    |
          C40
     M         M
     M         M
          aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        #   . . C . .
        #   . M . M .
        #   . M . M .
        #   . . G . .
        # three loop paths: left arm around the x1 column (depth 4), middle through the
        # x2 corridor (depth 2), right arm around the x3 column (depth 4).
        # The two outer paths are NOT contiguous with the middle: merging through the
        # wall would require crossing a mountain, so they stay separate sections.
        loopPaths = detector.get_loop_path_crossings(map.GetTile(2, 0), map.GetTile(2, 3))
        self.assertEqual(3, len(loopPaths))
        pathCoords = [self._coords(p) for p in loopPaths]
        self.assertIn({(0, 1), (0, 2)}, pathCoords)
        self.assertIn({(2, 1), (2, 2)}, pathCoords)
        self.assertIn({(4, 1), (4, 2)}, pathCoords)

        # pairs hugging one wall column are 10 around; the two outermost paths span both
        # wall columns and take 14 to circumnavigate. Loop size keeps the furthest pair.
        self.assertEqual(14, detector.get_max_loop_circumference(map.GetTile(2, 0), map.GetTile(2, 3)))

    def test_double_wall_taller_map__max_circumference_14(self):
        testData = """
|    |    |    |    |
          C40

     M         M
     M         M

          aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        #   . . C . .
        #   . . . . .
        #   . M . M .
        #   . M . M .
        #   . . . . .
        #   . . G . .
        # extra open rows do not change the rubber band around the two wall columns
        loopPaths = detector.get_loop_path_crossings(map.GetTile(2, 0), map.GetTile(2, 5))
        self.assertEqual(3, len(loopPaths))
        self.assertEqual(14, detector.get_max_loop_circumference(map.GetTile(2, 0), map.GetTile(2, 5)))

    def test_open_5x5__single_loop_path__no_loop(self):
        testData = """
|    |    |    |    |
C40



                    aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        # fully open map: even the extended-depth crossings stay one contiguous section
        loopPaths = detector.get_loop_path_crossings(map.GetTile(0, 0), map.GetTile(4, 4))
        self.assertEqual(1, len(loopPaths))
        self.assertEqual(0, detector.get_max_loop_circumference(map.GetTile(0, 0), map.GetTile(4, 4)))

    def test_real_map_t614__general_pair__two_loop_paths__circumference_16(self):
        # Live game Human.exe-1v1-2026-11-18_07-33-56---1DYwJ6vgp, turn 614: we captured
        # the contested neutral city at 11,10 which sits on the far side of a mountain
        # wall from our general at 16,12 - the enemy could run the loop either direction
        # to threaten the general while our response chases the long way around.
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)
        detector = LoopDetector(map)

        contestedCity = map.GetTile(11, 10)
        loopPaths = detector.get_loop_path_crossings(contestedCity, general)
        self.assertEqual(2, len(loopPaths))

        # the wall between the city and our general splits the meeting front into an
        # upper arm (through 14,9 / 14,10) and a lower arm (through 12,14 / 13,14)
        upperPath = self._path_containing(loopPaths, 14, 9)
        self.assertNotEqual(-1, upperPath)
        self.assertEqual(upperPath, self._path_containing(loopPaths, 14, 10))
        lowerPath = self._path_containing(loopPaths, 12, 14)
        self.assertNotEqual(-1, lowerPath)
        self.assertEqual(lowerPath, self._path_containing(loopPaths, 13, 14))
        self.assertNotEqual(upperPath, lowerPath)

        # crossing depth = the layer the second BFS wave arrives: upper arm 5, lower arm 6
        depths = {(t.x, t.y): d for loopPath in loopPaths for (t, d) in loopPath}
        self.assertEqual(5, depths[(14, 9)])
        self.assertEqual(5, depths[(14, 10)])
        self.assertEqual(6, depths[(12, 14)])
        self.assertEqual(6, depths[(13, 14)])

        # the band wraps the mountain wall - e.g. the 12,14->11,13->11,10->11,9->14,9->14,14
        # loop of 16 tiles - and is returned for viewinfo highlighting
        band = detector.get_loop_band(contestedCity, general, loopPaths[upperPath], loopPaths[lowerPath])
        self.assertIsNotNone(band)
        self.assertEqual(16, band.circumference)
        self.assertEqual(16, len(band.tiles))

        # 16 moves to circumnavigate the mountain wall between the two arms
        self.assertEqual(16, detector.get_max_loop_circumference(contestedCity, general))

    def test_real_map_t614__lower_city_pair__two_loop_paths(self):
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)
        detector = LoopDetector(map)

        contestedCity = map.GetTile(11, 10)
        lowerCity = map.GetTile(11, 16)  # our aC4, the second frontier anchor
        loopPaths = detector.get_loop_path_crossings(contestedCity, lowerCity)
        self.assertEqual(2, len(loopPaths))

    def test_exploitability__single_mountain(self):
        testData = """
|    |    |
C40
     M
          aG1
|    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        # crossing depths 2 and 2 around a circumference-8 loop, minus the 4-turn
        # direct distance: (2*2 - 2) * 8 - 4 = 12
        self.assertEqual(12, detector.get_loop_exploitability_score(map.GetTile(0, 0), map.GetTile(2, 2)))

    def test_exploitability__double_wall_not_exploitable(self):
        testData = """
|    |    |    |    |
          C40
     M         M
     M         M
          aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)

        # shortest path crosses at depth 2, both arms at depth 4 -> (2*2 - 4) <= 0 each:
        # running either arm is slower than doubling the corridor, so nothing to abuse
        self.assertEqual(0, detector.get_loop_exploitability_score(map.GetTile(2, 0), map.GetTile(2, 3)))

    def test_exploitability__real_map_t614(self):
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)
        detector = LoopDetector(map)

        contestedCity = map.GetTile(11, 10)
        lowerCity = map.GetTile(11, 16)

        # gen pair: shortest arm crosses at 5, far arm at 6, band 16, true dist 9
        # (the true route runs along the wall's north side, it is NOT 12):
        # (2*5 - 6) * 16 - 9 = 55
        self.assertEqual(55, detector.get_loop_exploitability_score(contestedCity, general))
        # city pair: (2*3 - 7) < 0 -> the direct column is under half the loop, not exploitable
        self.assertEqual(0, detector.get_loop_exploitability_score(contestedCity, lowerCity))

        # total: general pair weighs 3x a city pair
        self.assertEqual(3 * 55, detector.get_total_loop_exploitability(contestedCity, [general], [lowerCity]))
        self.assertEqual((64 + 3 * 55) / 64, LoopDetector.compute_exploitability_factor(3 * 55))

    def test_enclosed_impassables__discovered_exterior_mountains_do_not_drop_band(self):
        # Live failure shape: undiscovered TILE_OBSTACLE predictions remain in neighboring
        # movable lists, but Tile.update strips them when they are discovered as mountains.
        # The enclosed-impassable flood must still reach exterior mountains through the grid;
        # otherwise these two separated exterior singletons look enclosed and the plus-wall
        # band is rejected by the scattered-tooth guard.
        wall = {(3, 2), (3, 3), (3, 4), (2, 3), (4, 3)}
        exteriorCoords = {(1, 1), (5, 1)}
        body = '|' + '    |' * 9 + '\n'
        for y in range(9):
            row = ''
            for x in range(9):
                cell = 'C40' if (x, y) == (0, 8) else 'aG1' if (x, y) == (8, 4) else 'M' if (x, y) in wall else ''
                row += f'{cell:<5}'
            body += row.rstrip() + '\n'
        body += '|' + '    |' * 9 + '\n'
        map, general = self.load_map_and_general_from_string('\n' + body)

        #   . . . . . . . . .
        #   . x . . . x . . .
        #   . . . M . . . . .
        #   . . M M M . . . .
        #   . . . M . . . . G
        #   . . . . . . . . .
        #   . . . . . . . . .
        #   . . . . . . . . .
        #   C . . . . . . . .
        # x tiles are exterior obstacles inside the band's bbox but outside the band.
        exteriorTiles = []
        for x, y in exteriorCoords:
            tile = map.GetTile(x, y)
            tile.update(map, TILE_OBSTACLE, army=0, isCity=False, isGeneral=False)
            tile.discovered = False
            tile.visible = False
            tile._recalc_derived()
            self.assertTrue(tile.isUndiscoveredObstacle)
            exteriorTiles.append(tile)
        map.update_reachable()

        city = map.GetTile(0, 8)
        detector = LoopDetector(map)
        loopPaths = detector.get_loop_path_crossings(city, general)
        self.assertEqual(2, len(loopPaths))
        band = detector.get_loop_band(city, general, loopPaths[0], loopPaths[1])
        self.assertIsNotNone(band)
        beforeScore = detector.get_loop_exploitability_score(city, general)
        self.assertEqual(36, beforeScore)

        expectedBandCoords = {
            (1, 2), (1, 3), (1, 4),
            (2, 1), (2, 2), (2, 4), (2, 5),
            (3, 1), (3, 5),
            (4, 1), (4, 2), (4, 4), (4, 5),
            (5, 2), (5, 3), (5, 4),
        }
        beforeBandCoords = {(tile.x, tile.y) for tile in band.tiles}
        self.assertEqual(expectedBandCoords, beforeBandCoords)
        enclosedBefore = detector._enclosed_impassables(set(band.tiles), detector._patch_bounds(band.tiles))
        for tile in exteriorTiles:
            self.assertNotIn(tile, enclosedBefore)

        for tile in exteriorTiles:
            movableNeighbors = list(tile.movable)
            self.assertEqual(4, len(movableNeighbors))
            self.assertTrue(all(tile in neighbor.movable for neighbor in movableNeighbors))
            map.update_visible_tile(tile.x, tile.y, TILE_MOUNTAIN, 0)
            self.assertTrue(tile.isMountain)
            self.assertTrue(tile.discovered)
            self.assertTrue(all(tile not in neighbor.movable for neighbor in movableNeighbors))
        map.update_reachable()

        detectorAfter = LoopDetector(map)
        loopPathsAfter = detectorAfter.get_loop_path_crossings(city, general)
        self.assertEqual(2, len(loopPathsAfter))
        bandAfter = detectorAfter.get_loop_band(city, general, loopPathsAfter[0], loopPathsAfter[1])
        self.assertIsNotNone(bandAfter)
        self.assertEqual(beforeBandCoords, {(tile.x, tile.y) for tile in bandAfter.tiles})
        self.assertEqual(band.circumference, bandAfter.circumference)
        self.assertEqual(beforeScore, detectorAfter.get_loop_exploitability_score(city, general))

    def test_rubber_band__partial_edge_relaxation(self):
        testData = """
|    |    |    |    |
C40
          M    M
     M    M

                    aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)
        target = map.GetTile(0, 0)
        loopPaths = detector.get_loop_path_crossings(target, map.GetTile(4, 4))
        self.assertEqual(2, len(loopPaths))
        aPath = self._path_containing(loopPaths, 0, 4)
        bPath = self._path_containing(loopPaths, 4, 0)

        #   C . . . .
        #   . . M M .
        #   . M M . .
        #   . . . . .
        #   . . . . G
        # Relaxation can move (0,0) inward to (1,1) even though the rest of the left
        # edge is blocked - individual tiles that CAN slide inward must.
        band = detector.get_loop_band(target, map.GetTile(4, 4), loopPaths[aPath], loopPaths[bPath])
        self.assertIsNotNone(band)
        bandTiles = {(t.x, t.y) for t in band.tiles}
        self.assertIn((1, 1), bandTiles)
        self.assertNotIn((0, 0), bandTiles)

    def test_rubber_band__edge_mountain_dents_relaxation(self):
        testData = """
|    |    |    |    |
C40
M         M    M
          M    M
     M    M
                    aG1
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)
        target = map.GetTile(0, 0)
        loopPaths = detector.get_loop_path_crossings(target, map.GetTile(4, 4))
        self.assertEqual(2, len(loopPaths))
        aPath = self._path_containing(loopPaths, 0, 4)
        bPath = self._path_containing(loopPaths, 4, 0)

        #   C . . . .
        #   M . M M .
        #   . . M M .
        #   . M M . .
        #   . . . . G
        # The left edge relaxes despite the (0,1) mountain: the band snakes to
        # 1,0->1,1->1,2->0,2->0,3->0,4->(row4)->3,4->3,3->4,3->4,2->4,0->2,0->1,0 = 16.
        band = detector.get_loop_band(target, map.GetTile(4, 4), loopPaths[aPath], loopPaths[bPath])
        self.assertIsNotNone(band)
        self.assertEqual(16, band.circumference)
        self.assertEqual(16, len(band.tiles))

    def test_comb_teeth__no_loops(self):
        testData = self._build_comb_map({(1, 1), (3, 1), (5, 1), (1, 3), (3, 3), (5, 3)})
        map, general = self.load_map_and_general_from_string(testData)
        detector = LoopDetector(map)
        target = map.GetTile(0, 0)

        #   C . . . . . .
        #   . M . M . M .
        #   . . . . . . .
        #   . M . M . M .
        #   . . . . . . G
        # A lattice of isolated teeth: every frontier section is reachable from every
        # other through the open rows/columns - this is NOT an abusable loop.
        self.assertEqual(1, len(detector.get_loop_path_crossings(target, map.GetTile(6, 4))))
        self.assertEqual(0, detector.get_max_loop_circumference(target, map.GetTile(6, 4)))
        self.assertEqual(0, detector.get_loop_exploitability_score(target, map.GetTile(6, 4)))

    def test_comb_teeth_offset__not_massively_exploitable(self):
        # The same tooth lattice shifted onto the frontier diagonal (right / left / up /
        # down). Splitting the frontier into separate sets here should NOT read as a
        # highly exploitable loop: the sections are separated only by 1-thick teeth and
        # are all easily navigable to each other. Desired bound: at most the
        # exploitability of a single center tooth on the same geometry.
        #
        # THE 1-THICK-BREAKER IDEA (to revisit after the main impl works):
        # depth-2 contiguity is deliberately strict enough to split sets around real
        # walls, but it also splits the frontier around a SINGLE isolated mountain
        # (the diagonal 'teeth' here). A 1-thick breaker is not a real loop though:
        # unlike a wall, you cannot be 'run around' by it - the two frontier arms on
        # either side of one tooth are connected by open land a couple tiles away, so
        # chasing the enemy around the tooth costs the detour length (~4-6), not a
        # committed wrong-side route. Candidate refinements, in rough order of
        # preference:
        #   a) band-level: a LoopBand whose enclosed impassable region is composed
        #      entirely of isolated (no 4-connected impassable neighbor) singleton
        #      cells does not count as a loop for exploitability purposes - the
        #      'wall' is permeable at its ends within a couple moves;
        #   b) crossing-level: two crossing sets whose separating impassable cells
        #      are all 1-thick merge back into one loop path (deeper contiguity hop
        #      for thin breakers only - a plain depth-4 hop is WRONG, it would merge
        #      the legitimate mid-vs-side sets of the double-wall case which connect
        #      in 4 moves around the wall end);
        #   c) scoring-level: cap the term when the band's enclosed impassables are
        #      all singleton-thickness.
        # If these assertions fail under the first implementation that is EXPECTED -
        # they encode the desired end state, not necessarily the v1 behavior.
        baselineData = self._build_comb_map({(3, 2)})  # single center tooth
        baseMap, baseGeneral = self.load_map_and_general_from_string(baselineData)
        baseline = LoopDetector(baseMap).get_loop_exploitability_score(baseMap.GetTile(0, 0), baseMap.GetTile(6, 4))

        offsets = {
            'right': {(2, 1), (4, 1), (6, 1), (2, 3), (4, 3), (6, 3)},
            'left': {(0, 1), (2, 1), (4, 1), (0, 3), (2, 3), (4, 3)},
            'down': {(1, 2), (3, 2), (5, 2), (1, 4), (3, 4), (5, 4)},
            'up': {(1, 0), (3, 0), (5, 0), (1, 2), (3, 2), (5, 2)},
        }
        for name, teeth in offsets.items():
            map, general = self.load_map_and_general_from_string(self._build_comb_map(teeth))
            score = LoopDetector(map).get_loop_exploitability_score(map.GetTile(0, 0), map.GetTile(6, 4))
            self.assertLessEqual(
                score, baseline,
                f'{name} comb must not be more exploitable than a single center tooth '
                f'({baseline}); thin teeth split the frontier but the sections are all '
                f'easily navigable to each other')

    @staticmethod
    def _build_comb_map(teeth: typing.Set[typing.Tuple[int, int]]) -> str:
        """Build a 7x5 txtmap: C40 at (0,0), aG1 at (6,4), M at each tooth coord."""
        body = '|    |    |    |    |    |    |\n'
        for y in range(5):
            row = ''
            for x in range(7):
                cell = 'C40' if (x, y) == (0, 0) else 'aG1' if (x, y) == (6, 4) else 'M' if (x, y) in teeth else ''
                row += f'{cell:<5}'
            body += row.rstrip() + '\n'
        body += '|    |    |    |    |    |    |\n'
        return '\n' + body

    def test_relevant_loop_check_targets__real_map_t614(self):
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)

        contestedCity = map.GetTile(11, 10)
        generals = [general]  # 16,12
        cities = [
            map.GetTile(16, 13),      # aC22
            map.GetTile(11, 16),      # aC4
            map.GetTile(17, 16),      # aC32
            map.GetTile(13, 17),      # aC3
        ]
        targets = LoopDetector.get_relevant_loop_check_targets(contestedCity, generals, cities)
        self.assertEqual({(16, 12), (11, 16)}, {(t.x, t.y) for t in targets})

    def test_relevant_loop_check_targets__general_box_drops_city(self):
        testData = """
|    |    |    |    |
C40
     aC5
          aG1


aC5
|    |    |    |    |
"""
        map, general = self.load_map_and_general_from_string(testData)
        candidate = map.GetTile(0, 0)

        #   C . . . .
        #   . c . . .
        #   . . G . .
        #   . . . . .
        #   c . . . .
        # city (1,1) has a clean rectangle but sits inside the general's rectangle - dropped.
        # city (0,4) sits outside the general's rectangle and contains nothing - kept.
        targets = LoopDetector.get_relevant_loop_check_targets(
            candidate,
            [map.GetTile(2, 2)],
            [map.GetTile(1, 1), map.GetTile(0, 4)])
        self.assertEqual({(2, 2), (0, 4)}, {(t.x, t.y) for t in targets})

    def test_passability_flip_outside_reachable_flood__invalidates_distance_matrices(self):
        # Live ffa 6MUtL8Xax t409-t420: ArmyTracker.convert_fog_city_to_player_owned
        # flips a fog tile to an undiscovered TILE_OBSTACLE mid-turn. The tile sat deep
        # in fog beyond the generals' reachable flood, so update_reachable's
        # pathable-COUNT proxy did not change and no distance_mapper.recalculate fired.
        # The loop analysis then consumed matrices built while the tile was still
        # passable: tiles whose only downhill parent had become an obstacle crashed
        # LoopDetector._walk_downhill ('no downhill neighbor at 17,15 (dist 4) toward
        # 14,14') every turn. This test reproduces that exact geometry: a fenced
        # interior the general-seeded pathable flood can never enter, so flipping the
        # interior corridor tile cannot change the flood count.
        mountains = set()
        for x in range(2, 7):
            mountains.add((x, 1))
            mountains.add((x, 5))
        for y in range(2, 5):
            mountains.add((2, y))
            mountains.add((6, y))
        mountains.add((4, 2))
        mountains.add((4, 4))
        body = '|' + '    |' * 9 + '\n'
        for y in range(7):
            row = ''
            for x in range(9):
                cell = 'aG1' if (x, y) == (0, 0) else 'M' if (x, y) in mountains else ''
                row += f'{cell:<5}'
            body += row.rstrip() + '\n'
        body += '|' + '    |' * 9 + '\n'
        testData = '\n' + body
        map, general = self.load_map_and_general_from_string(testData)

        #   G . . . . . . . .
        #   . . M M M M M . .
        #   . . M . M . M . .
        #   . . M . A . M . .
        #   . . M . M . M . .
        #   . . M M M M M . .
        #   . . . . . . . . .
        # (4,2)/(4,4) interior mountains make (4,3) the sole corridor between the
        # interior left column (x=3) and right column (x=5). The box is fully fenced,
        # so the update_reachable flood (seeded from generals) can never enter it:
        # flipping (4,3) cannot change len(pathable_tiles) either way.
        source = map.GetTile(3, 3)
        flipTile = map.GetTile(4, 3)
        self.assertFalse(flipTile.isObstacle)

        baselineResets = map.distance_mapper.resets_total
        # force-build the matrix BEFORE the flip, exactly like an early-turn analysis would
        staleMatrix = map.distance_mapper.get_tile_dist_matrix(source)
        self.assertEqual(2, staleMatrix.raw[map.GetTile(5, 3).tile_index])

        countBefore = len(map.pathable_tiles)

        # the production mutation (ArmyTracker.convert_fog_city_to_player_owned):
        # fog tile becomes an undiscovered TILE_OBSTACLE prediction
        flipTile.update(map, TILE_OBSTACLE, army=0, isCity=False, isGeneral=False)
        flipTile.discovered = False
        flipTile._recalc_derived()
        self.assertTrue(flipTile.isObstacle)
        self.assertTrue(flipTile.isUndiscoveredObstacle)

        map.update_reachable()

        # precondition proof: the flood-count proxy really is blind to this flip
        self.assertEqual(countBefore, len(map.pathable_tiles))
        # THE contract: a passability flip anywhere must invalidate the cached
        # distance matrices, whether or not the reachable flood size changed
        self.assertGreater(
            map.distance_mapper.resets_total, baselineResets,
            'passability flip outside the reachable flood must invalidate distance matrices')

        # the invariant _walk_downhill relies on: every reached non-obstacle tile has
        # a non-obstacle downhill neighbor (or is the source). The stale matrix violated
        # this at (5,3) - its only downhill parent (4,3) had become an obstacle.
        dists = map.distance_mapper.get_tile_dist_matrix(source)
        raw = dists.raw
        for tile in map.tiles_by_index:
            dist = raw[tile.tile_index]
            if tile.isObstacle or dist == 0 or dist == UNREACHABLE:
                continue
            self.assertTrue(
                any(not n.isObstacle and raw[n.tile_index] == dist - 1 for n in tile.movable),
                f'inconsistent distance matrix at {tile.x},{tile.y} (dist {dist}): '
                f'no non-obstacle downhill neighbor - _walk_downhill would crash here')
        # post-flip the interior right column is truly cut off
        self.assertEqual(UNREACHABLE, raw[map.GetTile(5, 3).tile_index])

    def test_should_not_throw_when_fog_obstacle_returns(self) -> None:
        """Restore the fog obstacle after caching paths through its temporary opening."""
        mapFile = 'GameContinuationEntries/should_not_throw_when_fog_obstacle_returns___h6ZmmF-nn---1--426.txtmap'
        map, _ = self.load_map_and_general(mapFile, turn=426, respect_undiscovered=True)
        blocker = map.At(7, 2)
        start = map.At(6, 2)
        enemyGeneralTile = map.At(9, 0)

        # The bot saw a fog obstacle here on t426; the txtmap's aM2 marker
        # records predicted ownership, so apply the server tile type explicitly.
        map.update_visible_tile(7, 2, TILE_OBSTACLE, 0)
        map.update_reachable()
        self.assertTrue(blocker.isUndiscoveredObstacle)
        closedDistance = map.distance_mapper.get_distance_between(enemyGeneralTile, start)
        self.assertGreater(closedDistance, 5)
        self.assertLess(closedDistance, UNREACHABLE)

        # Fog cleanup briefly opens the shortcut, and a mid-turn query caches it.
        map.update_turn(427)
        map.reset_wrong_undiscovered_fog_guess(blocker)
        self.assertFalse(blocker.isObstacle)
        self.assertEqual(5, map.distance_mapper.get_distance_between(enemyGeneralTile, start))

        map.update_turn(428)
        map.update_visible_tile(7, 2, TILE_OBSTACLE, 0)
        map.update_reachable()
        self.assertTrue(blocker.isUndiscoveredObstacle)

        distances = map.distance_mapper.get_tile_dist_matrix(enemyGeneralTile)
        path = LoopDetector(map)._walk_downhill(distances, start, enemyGeneralTile)
        self.assertEqual(closedDistance, len(path) - 1)
