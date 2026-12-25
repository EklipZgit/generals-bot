from __future__ import annotations

import typing
import unittest

from Behavior.ArmyInterceptor import (
    ActionBranchEval,
    ArmyInterceptor,
    BranchCollisionResult,
    EnemyBranch,
    FirstAction,
    RouteCandidate,
)
from Behavior.ArmyInterceptionModels import (
    GENERAL_CAP_VALUE,
    NEUTRAL_CAP_VALUE,
    OWNED_CITY_CAP_VALUE_BONUS,
    RECAPTURE_VALUE,
    TARGET_CAP_VALUE,
    ArmyInterception,
    InterceptionOptionInfo,
    ThreatBlockInfo,
    ThreatValueInfo,
)
from DangerAnalyzer import ThreatObj, ThreatType
from Interfaces.TilePlanInterface import PathMove
from Path import Path
from TestBase import TestBase
from base.client.map import MapBase, Tile


class ArmyInterceptorEngineTests(TestBase):
    """Pure unit tests for the unified ArmyInterceptor engine (no game simulation)."""

    __slots__ = ()

    def __init__(self, methodName: str = ...) -> None:
        """Initialize deterministic engine scenarios."""
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)
        TestBase.GLOBAL_BYPASS_RENDERING = True

    # ------------------------------------------------------------------
    # Fixture / construction helpers
    # ------------------------------------------------------------------

    def _load_tiny(self, turn: int = 9) -> typing.Tuple[MapBase, Tile, Tile]:
        """Load the 4x4 open test map; generals sit at (0,0) p0 and (3,3) p1."""
        return self.load_map_and_generals(
            'Defense/tiny_empty_test_map.txtmap',
            turn,
            fill_out_tiles=False,
        )

    def _set(
        self,
        map: MapBase,
        x: int,
        y: int,
        player: int,
        army: int,
        isCity: bool = False,
        isGeneral: bool = False,
    ) -> Tile:
        """Force a tile's owner/army/city/general flags and refresh derived state."""
        tile = map.At(x, y)
        tile.player = player
        tile.army = army
        tile.isCity = isCity
        tile.isGeneral = isGeneral
        tile.lastMovedTurn = map.turn
        tile._recalc_derived()
        return tile

    def _interceptor(self, map: MapBase, general: Tile, enemyGeneral: Tile) -> ArmyInterceptor:
        """Build an interceptor with a real (tiny) board analysis."""
        return self.get_interceptor(map, general, enemyGeneral, useDebugLogging=False)

    def _path(self, map: MapBase, coords: typing.List[typing.Tuple[int, int]]) -> Path:
        """Build a Path visiting the given coordinates in order."""
        path = Path()
        for i, (x, y) in enumerate(coords):
            tile = map.At(x, y)
            if i == 0:
                path.add_start(tile)
            else:
                path.add_next(tile)
        return path

    def _threat(
        self,
        map: MapBase,
        coords: typing.List[typing.Tuple[int, int]],
        threatType: ThreatType = ThreatType.Econ,
        threatValue: float = 50.0,
        turns: int | None = None,
    ) -> ThreatObj:
        """Build a ThreatObj along the given enemy route."""
        path = self._path(map, coords)
        path.calculate_value(
            forPlayer=path.start.tile.player,
            teams=map.team_ids_by_player_index,
        )
        moveCount = turns if turns is not None else max(1, path.length)
        return ThreatObj(moveCount, threatValue, path, threatType)

    def _branch(
        self,
        map: MapBase,
        tiles: typing.List[Tile],
        enemy_army: typing.List[int],
        enemy_player: int = 1,
        damage_limit: int | None = None,
        is_kill_general: bool = False,
        is_kill_city: bool = False,
    ) -> EnemyBranch:
        """Construct an EnemyBranch with step tables derived from live tile state."""
        n = len(tiles)
        step_gain = [0.0] * n
        step_defense = [-1] * n
        step_regen = [0] * n
        step_hostile = [False] * n
        damage_at = [0.0] * n
        arrival = [0] * n
        arrival[0] = enemy_army[0]
        army = enemy_army[0]
        for i in range(1, n):
            dest = tiles[i]
            same_team = dest.player >= 0 and map.is_tile_on_team_with(dest, enemy_player)
            if army <= 1:
                arrival[i] = 0
                continue
            sent = army - 1
            if same_team:
                army = sent + dest.army
                step_gain[i] = float(dest.army)
            else:
                step_hostile[i] = True
                step_defense[i] = dest.army
                if sent > dest.army:
                    val = TARGET_CAP_VALUE
                    if dest.isCity:
                        val += OWNED_CITY_CAP_VALUE_BONUS
                    if dest.isGeneral:
                        val += GENERAL_CAP_VALUE
                    damage_at[i] = val
                    army = sent - dest.army
                else:
                    army = 0
            arrival[i] = army
        cum = [0.0] * n
        running = 0.0
        for i in range(n):
            running += damage_at[i]
            cum[i] = running
        limit = n - 1 if (is_kill_general or is_kill_city) else (damage_limit if damage_limit is not None else n - 1)
        limit = max(0, min(n - 1, limit))
        total = cum[limit] if n else 0.0
        return EnemyBranch(
            threat=None,
            threat_value_info=None,
            enemy_player=enemy_player,
            tiles=tiles,
            nodes=[PathMove(t) for t in tiles],
            enemy_army=arrival,
            step_gain=step_gain,
            step_defense=step_defense,
            step_regen=step_regen,
            step_hostile=step_hostile,
            damage_at_step=damage_at,
            cum_damage=cum,
            total_damage=total,
            effective_turns=n - 1,
            damage_limit=limit,
            is_kill_general=is_kill_general,
            is_kill_city=is_kill_city,
        )

    def _collision(
        self,
        interceptor: ArmyInterceptor,
        friendly_tiles: typing.List[Tile],
        branch: EnemyBranch,
        delay: int = 0,
        half_flags: typing.List[bool] | None = None,
        turns_left: int = 20,
        start_army: int | None = None,
    ):
        """Run the unified collision simulator on a prepared branch."""
        return interceptor._simulate_collision_on_branch(
            friendly_tiles,
            half_flags if half_flags is not None else [False] * max(0, len(friendly_tiles) - 1),
            delay,
            branch,
            turns_left,
            friendly_start_army=start_army,
        )

    # ------------------------------------------------------------------
    # Exact collision physics
    # ------------------------------------------------------------------

    def test_head_on_swap_friendly_priority_wins_larger_margin(self) -> None:
        """Head-on swap: friendly priority strikes first and keeps the bigger stack."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = self._set(map, 1, 1, 0, 20)
        e = self._set(map, 1, 2, 1, 5)
        tail = map.At(2, 2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, f, tail], [5, 0, 0])
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.hit_turn, 1)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.friendly_remaining, 14)

    def test_head_on_swap_army_size_outranks_priority(self) -> None:
        """Head-on swap: -source_army precedes priority, so the bigger stack
        strikes first even when the enemy holds turn priority."""
        map, general, enemyGeneral = self._load_tiny(turn=9)
        f = self._set(map, 1, 1, 0, 20)
        e = self._set(map, 1, 2, 1, 5)
        tail = map.At(2, 2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, f, tail], [5, 0, 0])
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.hit_turn, 1)
        self.assertEqual(result.enemy_remaining, 0)
        # Identical to the friendly-priority case: MoveResolver sorts by
        # (not defensive, is_general, -source_army, not priority), so the 20
        # stack always resolves before the 5 stack regardless of turn parity.
        self.assertEqual(result.friendly_remaining, 14)

    def test_same_destination_both_priorities_collide(self) -> None:
        """Same-destination moves collide on turn 1 under either priority."""
        for turn in (9, 10):
            with self.subTest(turn=turn):
                map, general, enemyGeneral = self._load_tiny(turn=turn)
                f = self._set(map, 1, 1, 0, 20)
                e = self._set(map, 1, 3, 1, 10)
                dest = self._set(map, 1, 2, -1, 0)
                tail = map.At(2, 2)
                interceptor = self._interceptor(map, general, enemyGeneral)
                branch = self._branch(map, [e, dest, tail], [10, 0, 0])
                result = self._collision(interceptor, [f, dest], branch, turns_left=10)
                self.assertTrue(result.collided)
                self.assertEqual(result.hit_turn, 1)
                self.assertIs(result.contact_tile, dest)

    def test_rear_end_dependency_rule_vs_slippery_slip(self) -> None:
        """Rear-end: non-slippery dependency makes friendly strike first on any
        turn; slippery maps let the enemy slip away for a trail capture."""
        for turn in (9, 10):
            with self.subTest(turn=turn):
                map, general, enemyGeneral = self._load_tiny(turn=turn)
                f = self._set(map, 1, 0, 0, 15)
                e = self._set(map, 1, 1, 1, 10)
                eNext = map.At(1, 2)
                interceptor = self._interceptor(map, general, enemyGeneral)
                branch = self._branch(map, [e, eNext, map.At(2, 2)], [10, 0, 0])
                result = self._collision(interceptor, [f, e], branch, turns_left=10)
                # MoveResolver dependency: the enemy leaving ePos must wait for
                # the friendly attack on ePos, so turn priority is irrelevant.
                self.assertTrue(result.collided)
                self.assertEqual(result.hit_turn, 1)
                self.assertEqual(result.enemy_remaining, 0)
                self.assertEqual(result.friendly_remaining, 4)

        for turn in (9, 10):
            with self.subTest(slipperyTurn=turn):
                map, general, enemyGeneral = self._load_tiny(turn=turn)
                map.has_slippery = True
                map.modifiers_by_id[10] = True
                f = self._set(map, 1, 0, 0, 15)
                e = self._set(map, 1, 1, 1, 10)
                eNext = map.At(1, 2)
                interceptor = self._interceptor(map, general, enemyGeneral)
                branch = self._branch(map, [e, eNext, map.At(2, 2)], [10, 0, 0])
                result = self._collision(interceptor, [f, e], branch, turns_left=10)
                # Slippery: the enemy vacates first and only the 1-army reserve
                # is contested — a trail capture, never a collision.
                self.assertFalse(result.collided)
                self.assertEqual(result.friendly_remaining, 13)

    def test_parked_stack_blocks_crashing_enemy(self) -> None:
        """A friendly stack parked on the enemy's path absorbs the crash.

        The park must be immobile (army 1): any stack with army >= 2 legally
        swap-lunges onto the enemy's origin instead of passively absorbing.
        """
        map, general, enemyGeneral = self._load_tiny(turn=10)
        park = self._set(map, 1, 2, 0, 1)
        e = self._set(map, 1, 1, 1, 10)
        eNext = map.At(1, 3)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, park, eNext], [10, 0, 0])
        result = self._collision(interceptor, [park], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.contact_tile, park)
        self.assertLess(result.enemy_remaining, 10)
        self.assertEqual(result.friendly_remaining, 0)

    def test_concrete_tail_lunge_hits_branch_tile_but_not_diagonal(self) -> None:
        """A parked stack lunges one concrete step onto an adjacent branch tile only."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        park = self._set(map, 1, 1, 0, 15)
        e = self._set(map, 1, 3, 1, 8)
        eNext = map.At(1, 2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, eNext, map.At(0, 2)], [8, 0, 0])
        hit = self._collision(interceptor, [park], branch, turns_left=10)
        self.assertTrue(hit.collided)

        map, general, enemyGeneral = self._load_tiny(turn=10)
        park = self._set(map, 1, 1, 0, 15)
        e = self._set(map, 1, 3, 1, 8)
        eNext = map.At(2, 3)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, eNext, map.At(3, 3)], [8, 0, 0])
        miss = self._collision(interceptor, [park], branch, turns_left=10)
        self.assertFalse(miss.collided)

    def test_delay_keeps_friendly_stationary_then_moves(self) -> None:
        """delay=1 holds the stack one turn before stepping onto the branch."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = self._set(map, 1, 0, 0, 15)
        e = self._set(map, 1, 2, 1, 8)
        mid = map.At(1, 1)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, mid, map.At(0, 1)], [8, 0, 0])
        delayed = self._collision(interceptor, [f, mid], branch, delay=1, turns_left=10)
        immediate = self._collision(interceptor, [f, mid], branch, delay=0, turns_left=10)
        if delayed.collided and immediate.collided:
            self.assertGreaterEqual(delayed.hit_turn, immediate.hit_turn)

    def test_blocked_damage_is_total_minus_residual(self) -> None:
        """blocked_damage equals branch damage minus pre/post-hit residual."""
        map, general, enemyGeneral = self._load_tiny(turn=9)
        f = self._set(map, 1, 1, 0, 30)
        e = self._set(map, 1, 2, 1, 6)
        c1 = self._set(map, 2, 2, 0, 1, isCity=True)
        c2 = map.At(3, 2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, f, c1, c2], [6, 0, 0, 0])
        branch.damage_at_step[2] = TARGET_CAP_VALUE + OWNED_CITY_CAP_VALUE_BONUS
        branch.cum_damage[2] = branch.damage_at_step[2]
        branch.total_damage = branch.damage_at_step[2]
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertAlmostEqual(result.blocked_damage, branch.total_damage, places=5)

    # ------------------------------------------------------------------
    # Enemy branch construction
    # ------------------------------------------------------------------

    def test_enemy_branch_simulates_regen_and_damage(self) -> None:
        """_simulate_enemy_branch applies capture damage and city regen."""
        map, general, enemyGeneral = self._load_tiny(turn=9)
        self._set(map, 1, 1, 1, 10)
        self._set(map, 1, 2, 0, 2, isCity=True)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threat = self._threat(map, [(1, 1), (1, 2), (2, 2)], ThreatType.Econ, 50.0, turns=5)
        info = ThreatValueInfo(threat, 50.0, 2, set())
        branch = interceptor._simulate_enemy_branch(threat, info, 5)
        self.assertEqual(branch.tiles[0], map.At(1, 1))
        self.assertEqual(branch.enemy_army[1], 8)
        self.assertGreater(branch.damage_at_step[1], 0)
        self.assertAlmostEqual(branch.total_damage, branch.cum_damage[branch.damage_limit], places=5)

    def test_enemy_branch_kill_general_extends_past_cycle(self) -> None:
        """Lethal general branches simulate to the path end even past turnsLeft."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 12)
        self._set(map, 1, 2, 0, 1)
        self._set(map, 2, 2, 0, 1)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threat = self._threat(
            map,
            [(1, 1), (1, 2), (2, 2), (1, 2), (0, 2), (0, 1), (0, 0)],
            ThreatType.Kill, 200.0, turns=3,
        )
        info = ThreatValueInfo(threat, 200.0, 6, set())
        branch = interceptor._simulate_enemy_branch(threat, info, 3)
        self.assertTrue(branch.is_kill_general)
        self.assertEqual(branch.damage_limit, len(branch.tiles) - 1)

    # ------------------------------------------------------------------
    # Backward search / route emission
    # ------------------------------------------------------------------

    def _plan(self, map, general, enemyGeneral, threats, turnsLeft=10, blocking=None, excluded=frozenset()):
        """Run get_interception_plan on a prepared threat list."""
        interceptor = self._interceptor(map, general, enemyGeneral)
        return interceptor.get_interception_plan(
            threats,
            turnsLeft,
            otherThreatsBlockingTiles=blocking,
            excludedSourceTiles=excluded,
        )

    def test_backward_search_finds_direct_contact_route(self) -> None:
        """A friendly stack adjacent to the enemy path produces an intercept option."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 12)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1, isCity=True)
        self._set(map, 2, 3, -1, 0)
        self._set(map, 0, 3, 0, 20)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        self.assertGreater(len(plan.intercept_options), 0)

    def test_no_starting_army_cutoff_small_source_gathers_ally(self) -> None:
        """A 2-army source can intercept by routing through a big friendly ally."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1, isCity=True)
        self._set(map, 2, 3, -1, 0)
        small = self._set(map, 0, 2, 0, 2)
        big = self._set(map, 0, 1, 0, 25)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        self.assertGreater(len(plan.intercept_options), 0)
        sources = {opt.path.start.tile for opt in plan.intercept_options.values()}
        self.assertTrue(small in sources or big in sources)

    def test_other_threats_blocking_tiles_forces_half_or_rejects(self) -> None:
        """blockInfo only gates hops onto blocked_destinations: an affordable
        reserve turns the hop into a half-split, an unaffordable one rejects
        the route, and hops onto other destinations move full (t765/t886)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1, isCity=True)
        self._set(map, 2, 3, -1, 0)
        src = self._set(map, 0, 2, 0, 20)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        choke = map.At(1, 2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        self.assertGreater(len(branches), 0)
        maxDepth = interceptor._branch_search_depth(branches, 10)

        def routesWith(blockInfo: ThreatBlockInfo):
            return interceptor._build_backward_routes(
                interception, branches, maxDepth, 10, {src: blockInfo})

        # Unaffordable reserve (needs 30, only 10 can stay behind): the hop
        # (0,2)->(1,2) onto the blocked destination is rejected outright.
        broke = ThreatBlockInfo(src, 30)
        broke.add_blocked_destination(choke)
        routesBroke = routesWith(broke)
        srcRoutesBroke = [r for r in routesBroke if r.source is src]
        self.assertFalse(
            any(len(r.tiles) > 1 and r.tiles[1] is choke for r in srcRoutesBroke),
            f'expected no (0,2)->(1,2) route; got '
            f'{[[(t.x, t.y) for t in r.tiles] for r in srcRoutesBroke]}',
        )
        # Hops onto non-blocked destinations are unaffected: the (0,2)->(0,1)
        # detour survives and moves FULL, never half-split.
        self.assertTrue(
            any(len(r.tiles) > 1 and r.tiles[1] is not choke and not r.first_move_half
                for r in srcRoutesBroke),
            'expected a full-move route via a non-blocked destination despite the block',
        )

        # Affordable reserve (needs 4 <= 10 remaining half, sends 10 >= required):
        # the blocked hop survives as a half-split instead of being rejected.
        afford = ThreatBlockInfo(src, 4)
        afford.add_blocked_destination(choke)
        routesAfford = routesWith(afford)
        self.assertTrue(
            any(len(r.tiles) > 1 and r.tiles[1] is choke and r.first_move_half
                for r in routesAfford if r.source is src),
            'expected a half-split (0,2)-z>(1,2) route when the reserve is affordable',
        )

    def test_general_source_safety_rejects_futile_escape(self) -> None:
        """Moving the general out must actually stop a lethal incoming threat."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 0, 1, 30)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 1, 1, -1, 0)
        general.army = 5
        threat = self._threat(map, [(1, 0), (0, 0)], ThreatType.Kill, 300.0, turns=1)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=4)
        if plan is not None:
            for opt in plan.intercept_options.values():
                self.assertIsNot(opt.path.start.tile, general)

    # ------------------------------------------------------------------
    # 1-ply minimax behaviours
    # ------------------------------------------------------------------

    def test_immediate_engagement_survives_when_hold_cannot_improve(self) -> None:
        """Divergent branches where HOLD cannot improve the worst branch.

        Under honest damage accounting (total_enemy_damage includes pre-hit
        captures), every delayed route arrives after both loops have dealt
        their full damage, so HOLD has nothing to suppress: the immediate
        (1,3)->(0,3) contest that genuinely engages the west loop
        (total_enemy_damage 17.2 -> 7.1) correctly emits delay=0 options.
        """
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Mountain (1,2) splits the map: the (0,2) exit only reaches the west
        # column loop and the (2,3)/(1,3) exits only reach the east loop, so no
        # single committed first step covers both credible branches.
        self._set(map, 1, 1, 1, 14)
        self._set(map, 0, 1, 0, 1, isCity=True)
        self._set(map, 0, 2, -1, 0)
        self._set(map, 0, 3, -1, 0)
        self._set(map, 1, 0, 0, 1, isCity=True)
        self._set(map, 2, 0, 0, 1, isCity=True)
        self._set(map, 1, 3, 0, 20)
        self._set(map, 2, 1, -1, 0)
        self._set(map, 2, 2, -1, 0)
        self._set(map, 2, 3, -1, 0)
        self._set(map, 3, 0, -1, 0)
        # A second city on the east branch makes letting it through genuinely
        # expensive, so farming its trail cannot out-pay a real interception.
        self._set(map, 3, 1, 0, 1, isCity=True)
        self._set(map, 3, 2, -1, 0)
        # A real enemy-general garrison keeps the engine from "intercepting" by
        # just running to the enemy general instead of blocking the branches.
        self._set(map, 3, 3, 1, 30, isGeneral=True)
        map.convert_tile_to_mountain(map.At(1, 2))
        map.At(1, 2)._recalc_derived()
        # Mountains seal both crossovers so no single committed first step can
        # cover both divergent loops: (1,2) splits north/south and (1,0) breaks
        # the only loop route back east onto the (2,0) city endpoint.
        map.convert_tile_to_mountain(map.At(1, 0))
        map.At(1, 0)._recalc_derived()
        # West branch loops up column 0 and back onto the (0,1) city; east
        # branch loops around the east side onto the (2,0) city.
        tWest = self._threat(
            map,
            [(1, 1), (0, 1), (0, 2), (0, 3), (0, 2), (0, 1)],
            ThreatType.Econ, 60.0, turns=5,
        )
        tEast = self._threat(
            map,
            [(1, 1), (2, 1), (3, 1), (3, 2), (2, 2), (2, 1), (2, 0)],
            ThreatType.Econ, 60.0, turns=6,
        )
        plan = self._plan(map, general, enemyGeneral, [tWest, tEast], turnsLeft=10)
        self.assertIsNotNone(plan)
        options = list(plan.intercept_options.values())
        self.assertGreater(len(options), 0)
        # HOLD cannot improve the worst branch (delayed routes deal full
        # damage on both loops), so no delay=1 option is emitted and the
        # engaging immediate contest survives suppression.
        delays = {o.requiredDelay for o in options}
        self.assertEqual(delays, {0})
        self.assertTrue(any(o.best_case_intercept_moves < 1000 for o in options))

    def test_asymmetric_branches_block_big_not_small(self) -> None:
        """Blocking the big-damage branch credits the difference, not 0 or full."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 2, 0, 1, isCity=True)
        self._set(map, 2, 1, 0, 1)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 2, 2, -1, 0)
        self._set(map, 0, 2, -1, 0)
        self._set(map, 3, 1, -1, 0)
        self._set(map, 0, 2, 0, 25)
        tBig = self._threat(map, [(1, 1), (1, 2), (1, 3)], ThreatType.Econ, 80.0, turns=3)
        tSmall = self._threat(map, [(1, 1), (2, 1), (3, 1)], ThreatType.Econ, 30.0, turns=3)
        plan = self._plan(map, general, enemyGeneral, [tBig, tSmall], turnsLeft=6)
        self.assertIsNotNone(plan)
        options = list(plan.intercept_options.values())
        self.assertGreater(len(options), 0)
        best = max(options, key=lambda o: o.damage_blocked)
        self.assertGreater(best.damage_blocked, 0.0)

    def test_one_army_tap_into_stack_not_emitted(self) -> None:
        """A tiny move into a big stack blocks nothing and must not be emitted."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 20)
        tap = self._set(map, 1, 0, 0, 2)
        self._set(map, 1, 2, 1, 20)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 2, 1, -1, 0)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3)], ThreatType.Econ, 80.0, turns=3)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        if plan is not None:
            for opt in plan.intercept_options.values():
                self.assertIsNot(opt.path.start.tile, tap)

    # ------------------------------------------------------------------
    # Recapture bound
    # ------------------------------------------------------------------

    def test_recapture_turns_bounded_by_contiguous_capacity(self) -> None:
        """Recapture credit respects contiguous enemy-trail capacity."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 10)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1, isCity=True)
        self._set(map, 0, 3, 0, 30)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=10)
        self.assertIsNotNone(plan)
        for opt in plan.intercept_options.values():
            self.assertGreaterEqual(opt.recapture_turns, 0)
            self.assertLessEqual(opt.recapture_turns, 10)

    # ------------------------------------------------------------------
    # Option field contracts
    # ------------------------------------------------------------------

    def test_friendly_army_reaching_intercept_is_arriving_army_on_trade(self) -> None:
        """Near-equal trade: reaching-intercept reports the engaging army, not 0.

        The delayed HOLD and the immediate contest post identical damage/econ/
        depth, so the +0.25 delay bonus makes HOLD win the tie (t885 scoring)
        and suppress the immediate — the surviving option is the delay=1 HOLD,
        which still honestly reports the 19-army engagement and the enemy
        survivor (1, immobile) instead of a phantom 0."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 22)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 0, 2, 0, 20)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 2, 1, -1, 0)
        self._set(map, 1, 0, 0, 1, isCity=True)
        threat = self._threat(map, [(1, 1), (0, 1), (0, 0)], ThreatType.Econ, 60.0, turns=2)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        options = list(plan.intercept_options.values())
        self.assertGreater(len(options), 0)
        opt = options[0]
        self.assertEqual(opt.path.start.tile, map.At(0, 2))
        self.assertEqual(opt.requiredDelay, 1)
        self.assertEqual(opt.friendly_army_reaching_intercept, 19)
        self.assertEqual(opt.intercepting_army_remaining, 1)
        # The option must never be priced faster than its honest best-case
        # intercept turn (a bct=6 path can't be emitted as "1t").
        if opt.best_case_intercept_moves < 1000:
            self.assertGreaterEqual(opt.turns, opt.best_case_intercept_moves)

    def test_move_half_reserve_evaluates_different_direction(self) -> None:
        """move_half=True reserve continues from routesBySource, not first_dest."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Friendly source (2,3) army 40 splits: half walks west (first_dest),
        # the stationary reserve must be able to continue east into the branch.
        self._set(map, 2, 3, 0, 40)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 0, 0, 1, isCity=True)
        self._set(map, 2, 0, 0, 1, isCity=True)
        self._set(map, 3, 0, 0, 1, isCity=True)
        for x, y in ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 1), (2, 2), (3, 1), (3, 2)):
            self._set(map, x, y, -1, 0)
        threat = self._threat(
            map,
            [(1, 1), (2, 1), (3, 1), (3, 0), (2, 0), (1, 0)],
            ThreatType.Econ, 80.0, turns=5,
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        self.assertEqual(len(branches), 1)
        branch = branches[0]

        src = map.At(2, 3)
        west = map.At(1, 3)
        # The moving half's only route heads west, away from the east sweep.
        routeWest = RouteCandidate(
            source=src,
            tiles=[src, west],
            move_half_flags=[],
            depth=1,
            contact_tile=west,
            deadline=1,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        # The reserve's best continuation heads south into the city sweep.
        reserveTiles = [map.At(2, 2), map.At(2, 1), map.At(2, 0)]
        routeReserve = RouteCandidate(
            source=src,
            tiles=[src] + reserveTiles,
            move_half_flags=[False] * len(reserveTiles),
            depth=len(reserveTiles),
            contact_tile=reserveTiles[-1],
            deadline=len(reserveTiles),
            route_econ=10.0,
            delta_army=18.0,
            required=20,
            first_move_half=False,
        )
        action = FirstAction(source=src, first_dest=west, move_half=True, routes=[routeWest], heuristic=0.0)
        routesBySource = {src.tile_index: [routeWest, routeReserve]}
        ev = interceptor._evaluate_first_action_against_branch(action, branch, 10, routesBySource)
        # The winning eval must be the reserve route: its first step (2,2) is a
        # different direction from the moving half's first_dest (1,3).
        self.assertGreater(len(ev.candidate.tiles), 1)
        self.assertIs(ev.candidate.tiles[1], map.At(2, 2))
        self.assertIsNot(ev.candidate.tiles[1], action.first_dest)
        self.assertTrue(ev.collision.collided)
        self.assertEqual(ev.collision.hit_turn, 4)

    # ------------------------------------------------------------------
    # MoveResolver edge cases pinned by the rewrite
    # ------------------------------------------------------------------

    def test_same_destination_friendly_tile_reinforces_not_fights(self) -> None:
        """Same-destination onto a friendly tile reinforces the garrison;
        the moving stack never "fights" its own team."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        dest = self._set(map, 1, 2, 0, 5, isCity=True)
        f = self._set(map, 1, 1, 0, 15)
        e = self._set(map, 1, 3, 1, 12)
        tail = map.At(0, 2)
        self._set(map, 0, 2, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, dest, tail], [12, 0, 0])
        result = self._collision(interceptor, [f, dest], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertIs(result.contact_tile, dest)
        # Friendly reinforces 5 -> 19, then soaks the enemy's 11: 19 - 11 = 8.
        # Fighting its own garrison instead would leave a completely different
        # (and losing) position. The enemy's failed attack leaves only an
        # immobile 1-army behind, so nothing threatening remains.
        self.assertEqual(result.friendly_remaining, 8)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_resume_index, -1)

    def test_no_double_subtraction_after_attack(self) -> None:
        """Enemy 17 vs parked friendly 3: the enemy keeps 13, not ~11 or 0 —
        combat subtracts exactly once."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        park = self._set(map, 1, 2, 0, 3)
        e = self._set(map, 1, 1, 1, 17)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, park], [17, 0])
        # delay=1 keeps the 3-stack parked so the enemy's attack resolves
        # through the stationary-defense path rather than a swap lunge.
        result = self._collision(interceptor, [park], branch, delay=1, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.contact_tile, park)
        self.assertEqual(result.enemy_remaining, 13)
        self.assertEqual(result.friendly_remaining, 0)

    def test_parked_lunge_waits_out_delay(self) -> None:
        """A parked stack must not lunge while step <= delay; the same geometry
        with delay=0 lunges on turn 1."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = self._set(map, 2, 0, 0, 15)
        e = self._set(map, 2, 1, 1, 10)
        self._set(map, 1, 1, -1, 0)
        self._set(map, 1, 0, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, map.At(1, 1), map.At(1, 0)], [10, 0, 0])
        immediate = self._collision(interceptor, [f], branch, delay=0, turns_left=10)
        self.assertTrue(immediate.collided)
        self.assertEqual(immediate.hit_turn, 1)

        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = self._set(map, 2, 0, 0, 15)
        e = self._set(map, 2, 1, 1, 10)
        self._set(map, 1, 1, -1, 0)
        self._set(map, 1, 0, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, map.At(1, 1), map.At(1, 0)], [10, 0, 0])
        delayed = self._collision(interceptor, [f], branch, delay=1, turns_left=10)
        self.assertTrue(delayed.collided)
        # Turn 1 the stack must stay parked (no lunge); the earliest legal
        # engagement is the turn-2 contest on (1,0).
        self.assertEqual(delayed.hit_turn, 2)

    def test_damage_before_hit_ignores_prevented_capture(self) -> None:
        """When the friendly stack stops the enemy on eNext, the capture the
        branch projected for eNext was prevented and must not be charged as
        damage_before_hit."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        city = self._set(map, 1, 2, 0, 1, isCity=True)
        f = self._set(map, 0, 2, 0, 15)
        e = self._set(map, 1, 1, 1, 10)
        tail = map.At(1, 3)
        self._set(map, 1, 3, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, city, tail], [10, 0, 0])
        # Sanity: the branch did project a city capture at step 1.
        self.assertGreater(branch.cum_damage[1], 0.0)
        result = self._collision(interceptor, [f, city], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertIs(result.contact_tile, city)
        # The enemy never completed the (1,2) capture, so nothing was damaged
        # before the hit.
        self.assertEqual(result.damage_before_hit, 0.0)

    def test_no_backing_up_or_retreating_down_branch(self) -> None:
        """Intercept routes may gather from behind and cut off perpendicularly,
        but never back away from the threat or walk further down its path."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 2, 0, 1, isCity=True)
        self._set(map, 1, 3, 0, 40)
        self._set(map, 0, 3, 0, 20)
        self._set(map, 2, 3, 0, 15)
        self._set(map, 0, 2, -1, 0)
        self._set(map, 2, 2, -1, 0)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 3, 1, -1, 0)
        self._set(map, 3, 2, -1, 0)
        threat = self._threat(
            map,
            [(1, 1), (1, 2), (1, 3), (0, 3)],
            ThreatType.Econ, 60.0, turns=3,
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        self.assertGreater(len(branches), 0)
        branch = branches[0]
        stepOf = {t.tile_index: i for i, t in enumerate(branch.tiles) if i >= 1}
        maxDepth = interceptor._branch_search_depth(branches, 10)
        routes = interceptor._build_backward_routes(interception, branches, maxDepth, 10, None)
        self.assertGreater(len(routes), 0)

        def tilesOf(route: RouteCandidate) -> typing.List[Tile]:
            return list(route.tiles)

        hasForwardAttack = False
        hasRearGather = False
        hasPerpendicular = False
        for route in routes:
            tiles = tilesOf(route)
            for i in range(1, len(tiles)):
                pred, cur = tiles[i - 1], tiles[i]
                predStep = stepOf.get(pred.tile_index)
                curStep = stepOf.get(cur.tile_index)
                if predStep is not None and curStep is not None:
                    # On-branch forward moves may only go to earlier-or-equal
                    # steps (gather from behind), never further down the path.
                    self.assertLessEqual(
                        curStep, predStep,
                        f'route backs down branch: {[(t.x, t.y) for t in tiles]}',
                    )
                # The specific illegal backing-up hop (1,3) -> (0,3) must never appear.
                self.assertFalse(
                    (pred.x, pred.y) == (1, 3) and (cur.x, cur.y) == (0, 3),
                    f'route backs up: {[(t.x, t.y) for t in tiles]}',
                )
            for i in range(len(tiles) - 1):
                if (tiles[i].x, tiles[i].y) == (1, 3) and (tiles[i + 1].x, tiles[i + 1].y) == (1, 2):
                    hasForwardAttack = True
                if ((tiles[i].x, tiles[i].y) == (0, 3)
                        and (tiles[i + 1].x, tiles[i + 1].y) == (1, 3)
                        and i + 2 < len(tiles)
                        and (tiles[i + 2].x, tiles[i + 2].y) == (1, 2)):
                    hasRearGather = True
                if (tiles[i].x, tiles[i].y) == (2, 3) and (tiles[i + 1].x, tiles[i + 1].y) == (1, 3):
                    hasPerpendicular = True
        self.assertTrue(hasForwardAttack, 'expected a forward attack route (1,3)->(1,2)')
        self.assertTrue(hasRearGather, 'expected a rear-to-front gather route (0,3)->(1,3)->(1,2)')
        self.assertTrue(hasPerpendicular, 'expected a perpendicular cut-off route via (2,3)')

    def test_depth_zero_enemy_seed_keeps_direct_trade_route(self) -> None:
        """A depth-0 enemy contact seed must not charge its own army into
        required/delta_army: a 103 stack adjacent to a 133 enemy stack keeps
        the direct 1-step trade route instead of being evicted by 1-army
        friendly suffixes competing for the same frontier bucket (t886)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        enemy = self._set(map, 1, 1, 1, 133)
        src = self._set(map, 1, 0, 0, 103)
        # Second threat branch sweeps east; friendly 1-army tiles adjacent to
        # it seed competing low-required suffixes into src's frontier bucket.
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, -1, 0)
        self._set(map, 0, 3, -1, 0)
        self._set(map, 2, 1, -1, 0)
        self._set(map, 3, 1, -1, 0)
        self._set(map, 3, 0, -1, 0)
        self._set(map, 2, 0, 0, 1)
        self._set(map, 2, 2, 0, 1)
        threatA = self._threat(
            map, [(1, 1), (1, 2), (1, 3), (0, 3)], ThreatType.Econ, 60.0, turns=3,
        )
        threatB = self._threat(
            map, [(1, 1), (2, 1), (3, 1), (3, 0)], ThreatType.Econ, 60.0, turns=3,
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threatA, threatB], 10,
        )
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        self.assertGreaterEqual(len(branches), 1)
        maxDepth = interceptor._branch_search_depth(branches, 10)
        routes = interceptor._build_backward_routes(interception, branches, maxDepth, 10, None)
        direct = [
            r for r in routes
            if r.source is src and len(r.tiles) == 2 and r.tiles[1] is enemy
        ]
        self.assertEqual(
            len(direct),
            1,
            'expected the direct 1-step trade route '
            f'{(src.x, src.y)}->{(enemy.x, enemy.y)}, '
            f'got {sorted({tuple((t.x, t.y) for t in r.tiles) for r in routes})}',
        )
        # required must be the engage threshold (1), not enemy army + 2; the
        # only delta is the -1 move cost, not -133 enemy-stack subtraction.
        self.assertEqual(direct[0].required, 1)
        self.assertAlmostEqual(direct[0].delta_army, -1.0, places=5)

    def test_lethal_trade_strips_army_and_emits_despite_zero_blocked(self) -> None:
        """A 103 stack trading into a 133 lethal-stack origin strips ~100 army:
        lethalStripped >= 10 must certify the option even when the surviving
        enemy still completes the branch (blocked == 0, payoff < 0)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        enemy = self._set(map, 1, 1, 1, 133)
        src = self._set(map, 1, 2, 0, 103)
        self._set(map, 0, 1, -1, 0)
        # (0,0) is already our general; the Kill threat path ends on it.
        threat = self._threat(
            map,
            [(1, 1), (0, 1), (0, 0)],
            ThreatType.Kill, 200.0, turns=2,
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        # The open 4x4 map has a second disjoint shortest kill flank
        # ((1,1)->(1,0)->(0,0)), so the engine may synthesize it as an extra
        # kill-general branch alongside the recorded threat path.
        self.assertGreaterEqual(len(branches), 1)
        self.assertTrue(all(b.is_kill_general for b in branches))

        options = interceptor._get_intercept_plan_options(interception, 10, None)
        direct = [
            opt for opt in options.values()
            if opt.path.start.tile is src
            and opt.path.start.next is not None
            and opt.path.start.next.tile is enemy
        ]
        self.assertGreater(
            len(direct),
            0,
            'expected a lethal-strip option '
            f'{(src.x, src.y)}->{(enemy.x, enemy.y)}; got '
            f'{[(o.path.start.tile.x, o.path.start.tile.y) for o in options.values()]}',
        )
        self.assertGreater(direct[0].damage_blocked, 0.0)

    # ------------------------------------------------------------------
    # Damage-accounting regressions (t195 / t885 / t334)
    # ------------------------------------------------------------------

    def test_late_tap_blocks_nothing_and_emits_no_option(self) -> None:
        """A tap that lands after the enemy already dealt its damage must not
        count pre-hit captures as blocked (t195): total_enemy_damage equals the
        full branch damage, so no intercept option is emitted."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        e = self._set(map, 1, 1, 1, 20)
        for x, y in ((1, 2), (1, 3), (0, 3), (0, 2)):
            self._set(map, x, y, -1, 0)
        src = self._set(map, 2, 3, 0, 4)
        self._set(map, 0, 0, 0, 1, isGeneral=True)
        threat = self._threat(
            map,
            [(1, 1), (1, 2), (1, 3), (0, 3), (0, 2)],
            ThreatType.Econ, 80.0, turns=4,
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        self.assertEqual(len(branches), 1)
        branch = branches[0]
        self.assertGreater(branch.total_damage, 0.0)

        # The only friendly stack arrives at (1,3) on step 1 and is wiped by
        # the head-on contest on step 2 — long after the enemy took (1,2).
        candidate = RouteCandidate(
            source=src,
            tiles=[src, map.At(1, 3)],
            move_half_flags=[False],
            depth=1,
            contact_tile=map.At(1, 3),
            deadline=1,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        ev = interceptor._evaluate_candidate_against_branch(candidate, branch, 10)
        self.assertTrue(ev.collision.collided)
        self.assertAlmostEqual(
            ev.total_enemy_damage,
            branch.total_damage,
            places=5,
            msg='late tap must count every damage step, including pre-hit captures',
        )
        self.assertLessEqual(ev.payoff, ev.route_econ + ev.recap_turns * RECAPTURE_VALUE)

        options = interceptor._get_intercept_plan_options(interception, 10, None)
        self.assertEqual(
            len(options),
            0,
            f'late tap with blocked==0 must emit no option, got {list(options.values())}',
        )

    def test_dead_half_split_gets_no_recapture_credit(self) -> None:
        """A half-split whose moving half loses the flank attack leaves only the
        stationary reserve back at the source — friendly_remaining and
        recap_turns must both be 0 (t885 guard)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        e = self._set(map, 1, 1, 1, 12)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 0, 2, -1, 0)
        f = self._set(map, 1, 0, 0, 22)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, map.At(1, 2), map.At(0, 2)], [12, 0, 0])

        result = self._collision(
            interceptor,
            [f, e],
            branch,
            half_flags=[True],
            turns_left=10,
        )
        self.assertTrue(result.collided)
        self.assertEqual(result.contact_tile, e)
        # 11 vs 12: the moving half dies; only the 11 reserve stays at (1,0).
        self.assertEqual(result.friendly_remaining, 0)

        candidate = RouteCandidate(
            source=f,
            tiles=[f, e],
            move_half_flags=[True],
            depth=1,
            contact_tile=e,
            deadline=1,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=True,
        )
        ev = interceptor._evaluate_candidate_against_branch(candidate, branch, 10)
        self.assertEqual(ev.collision.friendly_remaining, 0)
        self.assertEqual(ev.recap_turns, 0)

    def test_zero_damage_branch_keeps_positive_minimax_score(self) -> None:
        """A harmless branch (total_damage == 0) yields total_enemy_damage == 0,
        so minimaxScore stays high instead of flattening every action (t334)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Same-team corridor: the enemy reinforces forward and deals nothing.
        e1 = self._set(map, 1, 1, 1, 10)
        e2 = self._set(map, 1, 2, 1, 5)
        e3 = self._set(map, 1, 3, 1, 5)
        # Route stays >=2 tiles from every branch tile, so the parked lunge
        # can never reach it and both evals end uncollided.
        f = self._set(map, 0, 0, 0, 15, isGeneral=True)
        interceptor = self._interceptor(map, general, enemyGeneral)
        zeroBranch = self._branch(map, [e1, e2, e3], [10, 0, 0])
        self.assertEqual(zeroBranch.total_damage, 0.0)

        def evalRoute(inter: ArmyInterceptor, src: Tile, branch: EnemyBranch, m: MapBase):
            candidate = RouteCandidate(
                source=src,
                tiles=[src, m.At(1, 0)],
                move_half_flags=[False],
                depth=1,
                contact_tile=m.At(1, 0),
                deadline=1,
                route_econ=0.0,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )
            return inter._evaluate_candidate_against_branch(candidate, branch, 10)

        evZero = evalRoute(interceptor, f, zeroBranch, map)
        self.assertEqual(evZero.total_enemy_damage, 0.0)
        self.assertAlmostEqual(
            evZero.payoff,
            evZero.route_econ + evZero.recap_turns * RECAPTURE_VALUE,
            places=5,
        )

        # Contrast: an identical route against a damaging branch must score
        # strictly lower — the zero-damage branch cannot flatten the min.
        map2, general2, enemyGeneral2 = self._load_tiny(turn=10)
        d1 = self._set(map2, 1, 1, 1, 10)
        self._set(map2, 1, 2, -1, 0)
        self._set(map2, 1, 3, -1, 0)
        f2 = self._set(map2, 0, 0, 0, 15, isGeneral=True)
        interceptor2 = self._interceptor(map2, general2, enemyGeneral2)
        dmgBranch = self._branch(map2, [d1, map2.At(1, 2), map2.At(1, 3)], [10, 0, 0])
        self.assertGreater(dmgBranch.total_damage, 0.0)
        evDmg = evalRoute(interceptor2, f2, dmgBranch, map2)
        self.assertGreater(evDmg.total_enemy_damage, 0.0)
        self.assertFalse(evDmg.collision.collided)
        self.assertLess(evDmg.payoff, evZero.payoff)

    def test_reinforcement_onto_general_does_not_lunge_or_double_count(self) -> None:
        """A route ending on our general must hold it (no auto-lunge), count the
        garrison exactly once, keep the surviving enemy alive, and certify a
        positive interceptingArmyRemaining on the emitted option."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 0, 0, 0, 8, isGeneral=True)
        self._set(map, 1, 0, 0, 14)
        self._set(map, 1, 1, 1, 40)
        self._set(map, 0, 1, -1, 0)
        src = map.At(1, 0)
        tiles = [map.At(1, 1), map.At(0, 1), map.At(0, 0)]
        branch = self._branch(map, tiles, [40, 0, 0], is_kill_general=True)
        interceptor = self._interceptor(map, general, enemyGeneral)
        result = self._collision(interceptor, [src, general], branch, turns_left=10)
        self.assertTrue(result.collided)
        # The fight resolves AT the general: the stack holds its post instead
        # of lunging onto the enemy's next tile and abandoning the garrison.
        self.assertIs(result.contact_tile, general)
        # 13 sent + 8 garrison counted exactly once (not 13 + 8 + 8).
        self.assertEqual(result.friendly_army_at_intercept, 21)
        # The 40-army enemy survives the reinforced general (38 - 21 = 17).
        self.assertEqual(result.enemy_remaining, 17)
        self.assertGreater(result.enemy_remaining, 0)

        # Option-level: the certified kill-general trade reports a positive
        # interceptingArmyRemaining, never a missed-branch zero or a
        # recapture-negative.
        threat = self._threat(
            map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 300.0, turns=2,
        )
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        self.assertTrue(
            any(opt.intercepting_army_remaining > 0 for opt in plan.intercept_options.values()),
            f'expected a positive intercepting_army_remaining; got '
            f'{[opt.intercepting_army_remaining for opt in plan.intercept_options.values()]}',
        )

    def test_unintercepted_enemy_keeps_remaining_army_at_branch_end(self) -> None:
        """An enemy that walks its whole branch unopposed is still alive at the
        end: enemy_remaining must never collapse to 0 for a living stack."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 30)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, -1, 0)
        # (2,0) is not adjacent to any branch tile, so the parked stack can
        # never lunge into the enemy's path and the sim stays uncollided.
        parked = self._set(map, 2, 0, 0, 5)
        tiles = [map.At(1, 1), map.At(1, 2), map.At(1, 3)]
        branch = self._branch(map, tiles, [30, 0, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        result = self._collision(interceptor, [parked], branch, turns_left=10)
        self.assertFalse(result.collided)
        self.assertGreater(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_remaining, branch.enemy_army[-1])

    def test_full_move_preferred_over_half_split_on_tie(self) -> None:
        """_should_replace_best_intercept_option prefers a full move over a
        half-split when econValue and worst-case moves tie."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1, isCity=True)
        self._set(map, 2, 3, -1, 0)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)

        def makeOpt(half: bool) -> InterceptionOptionInfo:
            path = self._path(map, [(0, 2), (0, 3)])
            path.start.move_half = half
            opt = InterceptionOptionInfo(
                path=path,
                econValue=10.0,
                turns=3,
                damageBlocked=5.0,
                interceptingArmyRemaining=4,
                bestCaseInterceptMoves=2,
                worstCaseInterceptMoves=3,
                recaptureTurns=0,
                requiredDelay=0,
                friendlyArmyReachingIntercept=8,
            )
            opt.intercept = plan
            return opt

        fullOpt = makeOpt(False)
        halfOpt = makeOpt(True)
        interceptor = self._interceptor(map, general, enemyGeneral)
        # Full candidate replaces a tied half-split incumbent...
        self.assertTrue(
            interceptor._should_replace_best_intercept_option(plan, halfOpt, fullOpt))
        # ...and a half-split candidate never replaces a tied full incumbent.
        self.assertFalse(
            interceptor._should_replace_best_intercept_option(plan, fullOpt, halfOpt))

    # ------------------------------------------------------------------
    # Failed-attack remainder / general safety / HOLD gates / speed caps
    # ------------------------------------------------------------------

    def _eval(
        self,
        tile: Tile,
        enemy_remaining: int = 0,
        residual_damage: float = 0.0,
        total_enemy_damage: float = 0.0,
        friendly_remaining: int = 0,
        collided: bool = True,
        hit_turn: int = 2,
    ) -> ActionBranchEval:
        """Fabricate an ActionBranchEval with the given collision outcome."""
        collision = BranchCollisionResult()
        collision.collided = collided
        collision.hit_turn = hit_turn
        collision.enemy_remaining = enemy_remaining
        collision.residual_damage = residual_damage
        collision.friendly_remaining = friendly_remaining
        collision.friendly_army_at_intercept = friendly_remaining
        candidate = RouteCandidate(
            source=tile,
            tiles=[tile],
            move_half_flags=[],
            depth=1,
            contact_tile=tile,
            deadline=1,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        return ActionBranchEval(
            collision=collision,
            candidate=candidate,
            payoff=0.0,
            recap_turns=0,
            contact_turn=hit_turn,
            route_econ=0.0,
            residual_damage=residual_damage,
            total_enemy_damage=total_enemy_damage,
            blocked_damage=0.0,
            friendly_remaining=friendly_remaining,
            enemy_remaining=enemy_remaining,
            base_len=1,
        )

    def test_failed_enemy_attack_leaves_no_threatening_remainder(self) -> None:
        """An enemy attack that fails leaves only an immobile 1-army: the
        simulator must report enemy_remaining == 0 and resume -1, never a
        phantom +1 that flips interceptingArmyRemaining positive."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        park = self._set(map, 1, 2, 0, 15)
        e = self._set(map, 1, 1, 1, 12)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, park], [12, 0])
        # delay=1 parks the 15-stack; the enemy's 11-sent attack fails and
        # only its immobile 1-army garrison remains.
        result = self._collision(interceptor, [park], branch, delay=1, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.friendly_remaining, 4)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_resume_index, -1)
        self.assertEqual(result.residual_damage, 0.0)

    def test_crushing_win_reports_negative_intercepting_army_remaining(self) -> None:
        """When every defense branch wipes the enemy, options must report a
        NEGATIVE interceptingArmyRemaining (surviving friendly recapture
        army) — the phantom +1 leftover made BotDefense read crushing wins
        as 'not kill-capable'."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 6)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, -1, 0)
        self._set(map, 2, 3, -1, 0)
        self._set(map, 0, 1, 0, 20)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        self.assertGreater(len(plan.intercept_options), 0)
        self.assertTrue(
            any(opt.intercepting_army_remaining < 0 for opt in plan.intercept_options.values()),
            f'expected a negative interceptingArmyRemaining; got '
            f'{[opt.intercepting_army_remaining for opt in plan.intercept_options.values()]}',
        )

    def test_action_leaving_general_dead_on_lethal_branch_is_rejected(self) -> None:
        """_action_leaves_general_dead flags any kill-general branch where the
        enemy survives with enough residual to still capture (>= 9.0) or the
        branch was never even collided."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        lethal = self._branch(map, [map.At(1, 1), map.At(0, 0)], [20, 0], is_kill_general=True)
        econ = self._branch(map, [map.At(2, 1), map.At(2, 2)], [8, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        tile = map.At(0, 0)
        branches = [lethal, econ]

        # Enemy dead on the lethal branch -> safe.
        dead = self._eval(tile, enemy_remaining=0, collided=True)
        econDead = self._eval(tile, enemy_remaining=0, collided=True)
        self.assertFalse(
            interceptor._action_leaves_general_dead({0: dead, 1: econDead}, branches))

        # Enemy survives but residual damage is only a chip (< 9.0) -> safe.
        chipped = self._eval(tile, enemy_remaining=4, residual_damage=5.0, collided=True)
        self.assertFalse(
            interceptor._action_leaves_general_dead({0: chipped, 1: econDead}, branches))

        # Enemy survives and still deals general-capture damage -> dead.
        lethalSurvivor = self._eval(tile, enemy_remaining=9, residual_damage=12.0, collided=True)
        self.assertTrue(
            interceptor._action_leaves_general_dead({0: lethalSurvivor, 1: econDead}, branches))

        # Lethal branch never even collided -> dead.
        uncollided = self._eval(tile, enemy_remaining=20, collided=False)
        self.assertTrue(
            interceptor._action_leaves_general_dead({0: uncollided, 1: econDead}, branches))

    def test_plan_emits_no_general_move_that_still_dies(self) -> None:
        """Plan-level smoke: a 25-stack kill threat against a 6-army general
        must not produce any option sourced on the general, while a real
        interceptor elsewhere still emits options."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 0, 0, 0, 6, isGeneral=True)
        self._set(map, 1, 1, 1, 25)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 1, 0, -1, 0)
        self._set(map, 1, 2, 0, 30)
        threat = self._threat(map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 300.0, turns=2)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=4)
        self.assertIsNotNone(plan)
        self.assertGreater(len(plan.intercept_options), 0)
        for opt in plan.intercept_options.values():
            self.assertIsNot(opt.path.start.tile, general)

    def test_hold_lethal_gate_requires_every_lethal_branch_dead(self) -> None:
        """A del1 HOLD may only be emitted when every lethal branch collided
        and every defense-branch enemy is dead — never to certify a delay
        that still leaves a kill threat alive."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        lethal = self._branch(map, [map.At(1, 1), map.At(0, 0)], [20, 0], is_kill_general=True)
        city = self._branch(map, [map.At(2, 1), map.At(2, 2)], [15, 0], is_kill_city=True)
        econ = self._branch(map, [map.At(3, 1), map.At(3, 2)], [8, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        tile = map.At(0, 0)
        branches = [lethal, city, econ]

        def holdEvals(*specs: typing.Dict[str, typing.Any]):
            return {i: self._eval(tile, **kw) for i, kw in enumerate(specs)}

        def defenseEvals(evals: typing.Dict[int, ActionBranchEval]):
            return [evals[i] for i, b in enumerate(branches)
                    if b.is_kill_general or b.is_kill_city]

        # All lethal collided + all defense enemies dead -> certifiable.
        good = holdEvals(
            dict(enemy_remaining=0, collided=True),
            dict(enemy_remaining=0, collided=True),
            dict(enemy_remaining=0, collided=True),
        )
        self.assertTrue(interceptor._hold_kills_all_lethal(
            good, defenseEvals(good), branches))

        # Lethal branch never collided -> not certifiable.
        uncollided = holdEvals(
            dict(enemy_remaining=0, collided=False),
            dict(enemy_remaining=0, collided=True),
            dict(enemy_remaining=0, collided=True),
        )
        self.assertFalse(interceptor._hold_kills_all_lethal(
            uncollided, defenseEvals(uncollided), branches))

        # Defense enemy survives on a lethal branch -> not certifiable.
        survivor = holdEvals(
            dict(enemy_remaining=7, collided=True),
            dict(enemy_remaining=0, collided=True),
            dict(enemy_remaining=0, collided=True),
        )
        self.assertFalse(interceptor._hold_kills_all_lethal(
            survivor, defenseEvals(survivor), branches))

        # No lethal branches at all -> certifiable (gate does not apply).
        econOnly = [econ]
        econEvals = holdEvals(dict(enemy_remaining=3, collided=True))
        self.assertTrue(interceptor._hold_kills_all_lethal(
            econEvals, list(econEvals.values()), econOnly))

    def test_hold_suppression_tolerates_equal_lethal_safety(self) -> None:
        """t885 semantics: HOLD may suppress a premature commit when it is no
        worse than the immediate move on the lethal branch
        (enemy_remaining <= imm + 2 and total_enemy_damage <= imm + 0.5) —
        the immediate 103-vs-133 trade also leaves the enemy alive."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        lethal = self._branch(map, [map.At(1, 1), map.At(0, 0)], [40, 0], is_kill_general=True)
        econ = self._branch(map, [map.At(2, 1), map.At(2, 2)], [8, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        tile = map.At(0, 0)
        branches = [lethal, econ]

        # Immediate leaves 28 remaining / 10.0 damage; HOLD matches it -> safe.
        imm = {
            0: self._eval(tile, enemy_remaining=28, total_enemy_damage=10.0, friendly_remaining=0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        hold = {
            0: self._eval(tile, enemy_remaining=28, total_enemy_damage=10.0, friendly_remaining=103),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0, friendly_remaining=103),
        }
        self.assertTrue(interceptor._hold_is_lethal_safe(hold, imm, branches))

        # HOLD kills outright -> safe.
        holdKill = {
            0: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertTrue(interceptor._hold_is_lethal_safe(holdKill, imm, branches))

        # HOLD deals much more damage -> NOT safe (immediate was better).
        holdWorse = {
            0: self._eval(tile, enemy_remaining=28, total_enemy_damage=20.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertFalse(interceptor._hold_is_lethal_safe(holdWorse, imm, branches))

        # HOLD uncollided on the lethal branch -> NOT safe.
        holdUncollided = {
            0: self._eval(tile, enemy_remaining=40, collided=False),
            1: self._eval(tile, enemy_remaining=0, collided=True),
        }
        self.assertFalse(interceptor._hold_is_lethal_safe(holdUncollided, imm, branches))

    def test_first_actions_cap_routes_per_group_at_four(self) -> None:
        """_build_first_actions keeps at most 4 distinct routes per
        (src, dest, half) group — the branch-covering reserve plus the
        diverse representatives and best-heuristic routes survive, so deep
        routes beyond the cap are not evicted while collision sims stay
        bounded (t708 in-suite budget)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        src = self._set(map, 0, 2, 0, 20)
        dest = map.At(0, 3)
        ends = [
            map.At(1, 3), map.At(2, 3), map.At(3, 2), map.At(3, 1),
            map.At(2, 2), map.At(1, 1), map.At(0, 1), map.At(1, 0),
            map.At(2, 0),
        ]

        def route(end: Tile, deadline: int, econ: float) -> RouteCandidate:
            return RouteCandidate(
                source=src,
                tiles=[src, dest, end],
                move_half_flags=[False, False],
                depth=2,
                contact_tile=end,
                deadline=deadline,
                route_econ=econ,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )

        # econ ranks the heuristic (same src/army/depth); rEarly's deadline=1
        # earns it a diverse-pick slot despite the lowest econ.
        rBest = route(ends[0], 9, 9.0)    # best heuristic + richest econ
        rEarly = route(ends[1], 1, 1.0)   # earliest deadline
        midEcons = [route(ends[i], float(10 - i), float(10 - i)) for i in range(2, 9)]
        # midEcons econs/deadlines: 8..2 -> heuristic ranks 2..8 after rBest.
        routes = [rBest, rEarly] + midEcons
        e = self._set(map, 3, 3, 1, 10)
        branch = self._branch(map, [e, map.At(2, 3)], [10, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        actions = interceptor._build_first_actions(routes, [branch])
        group = [a for a in actions if a.source is src and a.first_dest is dest]
        self.assertEqual(len(group), 1)
        self.assertEqual(len(group[0].routes), 4)
        survivors = set(group[0].routes)
        # rBest (branch-covering reserve + best heuristic) + rEarly (earliest
        # deadline) + the two best-heuristic mid routes.
        self.assertIn(rBest, survivors)
        self.assertIn(rEarly, survivors)
        self.assertEqual(len(survivors & set(midEcons)), 2)
        # The five lowest-econ mid routes are the ones evicted by the cap.
        evicted = [r for r in midEcons if r not in survivors]
        self.assertEqual(len(evicted), 5)
        self.assertEqual({r.route_econ for r in evicted}, {2.0, 3.0, 4.0, 5.0, 6.0})

    def test_cheap_recap_bound_is_upper_bound_of_exact(self) -> None:
        """cheapRecap ranking uses min(roundCap, armyCap) — always >= the
        exact contiguous-capacity bound — while fr <= 2 skips the BFS."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        enemyTile = map.At(1, 1)
        self._set(map, 1, 1, 1, 10)
        self._set(map, 1, 2, -1, 0)
        e = map.At(1, 1)
        branch = self._branch(map, [e, map.At(1, 2)], [10, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        candidate = RouteCandidate(
            source=tile,
            tiles=[tile, enemyTile],
            move_half_flags=[False],
            depth=1,
            contact_tile=enemyTile,
            deadline=1,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        collision = BranchCollisionResult()
        collision.collided = True
        collision.hit_turn = 1
        collision.friendly_remaining = 10
        collision.enemy_trail_tiles = 0
        cheap = interceptor._route_recapture_turns(
            collision, candidate, branch, 10, 1, cheap=True)
        exact = interceptor._route_recapture_turns(
            collision, candidate, branch, 10, 1, cheap=False)
        self.assertGreater(cheap, 0)
        self.assertGreaterEqual(cheap, exact)

        # friendly_remaining <= 2 can never recapture: both modes return 0.
        collision.friendly_remaining = 2
        self.assertEqual(interceptor._route_recapture_turns(
            collision, candidate, branch, 10, 1, cheap=True), 0)
        self.assertEqual(interceptor._route_recapture_turns(
            collision, candidate, branch, 10, 1, cheap=False), 0)

    def test_recapture_capacity_bound_shares_cache_across_army_caps(self) -> None:
        """_recapture_capacity_bound caches min(C, 25) once per route (keyed
        without armyCap) and returns min(armyCap, cached): exact for every
        armyCap while the enemy component is under 25 tiles, and different
        armyCap queries share a single BFS."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Enemy component: (1,3),(2,3),(2,2) join the (3,3) general = 4 tiles.
        self._set(map, 1, 3, 1, 5)
        self._set(map, 2, 3, 1, 5)
        self._set(map, 2, 2, 1, 5)
        interceptor = self._interceptor(map, general, enemyGeneral)
        candidate = RouteCandidate(
            source=map.At(0, 3),
            tiles=[map.At(0, 3), map.At(2, 3)],
            move_half_flags=[False],
            depth=2,
            contact_tile=map.At(2, 3),
            deadline=2,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        # Component of 4 minus the 1 explicit path target = capacity 3, so
        # min(armyCap, 3) for every armyCap — all served by one cached BFS.
        before = len(interceptor._recap_capacity_memo)
        self.assertEqual(
            interceptor._recapture_capacity_bound(candidate, 1, 2), 2)
        self.assertEqual(
            interceptor._recapture_capacity_bound(candidate, 1, 5), 3)
        self.assertEqual(
            interceptor._recapture_capacity_bound(candidate, 1, 100), 3)
        self.assertEqual(len(interceptor._recap_capacity_memo), before + 1)

        # No reachable enemy ground degenerates to the 25 cap: armyCap=30 is
        # clipped to 25 (roundCap <= turnsLeftInCycle binds first in practice).
        openCandidate = RouteCandidate(
            source=map.At(0, 0),
            tiles=[map.At(0, 0), map.At(0, 1)],
            move_half_flags=[False],
            depth=1,
            contact_tile=map.At(0, 1),
            deadline=1,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        self.assertEqual(
            interceptor._recapture_capacity_bound(openCandidate, 1, 10), 10)
        self.assertEqual(
            interceptor._recapture_capacity_bound(openCandidate, 1, 30), 25)
        self.assertEqual(len(interceptor._recap_capacity_memo), before + 2)

    def test_minimax_score_hold_delay_bonus_and_damage_dominance(self) -> None:
        """_minimax_score charges max(depth, contact_turn - delayTurns): an
        identical HOLD outscores the immediate move by exactly +0.25 (t885),
        a 1-step stub that only reaches the threat at turn 6 loses to a real
        4-step path, surviving enemy army is penalized, and an immediate that
        blocks >= 1 extra tile of damage (2.1) still wins decisively."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)

        def ev(damage: float, depth: int, contact_turn: int = 2,
               enemy_remaining: int = 0) -> ActionBranchEval:
            e = self._eval(tile, total_enemy_damage=damage, hit_turn=contact_turn)
            e.candidate.depth = depth
            e.enemy_remaining = enemy_remaining
            return e

        # HOLD (delayTurns=1) beats an identical 1-step adjacent commit by
        # exactly +0.25 — stepping now deals the same damage as waiting, so
        # the delay is free insurance (t885).
        adjacent = ev(10.0, 1, contact_turn=1)
        self.assertAlmostEqual(
            interceptor._minimax_score(adjacent, 1) - interceptor._minimax_score(adjacent, 0),
            0.25,
        )
        self.assertGreater(
            interceptor._minimax_score(adjacent, 1),
            interceptor._minimax_score(adjacent, 0),
        )
        # A >=2-step approach gets NO delay bonus: HOLD only wins on strictly
        # better damage/payoff, so it can never suppress a real approach on a
        # tie (v8: multi-step HOLDs were suppressing defenses).
        approach = ev(10.0, 3)
        self.assertAlmostEqual(
            interceptor._minimax_score(approach, 1) - interceptor._minimax_score(approach, 0),
            0.0,
        )
        self.assertFalse(
            interceptor._minimax_score(approach, 1)
            > interceptor._minimax_score(approach, 0),
        )
        # An immediate move blocking one more tile (2.1 less damage) wins.
        better = ev(7.9, 3)
        self.assertGreater(
            interceptor._minimax_score(better, 0),
            interceptor._minimax_score(approach, 1),
        )
        # A 1-step parked stub reaching the threat only at turn 6 loses to a
        # real 4-step path contacting at turn 4 — depth alone must not win.
        stub = ev(10.0, 1, contact_turn=6)
        realPath = ev(10.0, 4, contact_turn=4)
        self.assertGreater(
            interceptor._minimax_score(realPath, 0),
            interceptor._minimax_score(stub, 0),
        )
        # Surviving enemy army is penalized: the stronger kill wins ties.
        killMore = ev(10.0, 3, enemy_remaining=0)
        killLess = ev(10.0, 3, enemy_remaining=10)
        self.assertGreater(
            interceptor._minimax_score(killMore, 0),
            interceptor._minimax_score(killLess, 0),
        )
        # Deeper routes cost more regardless of the delay bonus.
        deeper = ev(10.0, 5)
        self.assertLess(
            interceptor._minimax_score(deeper, 0),
            interceptor._minimax_score(approach, 0),
        )

    def test_hold_intercepts_before_kill_deadline(self) -> None:
        """del1 HOLD against an is_kill_general branch requires
        hit_turn < threat.turns on every lethal branch — a delayed intercept
        landing at/after the kill turn is fatal even if it eventually wins."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        lethal = self._branch(map, [map.At(1, 1), map.At(0, 0)], [20, 0], is_kill_general=True)
        self._set(map, 1, 1, 1, 20)
        lethal.threat = self._threat(map, [(1, 1), (0, 0)], turns=4)
        econ = self._branch(map, [map.At(2, 1), map.At(2, 2)], [8, 0])
        branches = [lethal, econ]

        # Intercept at turn 3 < threat kill turn 4 -> certifiable.
        early = {0: self._eval(tile, hit_turn=3), 1: self._eval(tile, hit_turn=3)}
        self.assertTrue(interceptor._hold_intercepts_before_kill_deadline(early, branches))

        # hit_turn == threat.turns is NOT strictly earlier -> rejected.
        late = {0: self._eval(tile, hit_turn=4), 1: self._eval(tile, hit_turn=3)}
        self.assertFalse(interceptor._hold_intercepts_before_kill_deadline(late, branches))

        # Uncollided lethal eval (hit_turn=1000) -> rejected.
        uncollided = {
            0: self._eval(tile, hit_turn=1000, collided=False),
            1: self._eval(tile, hit_turn=3),
        }
        self.assertFalse(interceptor._hold_intercepts_before_kill_deadline(uncollided, branches))

        # No kill-general branches -> the gate does not apply.
        self.assertTrue(interceptor._hold_intercepts_before_kill_deadline(
            {0: self._eval(tile, hit_turn=9)}, [econ]))

    def test_hold_lethal_no_worse_than_reference(self) -> None:
        """When even the immediate cannot kill the lethal threat (t885
        103-vs-131), a HOLD that is no worse than the reference immediate on
        every lethal branch stays emittable; a strictly worse one does not."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        lethal = self._branch(map, [map.At(1, 1), map.At(0, 0)], [40, 0], is_kill_general=True)
        city = self._branch(map, [map.At(2, 1), map.At(2, 2)], [30, 0], is_kill_city=True)
        econ = self._branch(map, [map.At(3, 1), map.At(3, 2)], [8, 0])
        branches = [lethal, city, econ]

        # Reference immediate: lethal leaves 31 remaining / 10.0 damage.
        ref = {
            0: self._eval(tile, enemy_remaining=31, total_enemy_damage=10.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            2: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        # HOLD matching the immediate within tolerance -> safe.
        holdMatch = {
            0: self._eval(tile, enemy_remaining=32, total_enemy_damage=10.4),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            2: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertTrue(interceptor._hold_lethal_no_worse_than(holdMatch, branches, ref))

        # HOLD kills outright -> safe.
        holdKill = {
            0: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            2: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertTrue(interceptor._hold_lethal_no_worse_than(holdKill, branches, ref))

        # HOLD leaves meaningfully more enemy on the lethal branch -> unsafe.
        holdWorse = {
            0: self._eval(tile, enemy_remaining=40, total_enemy_damage=10.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            2: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertFalse(interceptor._hold_lethal_no_worse_than(holdWorse, branches, ref))

        # HOLD uncollided on the kill-city branch -> unsafe (city is lethal too).
        holdCityMiss = {
            0: self._eval(tile, enemy_remaining=31, total_enemy_damage=10.0),
            1: self._eval(tile, enemy_remaining=5, collided=False),
            2: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertFalse(interceptor._hold_lethal_no_worse_than(holdCityMiss, branches, ref))

        # Non-lethal branches are ignored entirely.
        econOnly = [econ]
        self.assertTrue(interceptor._hold_lethal_no_worse_than(
            {0: self._eval(tile, enemy_remaining=99, collided=False)}, econOnly, ref))

    # ------------------------------------------------------------------
    # First-action grouping / alternate kill flanks / general seeding
    # ------------------------------------------------------------------

    def test_first_actions_emit_single_capped_half_split_per_group(self) -> None:
        """A (src, dest) group with many full-move routes yields exactly ONE
        half-split FirstAction reusing the capped route list — the old loop
        appended one duplicate per route and crowded real sources out."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        src = self._set(map, 0, 2, 0, 20)
        dest = map.At(0, 3)
        ends = [
            map.At(1, 3), map.At(2, 3), map.At(3, 2), map.At(3, 1),
            map.At(2, 2), map.At(1, 1), map.At(0, 1), map.At(1, 0),
            map.At(2, 0), map.At(3, 0),
        ]
        routes = [
            RouteCandidate(
                source=src,
                tiles=[src, dest, end],
                move_half_flags=[False, False],
                depth=2,
                contact_tile=end,
                deadline=5,
                route_econ=float(10 - i),
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )
            for i, end in enumerate(ends)
        ]
        e1 = self._set(map, 3, 3, 1, 10)
        e2 = self._set(map, 2, 1, 1, 8)
        b1 = self._branch(map, [e1, map.At(2, 3)], [10, 0])
        b2 = self._branch(map, [e2, map.At(2, 2)], [8, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        actions = interceptor._build_first_actions(routes, [b1, b2])
        halfActions = [
            a for a in actions
            if a.move_half and a.source is src and a.first_dest is dest
        ]
        self.assertEqual(len(halfActions), 1)
        self.assertLessEqual(len(halfActions[0].routes), 6)
        # The full-move twin still exists alongside the single half split.
        fullActions = [
            a for a in actions
            if not a.move_half and a.source is src and a.first_dest is dest
        ]
        self.assertEqual(len(fullActions), 1)

    def test_first_actions_reserve_route_per_enemy_branch(self) -> None:
        """When a (src, dest) group exceeds the cap, each enemy branch keeps
        its best covering route instead of one dominant branch evicting the
        continuations aimed at the others (Cluster B)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        src = self._set(map, 0, 2, 0, 20)
        dest = map.At(0, 3)
        s0 = self._set(map, 1, 1, 1, 10)
        s1 = self._set(map, 2, 1, 1, 10)
        s2 = self._set(map, 3, 1, 1, 10)
        # Branch tile sets are pairwise non-adjacent to the other groups'
        # route endpoints so only the contact tile itself can cover a branch.
        b0 = self._branch(map, [s0, map.At(1, 3), map.At(2, 3)], [10, 0, 0])
        b1 = self._branch(map, [s1, map.At(3, 1), map.At(3, 0)], [10, 0, 0])
        b2 = self._branch(map, [s2, map.At(0, 1), map.At(1, 1)], [10, 0, 0])
        branches = [b0, b1, b2]

        def route(end: Tile, econ: float, deadline: int) -> RouteCandidate:
            return RouteCandidate(
                source=src,
                tiles=[src, dest, end],
                move_half_flags=[False, False],
                depth=2,
                contact_tile=end,
                deadline=deadline,
                route_econ=econ,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )

        # Eight high-econ routes all cover branch 0; one low-econ route each
        # covers branches 1 and 2. cap = max(6, 3 + 2) = 6.
        b0Ends = [map.At(1, 3), map.At(2, 3)]
        routes = [route(b0Ends[i % 2], float(10 - i), 1) for i in range(8)]
        rB1 = route(map.At(3, 1), 1.0, 9)
        rB2 = route(map.At(0, 1), 1.0, 9)
        routes += [rB1, rB2]
        interceptor = self._interceptor(map, general, enemyGeneral)
        actions = interceptor._build_first_actions(routes, branches)
        group = [
            a for a in actions
            if a.source is src and a.first_dest is dest and not a.move_half
        ]
        self.assertEqual(len(group), 1)
        survivors = set(group[0].routes)
        self.assertLessEqual(len(survivors), 6)
        # Both minority-branch routes survive via per-branch reservation even
        # though every branch-0 route outranks them on heuristic.
        self.assertIn(rB1, survivors)
        self.assertIn(rB2, survivors)

    def test_enemy_branches_synthesize_opposite_flank_kill(self) -> None:
        """On open ground two disjoint shortest kill paths exist; the engine
        must keep both so blocking one flank cannot certify wct."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 20)
        # (0,0) is our general; the recorded Kill path ends on it via (0,1),
        # while (1,0) is an equal-length opposite flank.
        threat = self._threat(
            map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 200.0, turns=2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        killBranches = [b for b in branches if b.is_kill_general]
        self.assertEqual(len(killBranches), 2)
        secondSteps = {b.tiles[1] for b in killBranches}
        self.assertEqual(secondSteps, {map.At(0, 1), map.At(1, 0)})
        # Both flanks still arrive at our general with army left.
        for b in killBranches:
            self.assertEqual(b.tiles[-1], general)
            self.assertGreater(b.enemy_army[-1], 0)

    def test_backward_routes_do_not_seed_own_general_upstream(self) -> None:
        """A kill-general branch with upstream tiles must not seed our own
        general as an intercept contact — stepping onto it is a
        gather-defense reinforcement, not an upstream block (t148)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 20)
        self._set(map, 0, 2, 0, 20)
        self._set(map, 2, 0, 0, 15)
        threat = self._threat(
            map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 200.0, turns=2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        maxDepth = interceptor._branch_search_depth(branches, 10)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 10, None)
        self.assertGreater(len(routes), 0)
        self.assertTrue(
            all(r.contact_tile is not general for r in routes),
            f'general seeded as contact: '
            f'{[[(t.x, t.y) for t in r.tiles] for r in routes if r.contact_tile is general]}',
        )

    # ------------------------------------------------------------------
    # v7: HOLD recapture pricing, alt-flank gates, collision quiescence
    # ------------------------------------------------------------------

    def test_hold_options_charge_recapture_turns_into_turns(self) -> None:
        """A del1 HOLD must price rc recaptures as rc extra turns.

        The v6 bug emitted ONE del1 option whose econValue included
        recap_turns * RECAPTURE_VALUE while turns stayed at the base contact
        turn — a rc=9 HOLD priced as "3t (7.7vt)" crushed every real immediate
        (t138 intercept_with_large_tile). The fix emits one option per rc
        rung at turns = holdContactTurn + rc, so turns must always cover
        recapture_turns plus the delay's own turn. The 4x4 fixture's HOLD
        wins only near-tie trades (armyCap 0 -> rc 0), so the invariant is
        asserted on every emitted option: it is exactly what the buggy
        single-shot pricing violated whenever rc > 0."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 22)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 0, 2, 0, 20)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 2, 1, -1, 0)
        self._set(map, 1, 0, 0, 1, isCity=True)
        threat = self._threat(map, [(1, 1), (0, 1), (0, 0)], ThreatType.Econ, 60.0, turns=2)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        options = list(plan.intercept_options.values())
        self.assertTrue(any(o.requiredDelay == 1 for o in options))
        for opt in options:
            # turns = contactTurn + rc with contactTurn >= requiredDelay + depth;
            # the buggy emitter produced turns < rc + delay whenever rc > 0.
            self.assertGreaterEqual(
                opt.turns, opt.recapture_turns + opt.requiredDelay,
                f'option priced rc={opt.recapture_turns} into only {opt.turns}t '
                f'(del={opt.requiredDelay})')

    def test_alt_flank_not_synthesized_for_kill_city(self) -> None:
        """Synthetic opposite-flank branches are kill-general only: a second
        disjoint shortest path to a city must NOT be minted (v6 city-defense
        regressions: defend_city_from_inbound, defend_city_and_then_die)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 20)
        # Our city at (0,2); two equal-length flanks reach it ((0,1) and (1,2)).
        self._set(map, 0, 2, 0, 5, isCity=True)
        threat = self._threat(
            map, [(1, 1), (0, 1), (0, 2)], ThreatType.Kill, 200.0, turns=2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        cityBranches = [b for b in branches if b.is_kill_city]
        self.assertEqual(len(cityBranches), 1)
        # No synthetic general-kill branch may appear either.
        self.assertEqual(len([b for b in branches if b.is_kill_general]), 0)

    def test_alt_flank_skips_large_sibling_enemy_stack(self) -> None:
        """The flank BFS must never absorb a large enemy stack off the base
        path: army > 3 tiles outside the branch are unwalkable for the
        alternate (t588 minted an ear=131 phantom over the 131-stack)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 20)
        # (1,0) is the ONLY alternate first step to our general (0,0) when
        # (0,1) is avoided; a 50-army enemy stack there must block synthesis.
        self._set(map, 1, 0, 1, 50)
        threat = self._threat(
            map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 200.0, turns=2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        killBranches = [b for b in branches if b.is_kill_general]
        self.assertEqual(len(killBranches), 1)
        self.assertEqual(killBranches[0].tiles[1], map.At(0, 1))

    def test_alt_flank_allows_small_enemy_stack_step(self) -> None:
        """Control for the army>3 gate: a 2-army enemy stack on the alternate
        flank does not block synthesis (same-team reinforcement keeps the
        kill alive, and arrival army stays within base+5)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 20)
        self._set(map, 1, 0, 1, 2)
        threat = self._threat(
            map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 200.0, turns=2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        killBranches = [b for b in branches if b.is_kill_general]
        self.assertEqual(len(killBranches), 2)
        secondSteps = {b.tiles[1] for b in killBranches}
        self.assertEqual(secondSteps, {map.At(0, 1), map.At(1, 0)})

    def test_collision_quiescence_break_matches_full_result(self) -> None:
        """Tightened maxSteps + early quiescence break: a parked friendly stack
        that can never reach the branch and an enemy that finishes its route
        must produce the same uncollided result a full-length run gave —
        enemy_remaining at branch end, zero route econ, untouched damage."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 30)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, -1, 0)
        # (2,0) is not adjacent to any branch tile: no lunge, route length 1.
        parked = self._set(map, 2, 0, 0, 5)
        tiles = [map.At(1, 1), map.At(1, 2), map.At(1, 3)]
        branch = self._branch(map, tiles, [30, 0, 0])
        interceptor = self._interceptor(map, general, enemyGeneral)
        result = self._collision(interceptor, [parked], branch, turns_left=10)
        self.assertFalse(result.collided)
        self.assertEqual(result.enemy_remaining, branch.enemy_army[-1])
        self.assertEqual(result.friendly_remaining, 5)
        self.assertEqual(result.residual_damage, branch.total_damage)
        self.assertEqual(result.route_econ, 0.0)
        self.assertEqual(result.hit_turn, 1000)

    # ------------------------------------------------------------------
    # v9: 2v2 teammate sources, blk=0.0 recapture floor
    # ------------------------------------------------------------------

    def test_teammate_tile_never_emitted_as_intercept_source(self) -> None:
        """In 2v2 a teammate-owned tile is friendly for TRANSIT/reinforcement
        but can never be a RouteCandidate/FirstAction/option SOURCE — the bot
        does not control the ally's moves, so emitting one submits an illegal
        move (the v8 'select_move returned a move from a tile we didn't own'
        crashes in the 2v2 defense tests)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Fake a 2v2 team: player 2 shares player 0's team id, so its tiles
        # are friendly (is_tile_friendly) while player != map.player_index.
        map.team_ids_by_player_index[2] = map.team_ids_by_player_index[0]
        for x in range(4):
            for y in range(4):
                if (x, y) not in [(0, 0), (3, 3)]:
                    self._set(map, x, y, -1, 0)
        self._set(map, 1, 1, 1, 14)
        ally = self._set(map, 0, 2, 2, 30)
        self._set(map, 0, 3, 0, 15)
        self.assertTrue(map.is_tile_friendly(ally))
        self.assertNotEqual(ally.player, map.player_index)
        threat = self._threat(
            map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info([threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        maxDepth = interceptor._branch_search_depth(branches, 10)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 10, None)
        self.assertGreater(len(routes), 0)
        self.assertTrue(
            all(r.source.player == map.player_index for r in routes),
            f'teammate tile emitted as route source: '
            f'{[(r.source.x, r.source.y, r.source.player) for r in routes if r.source.player != map.player_index]}',
        )
        firstActions = interceptor._build_first_actions(routes, branches)
        self.assertTrue(
            all(a.source.player == map.player_index for a in firstActions),
            f'teammate tile emitted as first-action source: '
            f'{[(a.source.x, a.source.y, a.source.player) for a in firstActions if a.source.player != map.player_index]}',
        )
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        options = list(plan.intercept_options.values())
        self.assertGreater(len(options), 0)
        self.assertTrue(
            all(o.path.start.tile.player == map.player_index for o in options),
            f'teammate tile emitted as option source: '
            f'{[(o.path.start.tile.x, o.path.start.tile.y, o.path.start.tile.player) for o in options if o.path.start.tile.player != map.player_index]}',
        )

    def test_zero_blocked_options_never_emit_recapture_below_two(self) -> None:
        """Non-lethal options (effectiveBlocked <= 0) must start their
        recapture rungs at rc=2 — a route that blocks zero damage is not an
        intercept, and emitting rc=0/1 with blk=0.0 wasted t144's turn on a
        slippery zero-damage tap."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 0, 1, 0, 1, isCity=True)
        self._set(map, 0, 2, -1, 0)
        self._set(map, 0, 3, -1, 0)
        self._set(map, 1, 0, 0, 1, isCity=True)
        self._set(map, 2, 0, 0, 1, isCity=True)
        self._set(map, 1, 3, 0, 20)
        self._set(map, 2, 1, -1, 0)
        self._set(map, 2, 2, -1, 0)
        self._set(map, 2, 3, -1, 0)
        self._set(map, 3, 0, -1, 0)
        self._set(map, 3, 1, 0, 1, isCity=True)
        self._set(map, 3, 2, -1, 0)
        self._set(map, 3, 3, 1, 30, isGeneral=True)
        map.convert_tile_to_mountain(map.At(1, 2))
        map.At(1, 2)._recalc_derived()
        map.convert_tile_to_mountain(map.At(1, 0))
        map.At(1, 0)._recalc_derived()
        tWest = self._threat(
            map,
            [(1, 1), (0, 1), (0, 2), (0, 3), (0, 2), (0, 1)],
            ThreatType.Econ, 60.0, turns=5,
        )
        tEast = self._threat(
            map,
            [(1, 1), (2, 1), (3, 1), (3, 2), (2, 2), (2, 1), (2, 0)],
            ThreatType.Econ, 60.0, turns=6,
        )
        plan = self._plan(map, general, enemyGeneral, [tWest, tEast], turnsLeft=10)
        self.assertIsNotNone(plan)
        options = list(plan.intercept_options.values())
        self.assertGreater(len(options), 0)
        zeroBlocked = [o for o in options if o.damage_blocked <= 0.0]
        # The fixture must actually exercise the gate: it emits genuine
        # trail recaptures whose blocked damage is zero.
        self.assertTrue(
            any(o.recapture_turns >= 2 for o in zeroBlocked),
            f'expected blk<=0 trail-recapture options; got '
            f'{[(round(o.damage_blocked, 2), o.recapture_turns) for o in options]}',
        )
        for opt in zeroBlocked:
            self.assertGreaterEqual(
                opt.recapture_turns, 2,
                f'blk={opt.damage_blocked} option emitted rc={opt.recapture_turns} '
                f'(< 2): a zero-damage tap is not an intercept',
            )

    # ------------------------------------------------------------------
    # v10/v11: own-general lunge / HOLD depth gate
    # ------------------------------------------------------------------

    def _lunge_onto_general_result(self, branchCoords: typing.List[typing.Tuple[int, int]]):
        """Run the collision sim with a parked friendly stack adjacent to our
        general while the enemy branch ends on that general."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        s = self._set
        for x in range(4):
            for y in range(4):
                if (x, y) not in [(0, 0), (3, 3)]:
                    s(map, x, y, -1, 0)
        parked = s(map, 1, 0, 0, 12)
        ex, ey = branchCoords[0]
        s(map, ex, ey, 1, 10)
        tiles = [map.At(x, y) for x, y in branchCoords]
        branch = self._branch(
            map, tiles, [10] + [0] * (len(tiles) - 1), is_kill_general=True)
        interceptor = self._interceptor(map, general, enemyGeneral)
        return self._collision(interceptor, [parked], branch, turns_left=10)

    def test_no_auto_lunge_onto_own_general_for_multi_step_threats(self) -> None:
        """_simulate_collision_on_branch must not auto-lunge a parked friendly
        stack onto our own general when len(branch.tiles) >= 3 — that
        fabricated a fake intercept on t194 (16,18 -> 16,17 gave ear=-3,
        blk=10.1 overriding the real 16,17 -> 16,16 intercept). An
        already-adjacent len == 2 kill-general threat may still reinforce."""
        longResult = self._lunge_onto_general_result([(0, 2), (0, 1), (0, 0)])
        self.assertFalse(longResult.collided)
        self.assertGreater(
            longResult.enemy_remaining, 0,
            'len>=3 branch must not be "intercepted" by reinforcing our own '
            'general — the enemy reaches it and survives',
        )

        adjacentResult = self._lunge_onto_general_result([(0, 1), (0, 0)])
        self.assertTrue(adjacentResult.collided)
        self.assertLessEqual(adjacentResult.enemy_remaining, 0)

    def test_hold_lethal_certified_depth_gate(self) -> None:
        """_hold_lethal_certified keeps the tolerant no-worse-than check only
        for depth <= 1 commits with a reference immediate (t885); deeper
        commits and missing references require the strict kill-all check —
        a 10-step del1 leaving ear=37 alive vetoed real defenses (t370)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        lethal = self._branch(
            map, [map.At(1, 1), map.At(0, 0)], [40, 0], is_kill_general=True)
        econ = self._branch(map, [map.At(2, 1), map.At(2, 2)], [8, 0])
        branches = [lethal, econ]

        # HOLD and reference immediate are equally bad on the lethal branch:
        # 5 enemy survive either way — no_worse_than would pass.
        holdEvals = {
            0: self._eval(tile, enemy_remaining=5, total_enemy_damage=10.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        refEvals = {
            0: self._eval(tile, enemy_remaining=5, total_enemy_damage=10.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        holdDefenseEvals = [holdEvals[0]]

        # depth == 1 with a reference -> tolerant check allows the equal trade.
        self.assertTrue(interceptor._hold_lethal_certified(
            holdEvals, branches, holdDefenseEvals, refEvals, depth=1))
        # depth >= 2 -> strict kill-all rejects the surviving enemy.
        self.assertFalse(interceptor._hold_lethal_certified(
            holdEvals, branches, holdDefenseEvals, refEvals, depth=2))
        # depth >= 2 with no reference immediate -> also strict.
        self.assertFalse(interceptor._hold_lethal_certified(
            holdEvals, branches, holdDefenseEvals, None, depth=1))
        # depth >= 2 that actually kills every lethal branch -> allowed.
        killHoldEvals = {
            0: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
            1: self._eval(tile, enemy_remaining=0, total_enemy_damage=0.0),
        }
        self.assertTrue(interceptor._hold_lethal_certified(
            killHoldEvals, branches, [killHoldEvals[0]], refEvals, depth=10))
        # No lethal branches at all -> gate does not apply.
        self.assertTrue(interceptor._hold_lethal_certified(
            holdEvals, [econ], [holdEvals[0]], refEvals, depth=10))


if __name__ == '__main__':
    unittest.main()
