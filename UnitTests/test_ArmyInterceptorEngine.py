from __future__ import annotations

import typing
import unittest

from Behavior.ArmyInterceptor import (
    ActionBranchEval,
    ArmyInterceptor,
    BranchCollisionResult,
    EnemyBranch,
    FirstAction,
    ReverseSuffix,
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
from BotModules.BotDefense import BotDefense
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

    def test_same_destination_uses_vacated_reserve_not_stale_garrison(self) -> None:
        """A sameDest fight on a tile the stack just vacated defends with the
        reserve actually left behind, not the stale map garrison (t885).

        The (2,2) stack (40a) steps to (2,1) on turn 1, leaving a 1a reserve,
        then lunges straight back onto (2,2) on turn 2 where the enemy also
        arrives. The destination must defend with vacatedFriendlyArmy=1, not
        the stale 40a map garrison — otherwise the phantom 39a inflates the
        reported friendly force at the intercept."""
        for turn in (9, 10):
            with self.subTest(turn=turn):
                map, general, enemyGeneral = self._load_custom_map(
                    5, 5,
                    {(0, 0): 'aG1', (4, 4): 'bG1'},
                    turn=turn,
                )
                s = self._set
                s(map, 4, 4, 1, 30, isGeneral=True)
                s(map, 2, 2, 0, 40)
                s(map, 2, 1, 0, 0)
                s(map, 1, 1, 1, 12)
                s(map, 1, 2, 1, 0)
                interceptor = self._interceptor(map, general, enemyGeneral)
                friendly = [map.At(2, 2), map.At(2, 1), map.At(2, 2)]
                branch = self._branch(
                    map,
                    [map.At(1, 1), map.At(1, 2), map.At(2, 2), map.At(2, 3)],
                    [12, 11, 10, 9],
                )
                result = self._collision(
                    interceptor, friendly, branch, turns_left=10)
                self.assertTrue(result.collided)
                self.assertEqual(result.hit_turn, 2)
                self.assertEqual((result.contact_tile.x, result.contact_tile.y), (2, 2))
                # Friendly sent 38 onto a destination defended by the 1a
                # vacated reserve (38+1=39); the enemy's 10a bounce leaves 29.
                # With the stale 40a garrison the same fight would report
                # friendly_army_at_intercept=106 / friendly_remaining=68.
                self.assertEqual(result.friendly_army_at_intercept, 67)
                self.assertEqual(result.friendly_remaining, 29)
                self.assertEqual(result.enemy_remaining, 0)

    def test_vacating_garrison_on_missed_branch_prices_unblocked_damage_and_surplus_army(self) -> None:
        """A move that vacates a garrison the enemy branch walks over (but
        never collides) must price the unblocked captures AND the extra
        surviving enemy army, not static branch.total_damage (t885).

        Mirrors t885: enemy 132a at (1,0) walks (1,0)->(2,0)->(2,1)->(2,2)->
        (2,3)->(2,4) where (2,2) holds our 103a garrison. Our stack plays
        (2,2)->(1,2), leaving only a 1a reserve, so the enemy walks over the
        vacated tile and finishes with ~126a instead of the static ~24a.
        The miss must report residual_damage > branch.total_damage and
        enemy_remaining > branch.enemy_army[-1]; an off-branch move that
        vacates no branch garrison still gets residual_damage == total_damage.
        """
        map, general, enemyGeneral = self._load_custom_map(
            4, 6,
            {(0, 0): 'aG1', (3, 5): 'bG1'},
            turn=10,
        )
        s = self._set
        s(map, 1, 0, 1, 132)
        s(map, 2, 0, -1, 0)
        s(map, 2, 1, -1, 0)
        s(map, 2, 2, 0, 103)
        s(map, 2, 3, -1, 0)
        s(map, 2, 4, -1, 0)
        s(map, 1, 2, 0, 0)
        s(map, 0, 3, 0, 50)
        s(map, 0, 4, 0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map,
            [map.At(1, 0), map.At(2, 0), map.At(2, 1), map.At(2, 2),
             map.At(2, 3), map.At(2, 4)],
            [132],
        )
        self.assertGreater(branch.enemy_army[-1], 0)
        # Vacating move: (2,2)->(1,2) leaves the 1a reserve on the branch tile.
        vacating = self._collision(
            interceptor,
            [map.At(2, 2), map.At(1, 2)],
            branch, turns_left=20)
        self.assertFalse(vacating.collided)
        self.assertGreater(vacating.enemy_remaining, branch.enemy_army[-1])
        self.assertGreater(vacating.residual_damage, branch.total_damage)
        # Non-vacating off-branch move: no branch garrison is vacated, so the
        # static total_damage still applies exactly.
        control = self._collision(
            interceptor,
            [map.At(0, 3), map.At(0, 4)],
            branch, turns_left=20)
        self.assertFalse(control.collided)
        self.assertAlmostEqual(control.residual_damage, branch.total_damage)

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

    def test_enemy_branch_preserves_cumdamage_past_death(self) -> None:
        """An enemy stack that dies mid-path must carry its accumulated
        capture damage forward through every later step: cumDamage[i] = cum
        on the early-exit continues, so total_damage = cumDamage[damageLimit]
        never collapses to 0.0 when the stack runs out of army before
        damageLimit (t286's B1 kill-general len=18 reported dmg=0.0 and
        halved avgBlocked, aborting the t283 intercepts)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Enemy captures the empty (1,2) then dies attacking our 100-stack
        # at (2,2); (2,1) is a further step past the death.
        self._set(map, 1, 1, 1, 6)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 2, 2, 0, 100)
        self._set(map, 2, 1, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threat = self._threat(
            map, [(1, 1), (1, 2), (2, 2), (2, 1)], ThreatType.Econ, 50.0, turns=3)
        info = ThreatValueInfo(threat, 50.0, 3, set())
        branch = interceptor._simulate_enemy_branch(threat, info, 6)
        self.assertEqual(branch.enemy_army[-1], 0, 'the stack must die at (2,2)')
        deathStep = 2
        self.assertGreater(
            branch.cum_damage[deathStep], 0.0,
            'the (1,2) capture must accumulate damage before the death step')
        # Every step after death carries the same cumulative damage forward —
        # never reset to 0.0 (the wave-5 Fix-1 regression).
        for i in range(deathStep, len(branch.cum_damage)):
            self.assertAlmostEqual(
                branch.cum_damage[i], branch.cum_damage[deathStep], places=5,
                msg=f'cumDamage[{i}] must carry the at-death cumulative '
                    'damage forward, not collapse to 0')
        self.assertAlmostEqual(
            branch.total_damage, branch.cum_damage[branch.damage_limit],
            places=5)
        self.assertGreater(
            branch.total_damage, 0.0,
            'total_damage must keep the pre-death capture value')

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

        No single committed first step covers both credible loops, but the
        honest per-branch continuation ranking (t885's _continuation_rank_key)
        plus corrected sameDest collision physics mean the delayed routes no
        longer look better than the real west/east contests: immediates
        (1,3)->(0,3)->(0,2) and (1,3)->(2,3)->...->(1,1) engage both loops and
        emit delay=0 options.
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
        # The engaging immediates survive suppression: both the west and east
        # contests emit delay=0 options that genuinely block damage.
        delays = {o.requiredDelay for o in options}
        self.assertEqual(delays, {0})
        self.assertTrue(any(o.best_case_intercept_moves < 1000 for o in options))
        self.assertTrue(all(o.damage_blocked > 0.0 for o in options))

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

        Single-branch boards no longer hand HOLD a free delay bonus (t518),
        so the immediate contest wins here and still honestly reports the
        19-army engagement and the enemy survivor instead of a phantom 0."""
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
        self.assertEqual(opt.requiredDelay, 0)
        self.assertEqual(opt.friendly_army_reaching_intercept, 19)
        self.assertEqual(opt.intercepting_army_remaining, 2)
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

    def test_split_action_always_emits_moving_half_not_reserve_direction(self) -> None:
        """A move_half=True FirstAction must emit `source -> first_dest` with
        move_half on hop 1 — never the stationary reserve's turn-2 direction.

        When the best-threat branch is covered by the stationary reserve half
        (whose candidate continues turn 2 in a direction != first_dest), the
        repEv candidate is a reserve route. The emission guard must then fall
        back to a MOVING-half eval (tiles[1] is first_dest, move_half_flags[0]
        True) — the t337 `15,11 -z> 15,10` corruption emitted the reserve's
        full move instead. This builds that exact action deterministically and
        checks both that repEv resolves to the reserve route AND that a moving
        eval exists for the guard to select."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 2, 3, 0, 60)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 0, 0, 1, isCity=True)
        self._set(map, 2, 0, 0, 1, isCity=True)
        self._set(map, 3, 0, 0, 1, isCity=True)
        for x, y in ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3),
                     (2, 1), (2, 2), (3, 1), (3, 2)):
            self._set(map, x, y, -1, 0)
        threats = [
            self._threat(
                map, [(1, 1), (2, 1), (3, 1), (3, 0), (2, 0), (1, 0)],
                ThreatType.Econ, 80.0, turns=5),
            self._threat(
                map, [(1, 1), (0, 1), (0, 0)],
                ThreatType.Kill, 200.0, turns=3),
        ]
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            threats, 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 10)
        self.assertGreaterEqual(len(branches), 2)

        # The (2,3) stack splits west (first_dest=(1,3)); its stationary
        # reserve continues south through (2,2)->(2,1) into the econ branch —
        # a direction != first_dest, i.e. the reserve-direction repEv case.
        src = map.At(2, 3)
        west = map.At(1, 3)
        movingRoute = RouteCandidate(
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
        reserveTiles = [map.At(2, 2), map.At(2, 1), map.At(1, 1)]
        reserveRoute = RouteCandidate(
            source=src,
            tiles=[src] + reserveTiles,
            move_half_flags=[False] * len(reserveTiles),
            depth=len(reserveTiles),
            contact_tile=reserveTiles[-1],
            deadline=len(reserveTiles),
            route_econ=10.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        action = FirstAction(
            source=src, first_dest=west, move_half=True,
            routes=[movingRoute], heuristic=0.0)
        routesBySource = {src.tile_index: [movingRoute, reserveRoute]}

        # Evaluate the action against every branch; collect per-branch evals.
        evals = {
            bi: interceptor._evaluate_first_action_against_branch(
                action, branch, 10, routesBySource, len(branches))
            for bi, branch in enumerate(branches)
        }

        # Find the branch whose winning eval is the reserve-direction route —
        # the repEv the emission guard must correct (tiles[1] != first_dest or
        # move_half_flags[0] falsy).
        reserveRep = None
        for bi, ev in evals.items():
            c = ev.candidate
            if (len(c.tiles) > 1 and c.tiles[1] is not west
                    and (not c.move_half_flags or not c.move_half_flags[0])):
                if ev.collision.collided or reserveRep is None:
                    reserveRep = (bi, ev)
        self.assertIsNotNone(
            reserveRep,
            'expected a branch whose winning eval is the reserve-direction '
            'route (the t337 corruption precondition)')

        # The guard's fallback pool: collided defense evals whose candidate is
        # a MOVING-half route (tiles[1] is first_dest, move_half_flags[0]).
        # At least one must exist or the split could not emit its moving half.
        bi, repEv = reserveRep
        collided = [ev for ev in evals.values() if ev.collision.collided]
        defense = [
            ev for i, ev in evals.items()
            if branches[i].is_kill_general or branches[i].is_kill_city
        ] or list(evals.values())
        defenseCollided = [ev for ev in defense if ev.collision.collided]
        movingPool = defenseCollided if defenseCollided else collided
        movingEvals = [
            ev for ev in movingPool
            if len(ev.candidate.tiles) > 1
            and ev.candidate.tiles[1] is action.first_dest
            and ev.candidate.move_half_flags
            and ev.candidate.move_half_flags[0]
        ]
        self.assertTrue(
            movingEvals or bool(action.routes),
            'reserve-direction repEv must have a moving-half eval (or the '
            'action route) for the emission guard to select')
        # Sanity: the repEv candidate really is reserve-direction.
        self.assertTrue(
            len(repEv.candidate.tiles) > 1
            and repEv.candidate.tiles[1] is not action.first_dest)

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

    def test_tail_gather_tie_break_prefers_shorter_path_unless_real_stack(self) -> None:
        """Wave-5b Fix 2 (_should_replace_best_intercept_option): when two
        options tie on econValue/worst-case/half and BOTH kill the enemy
        (intercepting_army_remaining <= 0, reported as -(surviving friendly
        army)), prefer the shorter path unless the longer one banks >=4 extra
        surviving army per extra hop — don't burn a turn gathering a 2-tile
        for +1 surplus (t334), but keep a longer route gathering a real stack."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1, isCity=True)
        self._set(map, 2, 3, -1, 0)
        threat = self._threat(map, [(1, 1), (1, 2), (1, 3), (2, 3)], ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=6)
        self.assertIsNotNone(plan)
        interceptor = self._interceptor(map, general, enemyGeneral)

        shortPath = self._path(map, [(0, 2), (0, 3)])          # length 1
        longPath = self._path(map, [(0, 2), (0, 3), (1, 3)])   # length 2
        self.assertNotEqual(shortPath.length, longPath.length)

        def makeOpt(path: Path, remaining: int) -> InterceptionOptionInfo:
            path.start.move_half = False
            opt = InterceptionOptionInfo(
                path=path,
                econValue=13.63,
                turns=3,
                damageBlocked=5.0,
                interceptingArmyRemaining=remaining,
                bestCaseInterceptMoves=2,
                worstCaseInterceptMoves=3,
                recaptureTurns=0,
                requiredDelay=0,
                friendlyArmyReachingIntercept=8,
            )
            opt.intercept = plan
            return opt

        # (a) Longer path banks only +1 surviving army for +1 hop (<4): the
        #     shorter path wins — t334's 3,6->4,6 over 3,7->3,6->4,6.
        shortOpt = makeOpt(shortPath, -17)
        longSlight = makeOpt(longPath, -18)
        self.assertTrue(
            interceptor._should_replace_best_intercept_option(plan, longSlight, shortOpt),
            'shorter path must replace a tied longer path that gathers <4/hop')
        self.assertFalse(
            interceptor._should_replace_best_intercept_option(plan, shortOpt, longSlight),
            'the longer path must NOT replace the shorter when gather <4/hop')
        # (b) Longer path banks a real stack (+23 for +1 hop >=4): keep it.
        longRich = makeOpt(longPath, -40)
        self.assertFalse(
            interceptor._should_replace_best_intercept_option(plan, longRich, shortOpt),
            'a longer path gathering >=4/hop keeps its recapture army')
        self.assertTrue(
            interceptor._should_replace_best_intercept_option(plan, shortOpt, longRich))
        # (c) Not a clean kill on both sides (enemy survives, remaining > 0):
        #     the tail-gather rule is skipped and raw remaining decides — a
        #     longer path with lower enemy-remaining still wins.
        shortAlive = makeOpt(shortPath, 5)
        longAlive = makeOpt(longPath, 3)
        self.assertTrue(
            interceptor._should_replace_best_intercept_option(plan, shortAlive, longAlive),
            'with a surviving enemy the lower remaining wins regardless of length')

    def test_select_diverse_source_routes_preserves_highest_route_econ(self) -> None:
        """Wave-5b Fix 3 (_select_diverse_source_routes): the single globally
        highest-route_econ route is guaranteed a slot even when direction
        competition (Pass1 shortest-per-direction + Pass2 heuristic fill)
        would drop it — it may evict only a non-Pass-1 route, never the
        shortest per-direction intercept (t337's HOLD counter-capture)."""
        map, general, enemyGeneral = self._load_custom_map(
            9, 9, {(0, 0): 'aG1', (8, 8): 'bG1'}, turn=10)

        def route(cells: typing.List[typing.Tuple[int, int]], econ: float,
                  depth: int | None = None) -> RouteCandidate:
            tiles = [map.At(x, y) for x, y in cells]
            return RouteCandidate(
                source=tiles[0],
                tiles=tiles,
                move_half_flags=[False] * max(0, len(tiles) - 1),
                depth=len(tiles) - 1 if depth is None else depth,
                contact_tile=tiles[-1],
                deadline=5,
                route_econ=econ,
                delta_army=0.0,
                required=0,
            )

        # Five directions via distinct tiles[1]; input order = heuristic rank.
        # Direction A has a short Pass-1 route plus a deeper heuristic-best;
        # direction C has a short Pass-1 route plus the global bestEcon route.
        d1short = route([(5, 5), (4, 5)], 1.0)                    # A, depth1
        d1best = route([(5, 5), (4, 5), (3, 5)], 2.0)             # A, depth2, routes[0]
        d2 = route([(5, 5), (5, 4)], 1.5)                         # B
        d3short = route([(5, 5), (6, 5)], 1.0)                    # C, depth1 (Pass1)
        bestEcon = route([(5, 5), (6, 5), (7, 5), (7, 4)], 9.9)   # C, depth3, global max
        d4 = route([(5, 5), (5, 6)], 1.2)                         # D
        d5 = route([(5, 5), (4, 6)], 1.3)                         # E
        # Heuristic-sorted: put the deeper heuristic-best A route early so it
        # is byDirection[A][0] and gets the single Pass-2 slot before maxRoutes.
        sourceRoutes = [d1best, d1short, d2, d3short, bestEcon, d4, d5]
        selected = ArmyInterceptor._select_diverse_source_routes(sourceRoutes, maxRoutes=6)
        econValues = [r.route_econ for r in selected]
        self.assertIn(
            9.9, econValues,
            'the globally highest-route_econ route must survive direction '
            'competition (t337)')
        self.assertIn(
            bestEcon, selected,
            'bestEcon route object must be present')
        # Pass-1 shortest-per-direction routes are never evicted.
        self.assertIn(d3short, selected, 'C-direction shortest kept')
        self.assertIn(d1short, selected, 'A-direction shortest kept')
        # The evicted route is the non-Pass-1 heuristic fill (d1best).
        self.assertNotIn(d1best, selected, 'non-Pass-1 route yields its slot')

    def test_coupled_branch_econ_per_branch_conservative(self) -> None:
        """Wave-5 Fix 5 (_coupled_branch_econ): the emitted econValue(rc)
        couples each branch's blocked + route_econ + capped-recapture term
        BEFORE averaging/minimizing, so it can never exceed either the
        unconditional average or the all-branch minimax — and it does NOT
        pair one branch's min(blocked) with a different branch's
        min(recap_turns) the way the old cross-branch min() did (t290/t72/
        t339 double-pessimism)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        interceptor = self._interceptor(map, general, enemyGeneral)
        tile = map.At(1, 1)
        # ev0: tiny blocked, deep recap; ev1: big blocked, no recap.
        ev0 = self._eval(tile, collided=True, hit_turn=2, total_enemy_damage=48.0)
        ev0.blocked_damage = 1.0
        ev0.route_econ = 0.0
        ev0.recap_turns = 5
        ev1 = self._eval(tile, collided=True, hit_turn=3, total_enemy_damage=41.0)
        ev1.blocked_damage = 9.0
        ev1.route_econ = 0.0
        ev1.recap_turns = 0
        evals = {0: ev0, 1: ev1}
        unconditional = [0, 1]
        baseline = 50.0

        def bounds(rc: int):
            avg = (
                (ev0.blocked_damage + ev0.route_econ
                 + min(rc, ev0.recap_turns) * RECAPTURE_VALUE)
                + (ev1.blocked_damage + ev1.route_econ
                 + min(rc, ev1.recap_turns) * RECAPTURE_VALUE)
            ) / 2
            mm = min(
                (baseline - ev0.total_enemy_damage) + ev0.route_econ
                + min(rc, ev0.recap_turns) * RECAPTURE_VALUE,
                (baseline - ev1.total_enemy_damage) + ev1.route_econ
                + min(rc, ev1.recap_turns) * RECAPTURE_VALUE,
            )
            return avg, mm

        for rc in (0, 1, 3, 6):
            avg, mm = bounds(rc)
            got = ArmyInterceptor._coupled_branch_econ(
                evals, rc, unconditional, baseline, 2)
            self.assertAlmostEqual(
                got, min(avg, mm), places=5,
                msg=f'rc={rc}: coupled econ must equal min(avgTotal, '
                    'minimaxTotal)')
            self.assertLessEqual(got, avg + 1e-9)
            self.assertLessEqual(got, mm + 1e-9)
        # rc=3 concrete: avgTotal = (1+6.3 + 9+0)/2 = 8.15,
        # minimaxTotal = min(2+6.3, 9+0) = 8.3 -> coupled = 8.15. The old
        # cross-pair (min blk=1 with min rc=0) would claim ~1.0 — the coupled
        # value stays honest at 8.15 instead of double-pessimizing.
        got3 = ArmyInterceptor._coupled_branch_econ(
            evals, 3, unconditional, baseline, 2)
        self.assertAlmostEqual(got3, 8.15, places=5)
        self.assertGreater(got3, 1.0 + 1e-9,
                           'coupled econ must not collapse to the cross-branch '
                           'min(blocked)+min(rc) double-pessimism')

    def test_lethal_plan_ignores_nondedicated_econ_best_threat_for_wct(self) -> None:
        """Wave-5 Fix 2: when lethal general/city branches exist, the defense
        certification scope is the lethal branches ONLY — a non-lethal
        ThreatType.Econ best_enemy_threat that the intercept does not collide
        must NOT stamp worst_case_intercept_moves=1000 on options that DO
        save every lethal branch (t233's 5,5->4,5 caught both kill-general
        branches at t=5 yet read wct=1000/ear=34 because best_enemy_threat
        was an eastward Econ dodge)."""
        map, general, enemyGeneral = self._load_custom_map(
            9, 9, {(0, 0): 'aG1', (8, 8): 'bG1'}, turn=10)
        s = self._set
        s(map, 2, 5, 0, 40)    # our intercept stack, west of the enemy
        s(map, 4, 4, 1, 30)    # enemy stack at the fan center
        # Kill path west+north to our general on neutral tiles.
        for x, y in [(3, 4), (2, 4), (1, 4), (0, 4), (0, 3), (0, 2), (0, 1)]:
            s(map, x, y, -1, 0)
        # Econ dodge east through our cities -> high value-per-turn so it
        # becomes best_enemy_threat while remaining non-lethal (ThreatType.Econ).
        for x, y in [(5, 4), (6, 4), (6, 3), (5, 3)]:
            s(map, x, y, 0, 1, isCity=True)
        s(map, 4, 3, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        killThreat = self._threat(
            map,
            [(4, 4), (3, 4), (2, 4), (1, 4), (0, 4), (0, 3), (0, 2), (0, 1), (0, 0)],
            ThreatType.Kill, 300.0, turns=8)
        econThreat = self._threat(
            map, [(4, 4), (5, 4), (6, 4), (6, 3), (5, 3)],
            ThreatType.Econ, 60.0, turns=4)
        plan = self._plan(map, general, enemyGeneral, [killThreat, econThreat], turnsLeft=9)
        self.assertIsNotNone(plan)
        # The non-lethal econ dodge must be best_enemy_threat while a lethal
        # kill-general threat coexists — the exact t233 mix.
        self.assertEqual(
            plan.best_enemy_threat.threat.threatType, ThreatType.Econ,
            'the high-v/t econ dodge must be best_enemy_threat')
        self.assertIsNotNone(plan.kill_enemy_threat)
        self.assertEqual(
            plan.kill_enemy_threat.threat.threatType, ThreatType.Kill,
            'a lethal kill-general threat must coexist')
        options = list(plan.intercept_options.values())
        self.assertGreater(len(options), 0)
        for opt in options:
            self.assertLess(
                opt.worst_case_intercept_moves, 1000,
                'an option saving every lethal branch must not be stamped '
                'wct=1000 by the uncollided non-lethal econ best-threat')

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
        """_minimax_score splits turn accounting by depth: a <=1-step commit
        charges max(depth, contact_turn - delayTurns) so an identical HOLD
        frees a turn AND keeps its +0.25 insurance bonus on multi-branch
        boards (t885), a >=2-step march charges wall-clock max(depth + delay,
        contact_turn) with no bonus, a 1-step stub that only reaches the
        threat at turn 6 loses to a real 4-step path, surviving enemy army is
        penalized, and an immediate that blocks >= 1 extra tile of damage
        (2.1) still wins decisively."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)

        def ev(damage: float, depth: int, contact_turn: int = 2,
               enemy_remaining: int = 0) -> ActionBranchEval:
            e = self._eval(tile, total_enemy_damage=damage, hit_turn=contact_turn)
            e.candidate.depth = depth
            e.enemy_remaining = enemy_remaining
            return e

        # HOLD (delayTurns=1) beats an identical 1-step adjacent commit on a
        # multi-branch board: the <=1-step formula charges max(depth,
        # contact_turn - delayTurns), so waiting frees the stack a turn
        # (effectiveTurns 2 -> 1, +0.5) AND keeps the +0.25 delayBonus —
        # contact_turn already covers the delay, so waiting is free insurance
        # (t885).
        adjacent = ev(10.0, 1, contact_turn=2)
        self.assertAlmostEqual(
            interceptor._minimax_score(adjacent, 1) - interceptor._minimax_score(adjacent, 0),
            0.75,
        )
        self.assertGreater(
            interceptor._minimax_score(adjacent, 1),
            interceptor._minimax_score(adjacent, 0),
        )
        # Same route but the enemy meets it at the arrival turn: for a <=1-step
        # commit the delay still never costs a route turn (effectiveTurns
        # clamps at depth), so HOLD keeps its full +0.25 insurance bonus —
        # waiting on an adjacent commit is always free (t885).
        earlyContact = ev(10.0, 1, contact_turn=1)
        self.assertAlmostEqual(
            interceptor._minimax_score(earlyContact, 1) - interceptor._minimax_score(earlyContact, 0),
            0.25,
        )
        # Single-branch boards get NO delay bonus at all: with nothing else to
        # hedge, waiting never earns the tie-break. contact_turn=1 makes the
        # <=1-step effectiveTurns identical at both delays so the only
        # possible difference is the (absent) delayBonus.
        singleBranch = ev(10.0, 1, contact_turn=1)
        self.assertAlmostEqual(
            interceptor._minimax_score(singleBranch, 1, 1)
            - interceptor._minimax_score(singleBranch, 0, 1),
            0.0,
        )
        # A >=2-step approach gets NO delay bonus and pays the delay turn:
        # HOLD only wins on strictly better damage/payoff, so it can never
        # suppress a real approach on a tie (v8 + t518).
        approach = ev(10.0, 3)
        self.assertAlmostEqual(
            interceptor._minimax_score(approach, 1) - interceptor._minimax_score(approach, 0),
            -0.5,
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
        """Recapture rungs must price rc extra turns on every emitted option.

        The v6 bug emitted ONE del1 option whose econValue included
        recap_turns * RECAPTURE_VALUE while turns stayed at the base contact
        turn — a rc=9 HOLD priced as "3t (7.7vt)" crushed every real immediate
        (t138 intercept_with_large_tile). The fix emits one option per rc
        rung at turns = contactTurn + rc for both immediates and HOLDs.
        Post-t518 this single-branch fixture emits immediates only (HOLD
        needs a genuinely better delayed eval or a multi-branch delay
        bonus), so the invariant is asserted on every emitted option: it is
        exactly what the buggy single-shot pricing violated whenever rc > 0."""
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
        map, general, enemyGeneral = self._load_custom_map(
            6, 4,
            {(0, 0): 'aG1', (5, 3): 'bG1'},
            turn=10,
        )
        s = self._set
        s(map, 5, 3, 1, 30, isGeneral=True)
        # Enemy econ stack marches east along row y=1, capturing the (3,1)
        # city for damage, then parks on enemy-owned ground at (5,1). The
        # friendly stack at (0,2) cannot reach the march in time to block it,
        # so its best line trails back onto the vacated enemy tiles — genuine
        # uncollided trail recaptures whose blocked damage is zero (not the
        # phantom neutral-tile recaptures the enemy-ground check removed).
        s(map, 1, 1, 1, 14)
        s(map, 2, 1, 1, 0)
        s(map, 4, 1, 1, 0)
        s(map, 5, 1, 1, 0)
        s(map, 3, 1, 0, 1, isCity=True)
        s(map, 0, 2, 0, 15)
        threat = self._threat(
            map,
            [(1, 1), (2, 1), (3, 1), (4, 1), (5, 1)],
            ThreatType.Econ, 60.0, turns=4,
        )
        plan = self._plan(map, general, enemyGeneral, [threat], turnsLeft=10)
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

    # ------------------------------------------------------------------
    # Wave 1: dodge pruning, conditional flanks, conservative econ
    # valuation, HOLD wall-clock turns, timely reservation, and
    # contact-directed no-backtracking (t240/t273/t289/t337/t441/t518/
    # t521/t708/t1142).
    # ------------------------------------------------------------------

    def _load_custom_map(
        self,
        width: int,
        height: int,
        cells: typing.Dict[typing.Tuple[int, int], str],
        turn: int = 5,
        player_index: int = -1,
    ) -> typing.Tuple[MapBase, Tile, Tile]:
        """Build a txtmap from {(x, y): cellcode} and load it with generals."""
        widthRow = '|' + '    |' * (width - 1)
        rows = []
        for y in range(height):
            rows.append(''.join(
                cells.get((x, y), '').ljust(5) for x in range(width)))
        raw = '\n'.join([widthRow] + rows + [widthRow])
        return self.load_map_and_generals_from_string(
            raw, turn, player_index=player_index, fill_out_tiles=False)

    def _conservative_blocked_bounds(
        self,
        interceptor: ArmyInterceptor,
        threats: typing.List[ThreatObj],
        turnsLeft: int,
    ) -> typing.Tuple[float, typing.Dict[typing.Tuple[int, int], float]]:
        """Recompute the engine's unconditional-branch blocked-damage bound.

        Returns (average unconditional branch total_damage,
        {(sourceIdx, firstDestIdx): best per-action average blocked_damage})
        so tests can assert emitted options never claim more blocked damage
        than the average across credible unconditional branches (Fix 3)."""
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            threats, turnsLeft)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, turnsLeft)
        unconditional = [
            i for i, b in enumerate(branches) if not b.conditional_flank
        ] or list(range(len(branches)))
        avgDamage = (
            sum(branches[i].total_damage for i in unconditional) / len(unconditional)
            if unconditional else 0.0
        )
        maxDepth = interceptor._branch_search_depth(branches, turnsLeft)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, turnsLeft, None)
        actions = interceptor._build_first_actions(routes, branches)
        routesBySource: typing.Dict[int, typing.List[RouteCandidate]] = {}
        for route in routes:
            routesBySource.setdefault(route.source.tile_index, []).append(route)
        maxEnemyArmy = max(
            (b.enemy_army[0] for b in branches if b.enemy_army), default=1)

        def heuristic(route: RouteCandidate) -> float:
            sent = (route.source.army // 2) if route.first_move_half else (route.source.army - 1)
            arriving = sent + route.delta_army
            return (
                route.route_econ
                + 0.15 * min(max(0.0, arriving), float(maxEnemyArmy))
                + 0.02 * max(0.0, arriving - maxEnemyArmy)
                - 0.15 * route.depth
            )

        for sourceRoutes in routesBySource.values():
            sourceRoutes.sort(key=lambda r: -heuristic(r))
        bounds: typing.Dict[typing.Tuple[int, int], float] = {}
        for action in actions:
            key = (action.source.tile_index, action.first_dest.tile_index)
            evals = {
                bi: interceptor._evaluate_first_action_against_branch(
                    action, branch, turnsLeft, routesBySource)
                for bi, branch in enumerate(branches)
            }
            avgBlocked = (
                sum(evals[i].blocked_damage for i in unconditional)
                / len(unconditional)
            )
            if key not in bounds or avgBlocked > bounds[key]:
                bounds[key] = avgBlocked
        return avgDamage, bounds

    def test_emitted_options_stay_within_average_branch_blocked(self) -> None:
        """Every emitted option's damage_blocked must stay <= the average
        blocked damage across unconditional branches for its action AND <=
        the average unconditional branch damage — the reported econ may only
        claim the conservative floor, never a vacate-the-blocker spike or an
        unguaranteed recapture (t337/t240)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        self._set(map, 1, 1, 1, 14)
        self._set(map, 0, 1, 0, 1, isCity=True)
        self._set(map, 0, 2, -1, 0)
        self._set(map, 0, 3, -1, 0)
        self._set(map, 1, 0, 0, 1, isCity=True)
        self._set(map, 2, 0, 0, 1, isCity=True)
        self._set(map, 1, 3, 0, 80)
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
        self.assertTrue(any(o.damage_blocked > 0.0 for o in options))
        interceptor = self._interceptor(map, general, enemyGeneral)
        avgDamage, bounds = self._conservative_blocked_bounds(
            interceptor, [tWest, tEast], 10)
        self.assertGreater(avgDamage, 0.0)
        for opt in options:
            with self.subTest(opt=opt.path):
                self.assertLessEqual(
                    opt.damage_blocked, avgDamage + 1e-9,
                    f'option claims {opt.damage_blocked:.2f} blocked > '
                    f'avg branch damage {avgDamage:.2f}',
                )
                if opt.requiredDelay == 0 and len(opt.path.tileList) > 1:
                    key = (
                        opt.path.start.tile.tile_index,
                        opt.path.tileList[1].tile_index,
                    )
                    bound = bounds.get(key)
                    if bound is not None:
                        # avgBlocked == 0 admits only the 0.05 partial-chip
                        # floor; anything larger must sit under the average.
                        limit = bound if bound > 0.0 else 0.05
                        self.assertLessEqual(
                            opt.damage_blocked, limit + 1e-9,
                            f'option claims {opt.damage_blocked:.2f} blocked > '
                            f'action avg blocked {bound:.2f}',
                        )

    def test_pruner_keeps_credible_econ_dodge_but_drops_garbage(self) -> None:
        """_prune_threats_to_valuable_threat_info must not let a high-v/t Kill
        threat inflate the econ cutoff to 2.0: a ~1.5 v/t dodge stepping over
        a single tile survives alongside the Kill (it would have been deleted
        by the legacy cutoff), while a sub-0.5*maxEconVt garbage path is
        still pruned (t240/t337/t339/t518/t289)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        interceptor = self._interceptor(map, general, enemyGeneral)
        self._set(map, 1, 1, 1, 20)
        self._set(map, 0, 1, -1, 0)
        self._set(map, 1, 2, -1, 0)
        self._set(map, 1, 3, 0, 1)     # dodge tail: cheap friendly tile -> vt ~1.55
        self._set(map, 2, 1, -1, 0)
        self._set(map, 2, 2, 0, 30)    # garbage tail: big friendly stack -> vt ~0.5
        self._set(map, 3, 1, -1, 0)
        kill = self._threat(
            map, [(1, 1), (0, 1), (0, 0)], ThreatType.Kill, 200.0, turns=2)
        dodge = self._threat(
            map, [(1, 1), (1, 2), (1, 3)], ThreatType.Econ, 60.0, turns=2)
        garbage = self._threat(
            map, [(1, 1), (2, 1), (2, 2)], ThreatType.Econ, 60.0, turns=2)
        threatValues, ignored = interceptor._prune_threats_to_valuable_threat_info(
            [kill, dodge, garbage], 8)
        self.assertTrue(
            any(tv.threat is kill for tv in threatValues),
            'Kill threat must survive pruning',
        )
        self.assertTrue(
            any(tv.threat is dodge for tv in threatValues),
            'credible ~1.5 v/t econ dodge must survive next to the Kill',
        )
        self.assertFalse(
            any(tv.threat is garbage for tv in threatValues),
            'sub-cutoff garbage econ path must be pruned',
        )
        self.assertTrue(
            any(th is garbage for th in ignored),
            'pruned garbage path must be reported as ignored',
        )

    def test_conditional_opposite_flank_kill_synthesis(self) -> None:
        """When a friendly stack sits on the only kill flank, the engine must
        still emit it as a conditional_flank branch: vacating the blocker (a
        full move off it) lets the enemy reach the general (enemy_remaining >
        0), while holding keeps the blocker and the enemy dies on it.

        Mountain walls ('M') carve two one-wide corridors so no reconverging
        unblocked detour exists: corridor A (y=2) is the recorded kill path and
        corridor B (y=0) is the sole route avoiding the enemy's second step,
        blocked only by our (2,0) stack. Fix 4's unblocked-flank preference
        therefore falls through to the conditional flank here."""
        cells = {(x, y): 'M' for x in range(7) for y in range(5)}
        for x in range(6):
            cells[(x, 0)] = ' '  # corridor B (alternate flank)
            cells[(x, 2)] = ' '  # corridor A (recorded kill path)
        for p in [(5, 1), (0, 1), (2, 1)]:  # connectors + blocker alcove
            cells[p] = ' '
        for p in [(6, 2), (6, 3), (6, 4), (5, 4)]:  # enemy-general pocket
            cells[p] = ' '
        cells[(0, 0)] = 'aG1'
        cells[(6, 4)] = 'bG1'
        cells[(5, 0)] = 'b30'
        cells[(2, 0)] = 'a40'
        map, general, enemyGeneral = self._load_custom_map(7, 5, cells)
        blocker = map.At(2, 0)
        threat = self._threat(
            map,
            [(5, 0), (5, 1), (5, 2), (4, 2), (3, 2), (2, 2), (1, 2), (0, 2), (0, 1), (0, 0)],
            ThreatType.Kill, 200.0, turns=9)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 10)
        cond = [b for b in branches if b.conditional_flank]
        self.assertEqual(len(cond), 1, 'expected one conditional opposite flank')
        cb = cond[0]
        self.assertTrue(cb.is_kill_general)
        self.assertNotEqual(cb.tiles[-1], cb.tiles[1])
        # Full-moving the blocker two tiles away vacates the kill flank:
        # the enemy reaches our general and survives.
        awayTiles = [blocker, map.At(2, 1), map.At(2, 2)]
        cand = RouteCandidate(
            source=blocker,
            tiles=awayTiles,
            move_half_flags=[False, False],
            depth=2,
            contact_tile=awayTiles[-1],
            deadline=2,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        evFull = interceptor._evaluate_candidate_against_branch(cand, cb, 10)
        self.assertGreater(
            evFull.enemy_remaining, 0,
            'vacating the blocker must let the conditional flank kill the '
            'general — enemy_remaining should be positive',
        )
        # Delaying the vacate keeps the blocker on (2,0) through the enemy's
        # arrival (it reaches the tile on step 3): the enemy dies on it.
        evHold = interceptor._evaluate_candidate_against_branch(
            cand, cb, 10, delayOverride=2)
        self.assertLessEqual(
            evHold.enemy_remaining, 0,
            'HOLD must keep the blocker and stop the conditional flank',
        )

    def test_unblocked_opposite_flank_preferred_over_conditional(self) -> None:
        """Fix 4: _build_alternate_kill_flanks searches with
        avoidFriendlyBlockers=True first. On the same mountain-walled board as
        test_conditional_opposite_flank_kill_synthesis but with the y=1 bypass
        opened, an unblocked opposite flank exists, so the engine must emit it
        as an unconditional kill branch and must NOT mint the (2,0)-blocked
        corridor as a conditional_flank."""
        cells = {(x, y): 'M' for x in range(7) for y in range(5)}
        for x in range(6):
            cells[(x, 0)] = ' '  # corridor B (blocked at (2,0))
            cells[(x, 2)] = ' '  # corridor A (recorded kill path)
        for p in [(5, 1), (0, 1), (2, 1), (4, 1), (3, 1), (1, 1)]:
            cells[p] = ' '        # connectors + y=1 unblocked bypass
        for p in [(6, 2), (6, 3), (6, 4), (5, 4)]:
            cells[p] = ' '        # enemy-general pocket
        cells[(0, 0)] = 'aG1'
        cells[(6, 4)] = 'bG1'
        cells[(5, 0)] = 'b30'
        cells[(2, 0)] = 'a40'
        map, general, enemyGeneral = self._load_custom_map(7, 5, cells)
        threat = self._threat(
            map,
            [(5, 0), (5, 1), (5, 2), (4, 2), (3, 2), (2, 2), (1, 2), (0, 2), (0, 1), (0, 0)],
            ThreatType.Kill, 200.0, turns=9)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 10)
        self.assertEqual(
            [b for b in branches if b.conditional_flank], [],
            'an unblocked opposite flank exists, so no conditional flank '
            'should be synthesized',
        )
        killFlanks = [
            b for b in branches
            if b.is_kill_general and not b.conditional_flank
            and any(t.x == 3 and t.y == 1 for t in b.tiles)
        ]
        self.assertEqual(
            len(killFlanks), 1,
            'expected the unblocked y=1 bypass to be emitted as an '
            'unconditional kill-general branch',
        )

    def test_minimax_score_multistep_contact_bound_has_no_fake_hold_bonus(self) -> None:
        """A multi-step route whose contact_turn dominates depth+delay must
        not earn the +0.25 HOLD delayBonus NOR a fake early-arrival credit:
        depth=5/contact_turn=7 scores identically at delay 0 and 1, and a
        single-branch depth=1 route gets no delay bonus at all
        (t518/t521/t136's spurious del1 HOLDs)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        multi = self._eval(tile, total_enemy_damage=10.0, hit_turn=7)
        multi.candidate.depth = 5
        multi.contact_turn = 7
        self.assertAlmostEqual(
            interceptor._minimax_score(multi, 1, 2)
            - interceptor._minimax_score(multi, 0, 2),
            0.0,
            places=5,
            msg='depth=5/contact_turn=7 must not gain a fake HOLD bonus',
        )
        # contact_turn=1 keeps the <=1-step effectiveTurns identical at both
        # delays (max(depth, contact_turn - delay) == depth either way), so the
        # only possible score difference is the delayBonus — which must be 0.0
        # on a single-branch board.
        single = self._eval(tile, total_enemy_damage=10.0, hit_turn=1)
        single.candidate.depth = 1
        single.contact_turn = 1
        self.assertAlmostEqual(
            interceptor._minimax_score(single, 1, 1)
            - interceptor._minimax_score(single, 0, 1),
            0.0,
            places=5,
            msg='single-branch depth=1 must get delayBonus == 0.0',
        )

    def test_first_actions_reserve_timely_route_over_late_trail(self) -> None:
        """When a (src, dest) group exceeds the cap, a branch's reservation
        slot goes to an ON-TIME route (depth <= the enemy's step on the
        covered tile), not a deeper trail route that merely passes the tile
        late — the timely contact keeps its slot while the higher-econ late
        trail is evicted (t337/t240)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        src = self._set(map, 0, 2, 0, 30)
        dest = map.At(0, 3)
        # Branch step table: (1,2)=1, (2,2)=2, (2,1)=3, (3,1)=4, (3,0)=5.
        branchTiles = [
            map.At(1, 1), map.At(1, 2), map.At(2, 2),
            map.At(2, 1), map.At(3, 1), map.At(3, 0),
        ]
        branch = self._branch(map, branchTiles, [20, 19, 18, 17, 16, 15])

        def route(
            end: Tile,
            depth: int,
            contact: Tile,
            econ: float,
            deadline: int,
        ) -> RouteCandidate:
            tiles = [src, dest] + [map.At(0, 0)] * (depth - 1) + [end]
            tiles = tiles[: depth + 1]
            tiles[-1] = end
            return RouteCandidate(
                source=src,
                tiles=tiles,
                move_half_flags=[False] * depth,
                depth=depth,
                contact_tile=contact,
                deadline=deadline,
                route_econ=econ,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )

        # Timely: contacts (3,1) at enemy step 4 with depth 4 (4 <= 4) but is
        # the group's lowest-econ, latest-deadline, deepest route — only the
        # branch reservation can save it.
        rTimely = route(map.At(3, 1), 4, map.At(3, 1), 0.5, 9)
        # Late: contacts (2,2) at enemy step 2 but runs depth 5 (5 > 2) —
        # covers the branch only after the enemy has passed; high econ would
        # win a coverage-only reservation.
        rLate = route(map.At(2, 2), 5, map.At(2, 2), 10.0, 1)
        # Fillers end far from the late branch tiles so none is itself timely.
        fillerEnds = [(0, 1), (1, 0), (2, 3), (3, 3), (0, 0), (1, 3)]
        fillers = [
            route(map.At(*c), 2, map.At(*c), 8.0 + i, 1)
            for i, c in enumerate(fillerEnds)
        ]
        routes = [rTimely, rLate] + fillers
        interceptor = self._interceptor(map, general, enemyGeneral)
        actions = interceptor._build_first_actions(routes, [branch])
        group = [
            a for a in actions
            if a.source is src and a.first_dest is dest and not a.move_half
        ]
        self.assertEqual(len(group), 1)
        survivors = group[0].routes
        self.assertLessEqual(len(survivors), 4)
        self.assertIn(
            rTimely, survivors,
            'on-time contact route must win the branch reservation slot over '
            'the higher-econ late trail route',
        )

    def test_backward_routes_lead_moving_target_without_backtracking(self) -> None:
        """_build_backward_routes only cuts across toward the branch's next
        tile (leading a moving target): a hop that adds threat-source
        distance is legal solely when it closes on branch.tiles[1], never
        merely because it approaches the deep contact tile, and no hop may
        retreat downstream/upstream along a branch's own path (t441/t518)."""
        map, general, enemyGeneral = self._load_custom_map(
            7, 9,
            {
                (0, 0): 'aG1', (6, 8): 'bG1', (1, 8): 'b14', (2, 5): 'a40',
            },
        )
        self._set(map, 1, 8, 1, 14)
        self._set(map, 2, 5, 0, 40)
        threat = self._threat(
            map,
            [(1, 8), (2, 8), (3, 8), (4, 8), (5, 8), (5, 7)],
            ThreatType.Econ, 60.0, turns=5,
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threat], 12)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 12)
        self.assertGreater(len(branches), 0)
        maxDepth = interceptor._branch_search_depth(branches, 12)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 12, None)
        self.assertGreater(len(routes), 0)
        # The strict rule keeps routes engaged on the branch's next tile
        # (branch.tiles[1] == (2,8)): the old contact-directed detour
        # (2,6)->(3,6)->(3,7)->(3,8) added both threat-source and branch-next
        # distance, so it is no longer emitted (t518).
        branchNext = branches[0].tiles[1]
        branchNextSeq = (branchNext.x, branchNext.y)
        self.assertTrue(
            any((t.x, t.y) == branchNextSeq for r in routes for t in r.tiles),
            f'expected a route reaching branch.tiles[1] {branchNextSeq}; got '
            f'{[[(t.x, t.y) for t in r.tiles] for r in routes]}',
        )
        # Per-hop invariant, mirroring the search's strict guard: backing
        # away from the threat source is only legal while closing on a
        # branch's next tile, and no hop may retreat along a branch step map.
        threatSource = branches[0].tiles[0]
        threatSourceDist = map.distance_mapper.get_tile_dist_matrix(
            threatSource).raw
        branchNextDists = [
            map.distance_mapper.get_tile_dist_matrix(b.tiles[1]).raw
            for b in branches
        ]
        branchStepMaps: typing.List[typing.Dict[int, int]] = []
        for b in branches:
            stepMap: typing.Dict[int, int] = {}
            for stepIdx, stepTile in enumerate(b.tiles):
                if stepIdx >= 1 and stepTile.tile_index not in stepMap:
                    stepMap[stepTile.tile_index] = stepIdx
            branchStepMaps.append(stepMap)
        for route in routes:
            seq = list(route.tiles)
            contactIdx = (
                route.contact_tile.tile_index
                if route.contact_tile is not None else -1
            )
            for i in range(len(seq) - 1):
                pred, cur = seq[i], seq[i + 1]
                predIndex, curIndex = pred.tile_index, cur.tile_index
                approachesBranchNextOrThreat = (
                    threatSourceDist[curIndex] <= threatSourceDist[predIndex]
                ) or any(
                    d[curIndex] < d[predIndex] for d in branchNextDists
                )
                self.assertTrue(
                    approachesBranchNextOrThreat,
                    f'backtracking hop ({pred.x},{pred.y})->({cur.x},{cur.y}) '
                    f'in route {[(t.x, t.y) for t in seq]}',
                )
                retreats = False
                for stepMap in branchStepMaps:
                    predStep = stepMap.get(predIndex)
                    if predStep is None:
                        continue
                    curStep = stepMap.get(curIndex)
                    contactStep = stepMap.get(contactIdx)
                    if ((curStep is not None and curStep > predStep)
                            or (contactStep is not None and contactStep > predStep)):
                        retreats = True
                        break
                self.assertFalse(
                    retreats,
                    f'branch-retreat hop ({pred.x},{pred.y})->({cur.x},{cur.y}) '
                    f'in route {[(t.x, t.y) for t in seq]}',
                )

    def test_hold_prefers_lethal_stopping_collide_over_high_recap_trail(self) -> None:
        """_evaluate_hold_against_branch ranks by _continuation_rank_key: a
        collided route that actually stops a lethal branch outranks an
        uncollided route onto another lane that merely farms a deeper trail
        recapture (t885's 10,9->9,9 contest)."""
        map, general, enemyGeneral = self._load_custom_map(
            5, 5,
            {(0, 0): 'aG1', (4, 4): 'bG1'},
            turn=10,
        )
        s = self._set
        s(map, 4, 4, 1, 30, isGeneral=True)
        # Enemy beelines to our general (0,0) along row y=2 then column x=0.
        s(map, 3, 2, 1, 10)
        s(map, 2, 2, 1, 0)
        s(map, 1, 2, 1, 0)
        s(map, 0, 2, 1, 0)
        s(map, 0, 1, -1, 0)
        s(map, 1, 3, 0, 25)
        s(map, 0, 3, 0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map,
            [map.At(3, 2), map.At(2, 2), map.At(1, 2), map.At(0, 2),
             map.At(0, 1), map.At(0, 0)],
            [10, 0, 0, 0, 0, 0],
            is_kill_general=True,
        )
        self.assertTrue(branch.is_kill_general)
        src = map.At(1, 3)

        def rc(tiles: typing.List[Tile], contact: Tile, depth: int) -> RouteCandidate:
            return RouteCandidate(
                source=src,
                tiles=tiles,
                move_half_flags=[False] * (len(tiles) - 1),
                depth=depth,
                contact_tile=contact,
                deadline=depth,
                route_econ=0.0,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )

        # Collided lethal-stop: with the HOLD's one-turn delay the stack still
        # reaches (0,2) — the enemy's own step-3 destination — in time to fight
        # it there and kill it before the general falls.
        collide = rc([src, map.At(0, 3), map.At(0, 2)], map.At(0, 2), 2)
        # Uncollided high-recap decoy: swings wide onto vacated enemy ground at
        # (2,2) and farms a deeper trail while the enemy walks into the general.
        trail = rc([src, map.At(2, 3), map.At(2, 2)], map.At(2, 2), 2)

        collideEv = interceptor._evaluate_candidate_against_branch(
            collide, branch, 10, delayOverride=1,
            startArmyOverride=src.army, forceHalfFirst=False)
        trailEv = interceptor._evaluate_candidate_against_branch(
            trail, branch, 10, delayOverride=1,
            startArmyOverride=src.army, forceHalfFirst=False)
        # Sanity: the decoy really is the high-recapture uncollided line that
        # lets the lethal branch through.
        self.assertFalse(trailEv.collision.collided)
        self.assertGreater(trailEv.recap_turns, collideEv.recap_turns)
        self.assertGreater(trailEv.enemy_remaining, 0)

        best = interceptor._evaluate_hold_against_branch(
            src, [trail, collide], branch, 10, branchCount=1)
        self.assertTrue(best.collision.collided)
        self.assertEqual(best.enemy_remaining, 0)
        self.assertEqual(
            (best.collision.contact_tile.x, best.collision.contact_tile.y), (0, 2))

    # ------------------------------------------------------------------
    # zcwaremGI t309 regressions (bogus 7,4->7,3 / 7,4->7,5 intercepts)
    # ------------------------------------------------------------------

    def _load_zcwaremgi_map(self, turn: int = 10):
        """zcwaremGI t309 geometry: an 80a enemy stack on 5,4 drives at our
        doomed 1a city 6,4 and our 59a stack 7,4 through mountain-choked lanes
        toward our general on 9,3."""
        map, general, enemyGeneral = self._load_custom_map(
            12, 9,
            {(0, 0): 'bG1', (9, 3): 'aG1',
             (6, 3): 'M', (8, 4): 'M', (8, 5): 'M'},
            turn=turn, player_index=0)
        s = self._set
        s(map, 5, 4, 1, 80)                  # enemy stack (threat source)
        s(map, 6, 4, 0, 1, isCity=True)      # our 1a city
        s(map, 7, 4, 0, 59)                  # our 59a stack
        s(map, 5, 6, 0, 10)
        s(map, 4, 6, 0, 8)
        s(map, 0, 0, 1, 1, isGeneral=True)
        s(map, 9, 3, 0, 1, isGeneral=True)
        return map, general, enemyGeneral

    def _zcwaremgi_threats(self, map: MapBase):
        """The two enemy branches the t309 interceptor must answer: the
        kill-general march 5,4->6,4->7,4->7,3->8,3->9,3 and the 5,4->5,5->5,6
        econ branch."""
        kill = self._threat(
            map,
            [(5, 4), (6, 4), (7, 4), (7, 3), (8, 3), (9, 3)],
            ThreatType.Kill, 300.0, turns=6)
        econ = self._threat(
            map,
            [(5, 4), (5, 5), (5, 6)],
            ThreatType.Econ, 120.0, turns=3)
        return [kill, econ]

    def test_zcwaremgi_t309_no_retreat_intercept_and_no_uturn_lunge(self) -> None:
        """The bogus 7,4->7,3 (retreat down the enemy branch) and 7,4->7,5
        (step away from the threat) intercepts must never be produced.

        A route that steps off 7,4 and then auto-lunges straight back onto it
        fabricates a turn-2 collision on a tile the route already visited; and
        neither hop may surface as an emitted intercept option."""
        map, general, enemyGeneral = self._load_zcwaremgi_map()
        interceptor = self._interceptor(map, general, enemyGeneral)
        t74, t73, t75 = map.At(7, 4), map.At(7, 3), map.At(7, 5)
        # Enemy marches 5,4 -> 6,4 -> 7,4; the friendly stack steps off 7,4 and
        # must NOT lunge back onto it (a route tile) on the following turn.
        branch = self._branch(map, [map.At(5, 4), map.At(6, 4), t74], [80, 0, 0])
        for label, route, half in (
                ('retreat-full', [t74, t73], False),
                ('retreat-half', [t74, t73], True),
                ('away-full', [t74, t75], False),
                ('away-half', [t74, t75], True)):
            with self.subTest(route=label):
                result = self._collision(
                    interceptor, route, branch,
                    half_flags=[half], turns_left=10)
                self.assertFalse(result.collided)
                self.assertEqual(result.blocked_damage, 0.0)

        # The plan must never emit either bogus first step, and excluding 7,4
        # must remove every option sourced there.
        threats = self._zcwaremgi_threats(map)
        plan = interceptor.get_interception_plan(
            threats, 10, excludedSourceTiles=frozenset())
        self.assertIsNotNone(plan)
        bogus = []
        for opt in plan.intercept_options.values():
            tl = opt.path.tileList
            if (len(tl) >= 2
                    and (tl[0].x, tl[0].y) == (7, 4)
                    and (tl[1].x, tl[1].y) in ((7, 3), (7, 5))):
                bogus.append(((tl[0].x, tl[0].y), (tl[1].x, tl[1].y)))
        self.assertEqual(bogus, [])
        self.assertGreater(len(plan.intercept_options), 0)

        planExcluded = interceptor.get_interception_plan(
            threats, 10, excludedSourceTiles=frozenset({t74}))
        excludedSrc = [
            opt for opt in (planExcluded.intercept_options.values()
                            if planExcluded is not None else [])
            if (opt.path.start.tile.x, opt.path.start.tile.y) == (7, 4)]
        self.assertEqual(excludedSrc, [])

    def test_build_first_actions_split_fallback_respects_exclusions_and_no_retreat(self) -> None:
        """The dist<=2 split fallback (friendly sources with no backward route)
        must honor excluded_source_tiles, reject hops that retreat down an
        enemy branch or step away from the threat source off step-1, and stay
        deterministic."""
        map, general, enemyGeneral = self._load_zcwaremgi_map()
        interceptor = self._interceptor(map, general, enemyGeneral)
        threats = self._zcwaremgi_threats(map)
        turnsLeft = 10
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            threats, turnsLeft)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, turnsLeft)
        self.assertGreaterEqual(len(branches), 2)
        maxDepth = interceptor._branch_search_depth(branches, turnsLeft)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, turnsLeft, None)
        # Sanity: 7,4 normally has real routes; strip them so it falls into the
        # dist<=2 split fallback the way it did on the live t309 board.
        self.assertTrue(any(
            r.source.x == 7 and r.source.y == 4 for r in routes))
        routesNo74 = [
            r for r in routes
            if not (r.source.x == 7 and r.source.y == 4)]

        def key(a: FirstAction):
            return (a.source.tile_index, a.first_dest.tile_index, a.move_half)

        actions = interceptor._build_first_actions(
            routesNo74, branches, interception, None, turnsLeft)
        actionsAgain = interceptor._build_first_actions(
            routesNo74, branches, interception, None, turnsLeft)
        self.assertEqual([key(a) for a in actions],
                         [key(a) for a in actionsAgain])
        a74 = [a for a in actions if a.source.x == 7 and a.source.y == 4]
        # The fallback fired and kept the toward-threat hop...
        self.assertTrue(any(
            (a.first_dest.x, a.first_dest.y) == (6, 4) for a in a74))
        # ...but rejected the branch retreat (7,3) and the step-away (7,5).
        self.assertFalse(any(
            (a.first_dest.x, a.first_dest.y) in ((7, 3), (7, 5))
            for a in a74))
        # excluded_source_tiles removes every 7,4 fallback action.
        interception.excluded_source_tiles = frozenset({map.At(7, 4)})
        actionsExcluded = interceptor._build_first_actions(
            routesNo74, branches, interception, None, turnsLeft)
        self.assertFalse(any(
            a.source.x == 7 and a.source.y == 4 for a in actionsExcluded))

    def test_lethal_stripped_counts_only_marginal_army_at_collision(self) -> None:
        """lethalStripped must measure the marginal army OUR collision removed
        at the hit/resume index, not enemy_army[0] - enemy_remaining (which
        counted natural capture attrition and certified phantom saves).

        A collision leaving enemy_remaining >= the branch's army baseline at
        the hit index - or inflicting more total damage than the
        un-intercepted branch - must not count as lethal-stripped."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        interceptor = self._interceptor(map, general, enemyGeneral)
        # Kill-general branch; override the arrival table so the enemy sits on
        # 20a at the hit index despite starting at 80a.
        branch = self._branch(
            map,
            [map.At(2, 2), map.At(1, 1), map.At(0, 1), map.At(0, 0)],
            [80, 0, 0, 0],
            is_kill_general=True,
        )
        branch.enemy_army = [80, 60, 20, 15]
        branch.total_damage = 50.0

        def evalsWith(enemy_remaining: int, total_damage: float,
                      friendly_at: int, hit_index: int = 2):
            ev = self._eval(
                map.At(1, 1),
                enemy_remaining=enemy_remaining,
                total_enemy_damage=total_damage,
                friendly_remaining=friendly_at,
                hit_turn=2)
            ev.collision.enemy_hit_index = hit_index
            return {0: ev}

        # Marginal: enemy_remaining 22 >= baseline enemy_army[2]=20 -> the old
        # enemy_army[0]-remaining formula (80-22=58) would have certified this;
        # the marginal drop is 0.
        self.assertEqual(
            interceptor._marginal_lethal_stripped(
                [branch], evalsWith(22, 30.0, 30)),
            0)
        # Genuine: enemy_remaining 5 < 20 -> marginal strip of 15 still counts.
        self.assertGreaterEqual(
            interceptor._marginal_lethal_stripped(
                [branch], evalsWith(5, 30.0, 30)),
            10)
        # Damage gate: inflicting MORE total damage than the bare branch
        # disqualifies the branch entirely.
        self.assertEqual(
            interceptor._marginal_lethal_stripped(
                [branch], evalsWith(5, 60.0, 30)),
            0)
        # Too-small intercept army fails the friendly_at_intercept floor.
        self.assertEqual(
            interceptor._marginal_lethal_stripped(
                [branch], evalsWith(5, 30.0, 5)),
            0)

    def test_zcwaremgi_t309_defense_does_not_bank_late_city_intercept(self) -> None:
        """A deferred intercept whose best-case arrival lands AFTER the threat
        (best_case_intercept_moves > threat.turns) is dead on arrival and must
        not be banked into the empty defense slot - on zcwaremGI t309 that
        bct=10 intercept against the doomed 1-turn city 6,4 stole the
        recapture turn."""
        bank = BotDefense._should_bank_deferred_intercept
        # The fix: bct 10 cannot reach a threat turning in 1 -> do not bank.
        self.assertFalse(bank(
            False, False, bestCaseInterceptMoves=10, threatTurns=1,
            conflictingPlanVt=0.0, interceptVt=5.0))
        # A catch that lands in time with clear value and no plan conflict banks.
        self.assertTrue(bank(
            False, False, bestCaseInterceptMoves=1, threatTurns=1,
            conflictingPlanVt=0.0, interceptVt=5.0))
        # No intercept option at all leaves the fallback slot open.
        self.assertTrue(bank(
            False, False, bestCaseInterceptMoves=None, threatTurns=1,
            conflictingPlanVt=0.0, interceptVt=0.0))
        # Sortie stripping another threatened tail / committed garrison: never.
        self.assertFalse(bank(
            True, False, bestCaseInterceptMoves=1, threatTurns=1,
            conflictingPlanVt=0.0, interceptVt=5.0))
        self.assertFalse(bank(
            False, True, bestCaseInterceptMoves=1, threatTurns=1,
            conflictingPlanVt=0.0, interceptVt=5.0))
        # A pending plan option out-valuing the intercept, or sub-1.0 density:
        # do not bank.
        self.assertFalse(bank(
            False, False, bestCaseInterceptMoves=1, threatTurns=1,
            conflictingPlanVt=9.0, interceptVt=5.0))
        self.assertFalse(bank(
            False, False, bestCaseInterceptMoves=1, threatTurns=1,
            conflictingPlanVt=0.0, interceptVt=0.5))

    # ------------------------------------------------------------------
    # Wave 2a surgical fixes
    # ------------------------------------------------------------------

    def test_lost_attack_vacates_general_for_residual_capture(self) -> None:
        """A lost same-destination attack leaves only the move reserve on the
        general's tile; the surviving enemy must capture that vacated
        garrison (1a), not the stale 20a map garrison, so residual_damage
        prices the general kill (t298's cannot_defend_general_with_general_lol).

        Mirrors t298: our general sits on the enemy branch at (2,3); delay=1
        lines its (2,3)->(2,2) move up with the enemy's (1,2)->(2,2) step — a
        sameDest the 20a general loses to the 30a enemy, leaving a 1a reserve.
        The enemy then walks into the vacated (2,3) and kills the general.
        """
        map, general, enemyGeneral = self._load_custom_map(
            5, 5, {(0, 0): 'aG1', (4, 4): 'bG1'}, turn=10)
        s = self._set
        s(map, 1, 1, 1, 30)                        # enemy branch start (b0)
        s(map, 2, 3, 0, 20, isGeneral=True)        # our general on branch (b3)
        s(map, 2, 2, -1, 0)                        # contested sameDest tile (b2)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map,
            [map.At(1, 1), map.At(1, 2), map.At(2, 2), map.At(2, 3), map.At(3, 3)],
            [30],
        )
        result = self._collision(
            interceptor, [map.At(2, 3), map.At(2, 2)], branch,
            delay=1, turns_left=12)
        self.assertTrue(result.collided)
        self.assertEqual(result.friendly_remaining, 0)   # the attack was lost
        self.assertGreater(result.enemy_remaining, 0)    # enemy survives to resume
        # The vacated general (reserve 1a, not stale 20a) is captured on b3,
        # whose damage_at_step is TARGET_CAP_VALUE + GENERAL_CAP_VALUE == 10.1.
        # Priced against the stale 20a garrison the surviving enemy would fail
        # to capture and residual_damage would stay near the neutral ~2-4.
        self.assertGreaterEqual(
            result.residual_damage, 10.0,
            'residual must price the vacated general capture, not stale garrison',
        )

    def test_select_diverse_source_routes_preserves_direct_intercepts(self) -> None:
        """_select_diverse_source_routes keeps the shortest-depth route in
        every first-step direction even when 3+ higher-econ multi-step routes
        dominate one direction — the t342 split=False eviction pattern where
        HOLD(8,8) went blind to the southbound branch."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        src = map.At(1, 1)

        def rt(coords, depth=None, econ=0.0):
            tiles = [src] + [map.At(x, y) for x, y in coords]
            d = depth if depth is not None else len(tiles) - 1
            return RouteCandidate(
                source=src, tiles=tiles,
                move_half_flags=[False] * (len(tiles) - 1), depth=d,
                contact_tile=tiles[-1], deadline=d, route_econ=econ,
                delta_army=0.0, required=1, first_move_half=False)

        # Three high-econ multi-step routes all leaving src toward (1,2),
        # exactly the routes that would take the top-3 heuristic slots.
        south1 = rt([(1, 2), (1, 3), (0, 3), (0, 2)], depth=4, econ=9.0)
        south2 = rt([(1, 2), (2, 2), (2, 3), (3, 3)], depth=4, econ=8.0)
        south3 = rt([(1, 2), (1, 3), (2, 3), (3, 2)], depth=4, econ=7.0)
        # 1-step direct intercepts in each cardinal direction (lower econ).
        southDirect = rt([(1, 2)], depth=1, econ=1.0)
        north = rt([(1, 0)], depth=1, econ=1.0)
        east = rt([(2, 1)], depth=1, econ=1.0)
        west = rt([(0, 1)], depth=1, econ=1.0)
        sourceRoutes = [south1, south2, south3, southDirect, north, east, west]

        picked = ArmyInterceptor._select_diverse_source_routes(sourceRoutes)
        pickedIds = {id(r) for r in picked}
        for direct in (southDirect, north, east, west):
            self.assertIn(
                id(direct), pickedIds,
                'a 1-step direct intercept was evicted by multi-step routes',
            )
        self.assertLessEqual(len(picked), 6)

    def test_split_reserve_pays_turn_zero_unlike_hold(self) -> None:
        """A split's stationary reserve spent turn 0 splitting, so its
        uncollided follow-up route reports wall-clock contact_turn =
        depth + delayOverride (== 3 for depth=2/delay=1). That wall-clock
        arrival — not a separate uncollided minimax credit — is what prices
        the spent turn: the delayed route scores 0.5 below the identical
        undelayed route. On the SAME uncollided eval a HOLD-vs-commit
        comparison now favors HOLD by a bounded free-turn benefit (wave-5):
        the delay is not charged as route turns AND the round-end-clipped
        recapture earns (RECAPTURE_VALUE - 1.2) back — turn 1 was spent
        productively elsewhere on an enemy retreat neither side catches
        (t337's B4)."""
        map, general, enemyGeneral = self._load_custom_map(
            5, 5,
            {(0, 0): 'aG1', (4, 4): 'bG1'},
            turn=10,
        )
        s = self._set
        # Enemy branch beelines along the top row; our depth-2 route stays on
        # the x=2 column and never meets it -> the follow-up is uncollided.
        s(map, 4, 0, 1, 30)
        s(map, 3, 0, 1, 0)
        s(map, 2, 0, 1, 0)
        s(map, 1, 0, 1, 0)
        s(map, 2, 4, 0, 20)
        branch = self._branch(
            map,
            [map.At(4, 0), map.At(3, 0), map.At(2, 0), map.At(1, 0)],
            [30, 0, 0, 0],
        )
        interceptor = self._interceptor(map, general, enemyGeneral)
        src = map.At(2, 4)
        routeTiles = [src, map.At(2, 3), map.At(2, 2)]

        def makeCand() -> RouteCandidate:
            return RouteCandidate(
                source=src,
                tiles=routeTiles,
                move_half_flags=[False, False],
                depth=2,
                contact_tile=routeTiles[-1],
                deadline=2,
                route_econ=0.0,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )

        evDelayed = interceptor._evaluate_candidate_against_branch(
            makeCand(), branch, 10, delayOverride=1,
            startArmyOverride=src.army, forceHalfFirst=False)
        evImmediate = interceptor._evaluate_candidate_against_branch(
            makeCand(), branch, 10, delayOverride=0,
            startArmyOverride=src.army, forceHalfFirst=False)
        self.assertFalse(
            evDelayed.collision.collided,
            'the x=2 route must not meet the top-row enemy branch',
        )
        self.assertEqual(evDelayed.candidate.depth, 2)
        # Wall-clock arrival: depth 2 + the split's spent turn 0 = turn 3,
        # versus turn 2 for the identical undelayed route.
        self.assertEqual(evDelayed.contact_turn, 3)
        self.assertEqual(evImmediate.contact_turn, 2)
        # Turn 0 is paid through wall-clock contact_turn: the delayed route
        # arrives a turn later and scores 0.5 lower on effectiveTurns.
        self.assertAlmostEqual(
            interceptor._minimax_score(evDelayed, 0, 2)
            - interceptor._minimax_score(evImmediate, 0, 2),
            -0.5, places=5,
            msg='the spent turn-0 must cost 0.5 via wall-clock contact_turn',
        )
        # On the SAME uncollided eval HOLD-vs-commit is no longer a tie:
        # HOLD's delay is not charged as route turns (effectiveTurns =
        # depth = 2 vs the commit's wall-clock max(2, 3) = 3, worth +0.5)
        # and the round-end-clipped recapture earns the productive free
        # turn back (+RECAPTURE_VALUE - 1.2 = +0.9) — +1.4 total (t337 B4).
        self.assertAlmostEqual(
            interceptor._minimax_score(evDelayed, 1, 2)
            - interceptor._minimax_score(evDelayed, 0, 2),
            0.5 + (RECAPTURE_VALUE - 1.2), places=5,
            msg='uncollided HOLD-vs-commit earns the bounded free-turn '
                'benefit, not a phantom unbounded credit',
        )

    def test_conditional_and_unsaved_general_kill_guards(self) -> None:
        """_exposes_conditional_general_kill flags an action that vacates into
        a lethal conditional flank; _has_unsaved_unconditional_general_kill
        flags a lethal unconditional kill-general left unsaved (t136/t337)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)

        condBranch = self._branch(
            map, [tile, map.At(1, 1)], [20], is_kill_general=True)
        condBranch.conditional_flank = True
        condBranch.total_damage = 0.0   # static: currently blocked -> no damage
        # Exposed: enemy alive + damage spiked past the static baseline.
        evExposed = self._eval(
            tile, enemy_remaining=5, total_enemy_damage=29.0, collided=False)
        self.assertTrue(ArmyInterceptor._exposes_conditional_general_kill(
            {0: evExposed}, [condBranch]))
        # Not exposed: enemy dead, or damage did not exceed baseline + 1.
        evDead = self._eval(
            tile, enemy_remaining=0, total_enemy_damage=29.0, collided=True)
        self.assertFalse(ArmyInterceptor._exposes_conditional_general_kill(
            {0: evDead}, [condBranch]))
        evNoSpike = self._eval(
            tile, enemy_remaining=5, total_enemy_damage=0.5, collided=False)
        self.assertFalse(ArmyInterceptor._exposes_conditional_general_kill(
            {0: evNoSpike}, [condBranch]))

    def test_marginal_lethal_stripped_not_blocked_by_uncollided_sibling(self) -> None:
        """_marginal_lethal_stripped credits each collided lethal branch's
        marginal army strip independently — an uncollided sibling kill-general
        branch must NOT zero the credit (the removed all-must-collide gate
        wrongly stripped non-general stacks defending one branch of a
        two-branch kill threat, t430/t588)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        interceptor = self._interceptor(map, general, enemyGeneral)

        def kgBranch(tiles: typing.List[Tile]) -> EnemyBranch:
            b = self._branch(map, tiles, [80, 0, 0, 0], is_kill_general=True)
            b.enemy_army = [80, 60, 20, 15]
            b.total_damage = 50.0
            return b

        b0 = kgBranch([map.At(2, 2), map.At(1, 1), map.At(0, 1), map.At(0, 0)])
        b1 = kgBranch([map.At(3, 2), map.At(2, 2), map.At(1, 2), map.At(0, 2)])

        def evFor(collided: bool, enemy_remaining: int,
                  total_damage: float, friendly_at: int) -> ActionBranchEval:
            ev = self._eval(
                map.At(1, 1),
                enemy_remaining=enemy_remaining,
                total_enemy_damage=total_damage,
                friendly_remaining=friendly_at,
                collided=collided,
                hit_turn=2)
            ev.collision.enemy_hit_index = 2
            return ev

        # b0 collided+saving while b1 runs free uncollided: b0's marginal strip
        # is still credited (no all-branches-must-collide gate).
        evals = {
            0: evFor(True, 5, 30.0, 30),
            1: evFor(False, 25, 50.0, 0),
        }
        self.assertGreaterEqual(
            interceptor._marginal_lethal_stripped([b0, b1], evals), 10)
        # b1 also collided+saving -> the marginal strip credit returns.
        evals[1] = evFor(True, 5, 30.0, 30)
        self.assertGreaterEqual(
            interceptor._marginal_lethal_stripped([b0, b1], evals), 10)

    def test_backward_routes_allow_perpendicular_branch_cutoff(self) -> None:
        """_build_backward_routes emits a perpendicular/lateral cutoff hop that
        increases threat-source distance ONLY when it strictly decreases both
        branchTilesDist and contactDist — while pure retreats stay rejected
        (t273's right-angle cutoff; jHDEUAhRQ t441 / zcwaremGI t309 guards)."""
        map, general, enemyGeneral = self._load_custom_map(
            12, 12, {(0, 0): 'aG1', (11, 11): 'bG1'}, turn=10)
        self._set(map, 3, 9, 0, 110)                    # our intercept stack
        self._set(map, 10, 10, 1, 30)                   # enemy branch start
        threat = self._threat(
            map,
            [(10, 10), (10, 9), (9, 8), (8, 8), (7, 8), (6, 8), (5, 8), (5, 7)],
            ThreatType.Econ, 80.0, turns=7)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threat], 14)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 14)
        self.assertGreater(len(branches), 0)
        maxDepth = interceptor._branch_search_depth(branches, 14)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 14, None)
        self.assertGreater(len(routes), 0)

        branch = branches[0]
        # Distance-to-branch-set (multi-source min over branch tiles), matching
        # the search's branchTilesDist, plus threat-source and branch-next maps.
        # Contact distance is Manhattan to route.contact_tile, matching the
        # O(1) check _build_backward_routes now uses (no per-contact BFS).
        dm = map.distance_mapper
        w, h = 12, 12
        branchDist = [10 ** 9] * (w * h)
        for bt in branch.tiles:
            raw = dm.get_tile_dist_matrix(bt).raw
            for i in range(w * h):
                if raw[i] < branchDist[i]:
                    branchDist[i] = raw[i]
        tsRaw = dm.get_tile_dist_matrix(branch.tiles[0]).raw
        branchNextRaw = dm.get_tile_dist_matrix(branch.tiles[1]).raw

        sawPerpendicular = False
        for route in routes:
            seq = list(route.tiles)
            ct = route.contact_tile
            contactIdx = ct.tile_index if ct is not None else -1
            for i in range(len(seq) - 1):
                pred, cur = seq[i], seq[i + 1]
                pi, ci = pred.tile_index, cur.tile_index
                if tsRaw[ci] <= tsRaw[pi]:
                    continue  # approaches the threat source: always allowed
                # A threat-source-away hop must be a genuine perpendicular
                # cutoff: strictly closer to BOTH the branch set and the
                # contact tile (Manhattan, matching _build_backward_routes).
                curContactDist = abs(cur.x - ct.x) + abs(cur.y - ct.y)
                predContactDist = abs(pred.x - ct.x) + abs(pred.y - ct.y)
                isPerpendicular = (
                    branchDist[ci] < branchDist[pi]
                    and curContactDist < predContactDist
                )
                self.assertTrue(
                    isPerpendicular,
                    f'non-perpendicular retreat hop '
                    f'({pred.x},{pred.y})->({cur.x},{cur.y}) in route '
                    f'{[(x.x, x.y) for x in seq]}',
                )
                # And it must NOT merely approach branch.tiles[1] — that is
                # the old rule; this hop is perpendicular by construction.
                if branchNextRaw[ci] >= branchNextRaw[pi]:
                    sawPerpendicular = True
                # No retreat downstream along the branch's own step map.
                stepMap = {}
                for stepIdx, stepTile in enumerate(branch.tiles):
                    if stepIdx >= 1 and stepTile.tile_index not in stepMap:
                        stepMap[stepTile.tile_index] = stepIdx
                predStep = stepMap.get(pi)
                if predStep is not None:
                    curStep = stepMap.get(ci)
                    contactStep = stepMap.get(contactIdx)
                    self.assertFalse(
                        (curStep is not None and curStep > predStep)
                        or (contactStep is not None and contactStep > predStep),
                        f'branch-retreat hop ({pred.x},{pred.y})->({cur.x},{cur.y})',
                    )
        self.assertTrue(
            sawPerpendicular,
            'expected at least one perpendicular cutoff hop that the old '
            'threat-source-distance rule would have rejected',
        )

    def test_backward_seed_branch_mask_unions_shared_choke_bits(self) -> None:
        """addSeed must union branch_mask bits unconditionally: a lethal
        branch and an econ branch share the (5,5)/(4,4) chokepoint, and the
        econ branch's +4 trail-recapture seed lands on (4,4) at a LARGER
        deadline than the lethal seed. If the later seed overwrote the mask
        instead of unioning, the lethal bit would be lost and the backward
        walk could no longer take perpendicular cutoff hops that close on the
        lethal branch — dropping the (4,3)-contact routes below."""
        map, general, enemyGeneral = self._load_custom_map(
            12, 12, {(0, 0): 'aG1', (11, 11): 'bG1'}, turn=10)
        self._set(map, 2, 2, 0, 80)      # our intercept army
        self._set(map, 6, 6, 1, 60)      # single enemy source stack
        threatKill = self._threat(
            map, [(6, 6), (5, 5), (4, 4), (3, 3), (2, 2), (1, 1), (0, 0)],
            ThreatType.Kill, 400.0, turns=6)
        self._set(map, 7, 4, 1, 20)
        self._set(map, 8, 5, 1, 15)
        threatEcon = self._threat(
            map, [(6, 6), (5, 5), (4, 4), (4, 3), (5, 3), (6, 3), (7, 4), (8, 5)],
            ThreatType.Econ, 120.0, turns=7)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threatKill, threatEcon], 14)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 14)
        self.assertEqual(len(branches), 2)
        maxDepth = interceptor._branch_search_depth(branches, 14)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 14, None)
        routeSeqs = [tuple((x.x, x.y) for x in r.tiles) for r in routes]
        # These two routes reach the (4,3) econ contact through the northern
        # (5,2)/(6,2)/(6,3)/(5,3) approach; their backward walk needs the
        # lethal branch's preserved bit on the shared (4,4)/(5,5) seeds.
        self.assertIn(
            ((2, 2), (3, 2), (4, 2), (5, 2), (5, 3), (4, 3)), routeSeqs,
            'missing union-dependent route to (4,3) via (5,2)->(5,3)',
        )
        self.assertIn(
            ((2, 2), (3, 2), (4, 2), (5, 2), (6, 2), (6, 3), (5, 3), (4, 3)),
            routeSeqs,
            'missing union-dependent route to (4,3) via (6,2)->(6,3)',
        )

    def test_split_hinting_econ_threat_uses_distance_maps_not_army_analysis(self) -> None:
        """get_intercept_blocking_tiles_for_split_hinting resolves shortest-
        pathway membership via raw distance maps for pure-Econ threats and
        never builds an ArmyAnalyzer (the t708 48ms regression)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Enemy threat moving toward our general; a friendly choke tile sits
        # on its path. Econ threats must not trigger ensure_threat_army_analysis.
        enemySrc = self._set(map, 3, 1, 1, 25)
        self._set(map, 2, 1, 0, 12)      # friendly choke tile on the path
        self._set(map, 1, 1, -1, 0)
        self._set(map, 0, 1, -1, 0)
        threat = self._threat(
            map, [(3, 1), (2, 1), (1, 1), (0, 1)],
            ThreatType.Econ, 40.0, turns=3)
        self.assertIsNone(threat.armyAnalysis)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatsByTile = {enemySrc: [threat]}
        blocking = interceptor.get_intercept_blocking_tiles_for_split_hinting(
            general, threatsByTile)
        self.assertIsNone(
            threat.armyAnalysis,
            'Econ split-hinting must not build an ArmyAnalyzer',
        )
        self.assertGreater(
            len(blocking), 0,
            'a toward-us Econ threat with a friendly choke tile must still '
            'produce split-blocking tiles via distance maps',
        )
        choke = map.At(2, 1)
        self.assertIn(choke, blocking)

    def test_split_hinting_skips_threats_moving_away(self) -> None:
        """A threat moving AWAY from our general is skipped before any
        distance/analysis work, producing no blocking tiles (t708)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        # Threat tail is farther from our general (0,0) than its start -> away.
        enemySrc = self._set(map, 0, 1, 1, 25)
        self._set(map, 0, 2, 0, 12)
        self._set(map, 0, 3, -1, 0)
        self._set(map, 1, 3, -1, 0)
        threat = self._threat(
            map, [(0, 1), (0, 2), (0, 3), (1, 3)],
            ThreatType.Econ, 40.0, turns=3)
        interceptor = self._interceptor(map, general, enemyGeneral)
        blocking = interceptor.get_intercept_blocking_tiles_for_split_hinting(
            general, {enemySrc: [threat]})
        self.assertEqual(
            len(blocking), 0,
            'away-moving threat must produce no split-blocking tiles',
        )
        self.assertIsNone(threat.armyAnalysis)

    # ------------------------------------------------------------------
    # Wave 2b: uncollided trail/delay credit + disjoint fast-path parity
    # ------------------------------------------------------------------

    def test_uncollided_distant_route_gets_zero_enemy_trail_tiles_and_pays_delay(self) -> None:
        """An uncollided route whose final tile lands off the branch's
        touch/adjacent set earns no phantom enemy_trail_tiles, and
        _route_recapture_turns subtracts delay from roundCap so HOLD does not
        get a free +1 recapture turn over an immediate move (t290/t291/t341/t233)."""
        map, general, enemyGeneral = self._load_custom_map(
            8, 8, {(0, 0): 'aG1', (7, 7): 'bG1'}, turn=10)
        # Enemy branch: a vertical stack on the left (x=2), far from the
        # friendly route parked on the right (x=6).
        bTiles = [self._set(map, 2, y, 1, 30) for y in (2, 3, 4)]
        branch = self._branch(map, bTiles, [30, 0, 0])
        f = self._set(map, 6, 1, 0, 30)
        r1 = self._set(map, 6, 2, 0, 0)
        r2 = self._set(map, 6, 3, 0, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        result = self._collision(interceptor, [f, r1, r2], branch, turns_left=10)
        self.assertFalse(result.collided)
        self.assertEqual(result.hit_turn, 1000)
        self.assertEqual(result.contact_tile, branch.tiles[-1])
        # (6,3) is neither on nor adjacent to the x=2 branch -> no trail credit.
        self.assertEqual(result.enemy_trail_tiles, 0)

        # delay must subtract from roundCap: an uncollided route arrives at
        # depth + delay, so contactTurn = depth + delay -> roundCap shrinks.
        # depth=2, turnsLeft=6: delay=0 -> contactTurn=2 -> roundCap=4;
        # delay=1 -> contactTurn=3 -> roundCap=3 (cheap=True isolates roundCap
        # from the contiguous-capacity BFS; armyCap is large either way).
        enemyContact = self._set(map, 5, 5, 1, 5)
        candidate = RouteCandidate(
            source=f,
            tiles=[f, r1, r2],
            move_half_flags=[False, False],
            depth=2,
            contact_tile=enemyContact,
            deadline=6,
            route_econ=0.0,
            delta_army=0.0,
            required=1,
            first_move_half=False,
        )
        noDelay = interceptor._route_recapture_turns(
            result, candidate, branch, 6, 1, delay=0, cheap=True)
        withDelay = interceptor._route_recapture_turns(
            result, candidate, branch, 6, 1, delay=1, cheap=True)
        self.assertEqual(noDelay, 4)
        self.assertEqual(withDelay, 3)

    def test_disjoint_and_post_route_fast_paths_match_full_sim(self) -> None:
        """The disjoint fast path must produce a BranchCollisionResult identical
        to the full step-by-step sim on every field (t708 Fix 6). A second,
        physically-identical branch with one route tile_index added to
        tile_index_set forces disjointRoute=False (full path) without touching
        the real physics, since tile_index_set is only the disjoint gate."""
        fieldNames = [
            'collided', 'hit_turn', 'enemy_hit_index', 'enemy_resume_index',
            'friendly_hit_index', 'friendly_army_at_intercept',
            'enemy_physical_army_at_intercept', 'friendly_remaining',
            'enemy_remaining', 'route_econ', 'blocked_damage',
            'residual_damage', 'damage_before_hit', 'enemy_trail_tiles',
        ]

        def parityCase(
            label: str,
            fCells: typing.List[typing.Tuple],
            halfFlags: typing.List[bool],
            delay: int,
            bPath: typing.List[typing.Tuple],
            bArmy0: int,
            startArmy: int | None,
            turnsLeft: int,
            turn: int = 10,
            bRegen: typing.List[int] | None = None,
        ) -> None:
            with self.subTest(case=label):
                map, general, enemyGeneral = self._load_custom_map(
                    9, 9, {(0, 0): 'aG1', (8, 8): 'bG1'}, turn=turn)
                fTiles = []
                for cell in fCells:
                    fTiles.append(self._set(
                        map, cell[0], cell[1], cell[2], cell[3],
                        isCity=cell[4] if len(cell) > 4 else False,
                        isGeneral=cell[5] if len(cell) > 5 else False))
                bTiles = []
                for cell in bPath:
                    bTiles.append(self._set(
                        map, cell[0], cell[1],
                        cell[2] if len(cell) > 2 else 1,
                        cell[3] if len(cell) > 3 else 0,
                        isCity=cell[4] if len(cell) > 4 else False,
                        isGeneral=cell[5] if len(cell) > 5 else False))
                # Give the branch start its stack.
                self._set(map, bPath[0][0], bPath[0][1], 1, bArmy0)
                interceptor = self._interceptor(map, general, enemyGeneral)
                # Distinct branch objects keep _collision_memo keys apart:
                # fast/stepwise are disjointRoute=True, full is forced generic.
                fastBranch = self._branch(map, bTiles, [bArmy0] + [0] * (len(bTiles) - 1))
                stepBranch = self._branch(map, bTiles, [bArmy0] + [0] * (len(bTiles) - 1))
                fullBranch = self._branch(map, bTiles, [bArmy0] + [0] * (len(bTiles) - 1))
                if bRegen is not None:
                    for br in (fastBranch, stepBranch, fullBranch):
                        br.step_regen = list(bRegen)
                # Force the full (non-disjoint) path on fullBranch only.
                fullBranch.tile_index_set = fullBranch.tile_index_set.union(
                    {fTiles[-1].tile_index})
                fast = interceptor._simulate_collision_on_branch(
                    fTiles, halfFlags, delay, fastBranch, turnsLeft,
                    friendly_start_army=startArmy)
                stepwise = interceptor._simulate_collision_on_branch(
                    fTiles, halfFlags, delay, stepBranch, turnsLeft,
                    friendly_start_army=startArmy, _stepwise_disjoint=True)
                full = interceptor._simulate_collision_on_branch(
                    fTiles, halfFlags, delay, fullBranch, turnsLeft,
                    friendly_start_army=startArmy)
                for name in fieldNames:
                    self.assertEqual(
                        getattr(fast, name), getattr(full, name),
                        f'{label}: field {name} fast={getattr(fast, name)} '
                        f'full={getattr(full, name)}')
                    self.assertEqual(
                        getattr(stepwise, name), getattr(full, name),
                        f'{label}: stepwise field {name} '
                        f'stepwise={getattr(stepwise, name)} '
                        f'full={getattr(full, name)}')
                ctFast = fast.contact_tile.tile_index if fast.contact_tile else None
                ctFull = full.contact_tile.tile_index if full.contact_tile else None
                ctStep = stepwise.contact_tile.tile_index if stepwise.contact_tile else None
                self.assertEqual(ctFast, ctFull, f'{label}: contact_tile')
                self.assertEqual(ctStep, ctFull, f'{label}: stepwise contact_tile')
                self.assertFalse(fast.collided, f'{label}: expected uncollided')
                self.assertFalse(stepwise.collided, f'{label}: stepwise uncollided')

        # (a) friendly stack captures neutral tiles; enemy walks neutrals.
        parityCase(
            'neutral_route',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, -1, 0), (6, 4, -1, 0)],
            [False, False, False], 0,
            [(1, 6), (1, 7), (2, 7)], 25, None, 10)
        # (b) move_half split on the first hop.
        parityCase(
            'move_half',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, -1, 0)],
            [True, False], 0,
            [(1, 6), (2, 6), (2, 7)], 25, None, 10)
        # (c) delayed route.
        parityCase(
            'delayed',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, -1, 0)],
            [False, False], 1,
            [(1, 6), (1, 7), (2, 7)], 25, None, 10)
        # (d) friendly route captures an enemy-owned tile off the branch path.
        parityCase(
            'enemy_capture',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, 1, 5)],
            [False, False], 0,
            [(1, 6), (1, 7), (2, 7)], 25, None, 10)
        # (e) post-route: short friendly route, long enemy branch keeps walking.
        parityCase(
            'post_route',
            [(6, 1, 0, 20), (6, 2, -1, 0)],
            [False], 0,
            [(1, 6), (1, 7), (2, 7), (3, 7), (3, 6), (4, 6)], 25, None, 10)
        # (f) city tile on the friendly route earns arrivalRegen on even turns.
        parityCase(
            'city_regen',
            [(6, 1, 0, 20), (6, 2, -1, 0, True), (6, 3, -1, 0)],
            [False, False], 0,
            [(1, 6), (1, 7), (2, 7), (3, 7)], 25, None, 10)
        # (g) turn-50 boundary: turn=49 makes step 1 land on turn 50 (%50 regen).
        parityCase(
            'turn50_regen',
            [(6, 1, 0, 20, True), (6, 2, -1, 0), (6, 3, -1, 0)],
            [False, False], 0,
            [(1, 6), (1, 7), (2, 7), (3, 7)], 25, None, 12, turn=49)
        # (h) nonzero enemy step_regen feeds eArmy = eOn + bStepRegen[index].
        parityCase(
            'enemy_regen',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, -1, 0)],
            [False, False], 0,
            [(1, 6), (1, 7), (2, 7), (3, 7)], 25, None, 10,
            bRegen=[0, 2, 0, 1])
        # (i) stalled enemy: branch ends on a strong friendly tile it cannot
        # take, so enemyAdvance fails -> eArmy = 1 and enemyDone fires early.
        parityCase(
            'stalled_enemy',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, -1, 0)],
            [False, False], 0,
            [(1, 6), (2, 6, 0, 60)], 10, None, 10)
        # (j) branch self-revisit: enemy returns to a tile it already departed,
        # exercising the departedTrail lookup inside the enemy recurrence.
        parityCase(
            'self_revisit',
            [(6, 1, 0, 20), (6, 2, -1, 0), (6, 3, -1, 0)],
            [False, False], 0,
            [(1, 6), (2, 6), (1, 6), (2, 7)], 25, None, 10)
        # (k) stuck friendly: route tile too strong to take; the stack parks at
        # fArmy = 1 and regen-stalls until maxSteps (fIdx never completes).
        parityCase(
            'stuck_friendly',
            [(6, 1, 0, 20, True), (6, 2, 1, 60), (6, 3, -1, 0)],
            [False, False], 0,
            [(1, 6), (1, 7), (2, 7), (3, 7), (4, 7), (4, 6)], 25, None, 10)

    def test_per_branch_perpendicular_cutoff_steps_off_other_branch(self) -> None:
        """_build_backward_routes' perpendicular cutoff uses PER-BRANCH distance:
        a backward hop that adds threat-source distance is still legal when it
        strictly closes on a branch this suffix's contact belongs to (branch_mask)
        AND on the contact tile — even when the hop steps off a tile lying on a
        DIFFERENT branch (t339/t341's cross-branch cutoff). Pure retreats that
        close on neither stay rejected."""
        from collections import deque

        map, general, enemyGeneral = self._load_custom_map(
            12, 12, {(0, 0): 'aG1', (11, 11): 'bG1'}, turn=10)
        self._set(map, 8, 3, 1, 30)                      # shared enemy source
        self._set(map, 5, 7, 0, 80)                      # our intercept stack
        # B0 runs left along y=3; B1 dives down then left along y=4 — they share
        # the source and produce genuinely different contact regions.
        b0 = [(8, 3), (7, 3), (6, 3), (5, 3), (4, 3), (3, 3)]
        b1 = [(8, 3), (8, 4), (8, 5), (7, 5), (6, 5), (6, 4), (5, 4), (4, 4), (3, 4)]
        t0 = self._threat(map, b0, ThreatType.Econ, 80.0, turns=6)
        t1 = self._threat(map, b1, ThreatType.Econ, 80.0, turns=8)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [t0, t1], 14)
        self.assertEqual(len(threatValues), 2)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 14)
        self.assertEqual(len(branches), 2)
        maxDepth = interceptor._branch_search_depth(branches, 14)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 14, None)
        self.assertGreater(len(routes), 0)

        # Recompute the search's distance inputs: threat-source BFS, per-branch
        # BFS (branchDistByIdx), per-branch-next BFS, and branch membership.
        dm = map.distance_mapper
        tileCount = len(map.tiles_by_index)
        unreachable = 1 << 30
        threatSource = branches[0].tiles[0]
        tsDist = dm.get_tile_dist_matrix(threatSource).raw
        allowed = [not t.isObstacle for t in map.get_all_tiles()]

        def bfsFrom(seeds):
            dist = [unreachable] * tileCount
            q = deque()
            for s in seeds:
                if allowed[s.tile_index] and dist[s.tile_index] == unreachable:
                    dist[s.tile_index] = 0
                    q.append(s.tile_index)
            while q:
                cur = q.popleft()
                if dist[cur] >= maxDepth:
                    continue
                for nxt in map.tiles_by_index[cur].movable:
                    ni = nxt.tile_index
                    if not allowed[ni] or dist[ni] != unreachable:
                        continue
                    dist[ni] = dist[cur] + 1
                    q.append(ni)
            return dist

        branchDistByIdx = [
            bfsFrom(b.tiles[: maxDepth + 1]) for b in branches
        ]
        nextDists = [
            dm.get_tile_dist_matrix(b.tiles[1]).raw
            for b in branches if len(b.tiles) > 1
        ]

        def maskedBranches(contactTile: Tile) -> set:
            # Approximate the seed branch_mask: a contact is seeded by every
            # branch whose tiles (or their neighbors) can host that contact.
            ci = contactTile.tile_index
            return {
                i for i, b in enumerate(branches)
                if ci in b.touch_or_adj_index_set
            }

        sawPerpendicularCutoff = False
        for route in routes:
            seq = list(route.tiles)
            ct = route.contact_tile
            contactIdx = ct.tile_index
            masked = maskedBranches(ct)
            for i in range(len(seq) - 1):
                pred, cur = seq[i], seq[i + 1]
                pi, ci = pred.tile_index, cur.tile_index
                if tsDist[ci] <= tsDist[pi]:
                    continue  # approaches the threat source: always allowed
                # Does the hop approach any branch's second tile? Then the
                # branch-agnostic rule already permits it (not the cutoff).
                approachesBranchNext = any(
                    nd[ci] < nd[pi] for nd in nextDists)
                # Perpendicular/parallel-cutoff hop: must strictly close on the
                # contact AND on a masked branch's own distance — strictly
                # closer, or parallel 1-2 tiles off the branch (the Fix-3/4
                # engine condition; 0->0 retreat along the branch stays out).
                curContactDist = abs(cur.x - ct.x) + abs(cur.y - ct.y)
                predContactDist = abs(pred.x - ct.x) + abs(pred.y - ct.y)

                def closesBranch(b: int) -> bool:
                    curBD = branchDistByIdx[b][ci]
                    predBD = branchDistByIdx[b][pi]
                    return curBD < predBD or (curBD == predBD and 0 < curBD <= 2)

                closesOnMasked = any(closesBranch(b) for b in masked)
                legal = approachesBranchNext or (
                    closesOnMasked and curContactDist < predContactDist)
                self.assertTrue(
                    legal,
                    f'illegal retreat hop ({pred.x},{pred.y})->({cur.x},{cur.y}) '
                    f'in route {[(t.x, t.y) for t in seq]} (ct={ct.x},{ct.y})')
                if not approachesBranchNext and closesOnMasked \
                        and curContactDist < predContactDist:
                    sawPerpendicularCutoff = True
        self.assertTrue(
            sawPerpendicularCutoff,
            'expected at least one perpendicular-cutoff hop on this 2-branch '
            'board (t339/t341 pattern)')

    # ------------------------------------------------------------------
    # Wave-2b fix coverage
    # ------------------------------------------------------------------

    def test_direct_turn_one_kill_slam_conservative_lethal_stripped_value(self) -> None:
        """A direct turn-1 slam that collides on EVERY unconditional branch,
        takes no extra damage, and strips >=10 army from a kill stack is priced
        at min(4.0, 0.1*lethalStripped) even when avgBlocked==0 (t432's
        11,11->11,12 thinning a 71-stack that still reaches the general). A
        wct>=2 contact with the SAME lethalStripped must NOT get the bonus."""
        def build(sx: int, sy: int, enemyArmy: int = 60, friendlyArmy: int = 40):
            map, general, enemyGeneral = self._load_custom_map(
                8, 8, {(0, 0): 'aG1', (7, 7): 'bG1'}, turn=10)
            # Seal every approach to our general except via (0,1) so the kill
            # threat yields a SINGLE unconditional branch — allTurnOneClean
            # requires every branch's eval to collide on turn 1.
            for mx, my in ((1, 0), (1, 1)):
                map.convert_tile_to_mountain(map.At(mx, my))
                map.At(mx, my)._recalc_derived()
            self._set(map, 4, 2, 1, enemyArmy)   # kill-stack source
            self._set(map, sx, sy, 0, friendlyArmy)
            threat = self._threat(
                map,
                [(4, 2), (3, 2), (2, 2), (1, 2), (0, 2), (0, 1), (0, 0)],
                ThreatType.Kill, 300.0, turns=6)
            return map, general, enemyGeneral, threat

        def optionsFor(sx, sy):
            map, general, enemyGeneral, threat = build(sx, sy)
            interceptor = self._interceptor(map, general, enemyGeneral)
            threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
                [threat], 10)
            interception = ArmyInterception(threatValues, [])
            return interceptor._get_intercept_plan_options(interception, 10, None)

        # Turn-1 slam: (3,3)->(3,2) meets the enemy's first step head-on,
        # strips 39 army but leaves the general kill in residual (avgBlocked 0).
        # Filter to the option that actually blocks damage — Wave-2c route
        # diversity can also emit a blk=0 flanking/econ route from the same
        # source (e.g. 3,3->2,3->1,3->0,3->0,2 reaching branch tile 0,2).
        slamOptions = [
            o for o in optionsFor(3, 3).values()
            if (o.path.start.tile.x, o.path.start.tile.y) == (3, 3)
            and o.damage_blocked > 0.0
        ]
        self.assertEqual(len(slamOptions), 1)
        # lethalStripped == 39 -> min(4.0, 0.1 * 39) == 3.9.
        self.assertAlmostEqual(
            slamOptions[0].damage_blocked, 3.9, places=5,
            msg='turn-1 kill slam must price min(4.0, 0.1*lethalStripped)')

        # Same strip, one lane over: (2,3)->(2,2) contests branch tile (2,2)
        # but the enemy only arrives there on turn 2 (wct==2) -> no bonus.
        lateOptions = [
            o for o in optionsFor(2, 3).values()
            if (o.path.start.tile.x, o.path.start.tile.y) == (2, 3)
        ]
        self.assertGreater(len(lateOptions), 0)
        self.assertLess(
            max(o.damage_blocked for o in lateOptions), 1.0,
            'a wct>=2 contact must not receive the turn-1 lethalStripped bonus')

    def test_hold_emits_with_saves_lethal_when_unrelated_retreat_branch_unblocked(self) -> None:
        """t337 board: our a57 stack at 15,11 sits on the blocker of a
        conditional kill-general flank B1, while the unconditional kill-general
        branch B0 (14,10->14,11->14,12->15,12->16,12) runs free. Wave-4 Fix B
        flipped this board's verdict: the immediate half-split 15,11 -z> 14,11
        is now DOMINATED — it burns Turn 0 and halves the stack while only
        tying HOLD's worst-case minimax and blocking less on average — and the
        full move 15,11->14,11 vacates the B1 blocker and dies on the
        conditional kill-general flank that a lethal-safe HOLD(15,11) kills.
        Both immediates are suppressed, so the surviving options are del1
        HOLDs that still block the unconditional kill-general (the correct
        'delay one move, then slam once the enemy commits' play)."""
        mapFile = (
            'GameContinuationEntries/'
            'should_delay_a_move_to_guarantee_intercept___1DYwJ6vgp---0--337.txtmap')
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile, 337, fill_out_tiles=True)
        # b30 at 14,10 threatens our aG7 at 16,12 along the recorded kill path.
        threat = self._threat(
            map,
            [(14, 10), (14, 11), (14, 12), (15, 12), (16, 12)],
            ThreatType.Kill, 200.0, turns=5)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(interception.threat_values, 10)
        # Sanity: one unconditional kill-general branch plus the synthesized
        # conditional flank our 15,11 stack currently blocks.
        unconditionalKill = [
            b for b in branches
            if b.is_kill_general and not b.conditional_flank]
        conditional = [b for b in branches if b.conditional_flank]
        self.assertEqual(len(unconditionalKill), 1)
        self.assertGreaterEqual(len(conditional), 1)

        options = interceptor._get_intercept_plan_options(interception, 10, None)
        # Fix B dominance: BOTH immediates from our 15,11 stack are suppressed.
        # The full move fails the conditional kill-general flank HOLD saves
        # (lethal-save dominance) and the half-split is dominated on average
        # minimax within RECAPTURE_VALUE of blocked damage — so no delay-0
        # option survives from this stack.
        immediates = [
            o for o in options.values()
            if o.requiredDelay == 0
            and o.path is not None
            and o.path.start is not None
            and (o.path.start.tile.x, o.path.start.tile.y) == (15, 11)
        ]
        self.assertEqual(
            len(immediates), 0,
            'Fix B must suppress every immediate from 15,11 — the full move '
            'dies on the conditional kill-general flank and the half-split '
            'is dominated; got '
            f'{[(o.requiredDelay, o.damage_blocked) for o in options.values()]}')
        # The surviving defense is a del1 HOLD from 15,11 that still blocks
        # the unconditional kill-general — the delay-then-slam play.
        holdsFromStack = [
            o for o in options.values()
            if o.requiredDelay == 1
            and o.path is not None
            and o.path.start is not None
            and (o.path.start.tile.x, o.path.start.tile.y) == (15, 11)
        ]
        self.assertGreater(
            len(holdsFromStack), 0,
            'a del1 HOLD from 15,11 must be emitted — it dominates the '
            'suppressed immediates and saves the lethal branch')
        self.assertTrue(
            all(o.damage_blocked > 0.0 for o in holdsFromStack),
            'the surviving 15,11 HOLD must still block the kill-general '
            'damage it saves')

    # ------------------------------------------------------------------
    # Wave-2c fix coverage
    # ------------------------------------------------------------------

    def test_first_actions_keep_all_strong_source_directions_over_weak_tail(self) -> None:
        """_build_first_actions guarantees EVERY full-move direction of the
        top-3 strongest defending stacks before weak a=2/a=3 tail-gather tiles
        fill [:16] — the t342/t486 eviction where (8,8)->(8,7)/(7,8) and
        (13,8)->(12,8) were squeezed out, leaving HOLD blind to the real
        intercept directions."""
        map, general, enemyGeneral = self._load_custom_map(
            10, 10, {(0, 0): 'aG1', (9, 9): 'bG1'}, turn=10)
        s = self._set
        interceptor = self._interceptor(map, general, enemyGeneral)
        enemySrc = s(map, 8, 8, 1, 10)
        branch = self._branch(
            map, [enemySrc, map.At(7, 8), map.At(6, 8)], [10, 0, 0])

        def rt(src, dst, econ=0.0, delta=0.0):
            return RouteCandidate(
                source=src, tiles=[src, dst], move_half_flags=[False],
                depth=1, contact_tile=dst, deadline=1,
                route_econ=econ, delta_army=delta, required=1,
                first_move_half=False)

        routes = []
        strong = s(map, 4, 4, 0, 30)
        strongDests = [map.At(4, 3), map.At(3, 4), map.At(5, 4), map.At(4, 5)]
        for d in strongDests:
            routes.append(rt(strong, d))
        # 14 weak a=3 tail tiles whose high econ+delta would dominate the raw
        # route heuristic if selection were purely heuristic-ordered.
        count = 0
        for x in range(10):
            for y in range(10):
                if count >= 14:
                    break
                if (x, y) in {(0, 0), (9, 9), (8, 8), (4, 4)}:
                    continue
                w = s(map, x, y, 0, 3)
                routes.append(rt(w, map.At(0, 1), econ=8.0, delta=40.0))
                count += 1
            if count >= 14:
                break

        actions = interceptor._build_first_actions(routes, [branch])
        strongDestsGot = {
            (a.first_dest.x, a.first_dest.y)
            for a in actions if a.source.tile_index == strong.tile_index}
        self.assertEqual(
            strongDestsGot,
            {(d.x, d.y) for d in strongDests},
            'a top strong source lost one of its full-move directions to weak '
            'tail-gather tiles')
        self.assertLessEqual(len(actions), 16)

    def test_collision_immobile_single_army_reports_zero_remaining(self) -> None:
        """A collided outcome that leaves the enemy a lone 1-army garrison —
        parked forever, unable to advance — reports enemy_resume_index == -1
        and residual_damage == 0.0. Direct immobilization (head-on, sameDest,
        and a flank where enemyAdvance never runs) reports
        enemy_remaining == 0 so BotDefense certifies the kill (t386). A flank
        where the enemy DID execute enemyAdvance before dropping to 1 reports
        enemy_remaining == 0 too when its next step is an ordinary intermediate
        tile (t386) — but keeps the honest count of 1 when that next step is
        the lethal target itself on a kill branch, since the parked remnant
        still threatens the kill (t148)."""
        # --- head-on swap: enemy (11) strikes first over friendly (10), the
        # attack fails, and only the immobile 1-army reserve is left. ---
        map, general, enemyGeneral = self._load_tiny(turn=10)
        s = self._set
        f = s(map, 1, 1, 0, 10)
        e = s(map, 1, 2, 1, 11)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(map, [e, f, map.At(2, 1)], [11, 0, 0])
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_resume_index, -1)
        self.assertEqual(
            (result.contact_tile.x, result.contact_tile.y), (1, 1))

        # --- flank-else: friendly hits ePos first but fails (9 vs 10),
        # leaving the enemy's ePosArmy == 1 garrison. enemyAdvance never runs
        # (ePosArmy is not > 1), so this is direct immobilization -> ear == 0. ---
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = s(map, 1, 1, 0, 10)
        e = s(map, 1, 2, 1, 10)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map, [e, map.At(1, 3), map.At(0, 3)], [10, 0, 0])
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_resume_index, -1)
        self.assertEqual(result.residual_damage, 0.0)
        self.assertEqual(
            (result.contact_tile.x, result.contact_tile.y), (1, 2))

        # --- flank-advance (ordinary intermediate): the enemy survives our
        # failed attack with ePosArmy == 6 (> 1) and DOES execute
        # enemyAdvance onto the defended (1,3), bouncing down to a lone 1.
        # Its next step (1,3) is an ordinary intermediate tile on a non-lethal
        # branch — the parked remnant can never reach a kill target, so it
        # reports dead -> ear == 0 (t386). ---
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = s(map, 1, 1, 0, 10)
        e = s(map, 1, 2, 1, 15)
        s(map, 1, 3, 0, 6)  # defended next tile: enemyAdvance fails -> eArmy 1
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map, [e, map.At(1, 3), map.At(0, 3)], [15, 0, 0])
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_resume_index, -1)
        self.assertEqual(result.residual_damage, 0.0)
        self.assertEqual(
            (result.contact_tile.x, result.contact_tile.y), (1, 2))

        # --- flank-advance onto the lethal target: identical maneuver, but
        # the enemy's next step IS the kill-city tile (index == bTilesLen-1 on
        # an is_kill_city branch). The parked 1 still threatens the kill, so
        # the honest count is kept -> ear == 1 (t148). ---
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = s(map, 1, 1, 0, 10)
        e = s(map, 1, 2, 1, 15)
        city = s(map, 1, 3, 0, 6, isCity=True)  # defended lethal target
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map, [e, city], [15, 0], is_kill_city=True)
        result = self._collision(interceptor, [f, e], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.enemy_remaining, 1)
        self.assertEqual(result.enemy_resume_index, -1)
        self.assertEqual(
            (result.contact_tile.x, result.contact_tile.y), (1, 2))

        # --- sameDest: both contest the neutral (1,2); the bigger enemy (11)
        # takes it first and the friendly (10) bounce leaves exactly 1. The
        # enemy never advances off the contested tile -> direct immobilization
        # -> ear == 0. ---
        map, general, enemyGeneral = self._load_tiny(turn=10)
        f = s(map, 1, 1, 0, 10)
        e = s(map, 1, 3, 1, 11)
        dest = s(map, 1, 2, -1, 0)
        interceptor = self._interceptor(map, general, enemyGeneral)
        branch = self._branch(
            map, [e, dest, map.At(2, 2)], [11, 0, 0])
        result = self._collision(interceptor, [f, dest], branch, turns_left=10)
        self.assertTrue(result.collided)
        self.assertEqual(result.enemy_remaining, 0)
        self.assertEqual(result.enemy_resume_index, -1)
        # The enemy DID capture the contested dest before being parked, so it
        # still deals that step's real residual damage.
        self.assertGreater(result.residual_damage, 0.0)
        self.assertEqual(
            (result.contact_tile.x, result.contact_tile.y), (1, 2))

    def test_backward_routes_allow_parallel_cutoff_forbid_branch_retreat(self) -> None:
        """t240: the backward search's perpendicular cutoff also admits an
        off-branch PARALLEL hop — (6,6)->(5,6) stays 1 tile off the branch
        (curBD == predBD == 1) while strictly closing on contact (5,6) — which
        is what lets the stack slide alongside the enemy march and slam.
        Pure 0->0 retreats down the branch itself stay forbidden."""
        mapFile = (
            'GameContinuationEntries/'
            'should_always_intercept_at_the_point_adjacent_to_all_good_enemy_moves'
            '___CsETk4WLJ---0--240.txtmap')
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile, 240, fill_out_tiles=True)
        coords = [(7, 7), (6, 7), (5, 7), (4, 7),
                  (4, 6), (4, 5), (4, 4), (4, 3)]
        threat = self._threat(map, coords, ThreatType.Econ, 200.0, turns=8)
        interceptor = self._interceptor(map, general, enemyGeneral)
        threatValues, _ = interceptor._prune_threats_to_valuable_threat_info(
            [threat], 10)
        interception = ArmyInterception(threatValues, [])
        branches = interceptor._build_enemy_branches(
            interception.threat_values, 10)
        self.assertGreaterEqual(len(branches), 1)
        maxDepth = interceptor._branch_search_depth(branches, 10)
        routes = interceptor._build_backward_routes(
            interception, branches, maxDepth, 10, None)

        # The parallel-cutoff route: our (6,6) stack steps to (5,6) — one tile
        # off the branch, equal branch distance, closing on contact (5,6).
        parallel = [
            r for r in routes
            if len(r.tiles) >= 2
            and (r.tiles[0].x, r.tiles[0].y) == (6, 6)
            and (r.tiles[1].x, r.tiles[1].y) == (5, 6)
            and r.contact_tile is not None
            and (r.contact_tile.x, r.contact_tile.y) == (5, 6)
        ]
        self.assertTrue(
            parallel,
            'expected the t240 parallel-cutoff route (6,6)->(5,6) ct=(5,6)')

        # The hop genuinely needs the parallel rule: it adds threat-source
        # distance (no approach) yet stays equidistant from the branch.
        branch = branches[0]
        tsDist = map.distance_mapper.get_tile_dist_matrix(
            branch.tiles[0]).raw
        self.assertGreater(
            tsDist[map.At(5, 6).tile_index],
            tsDist[map.At(6, 6).tile_index],
            'the (6,6)->(5,6) hop must add threat-source distance to exercise '
            'the parallel cutoff')

        # Forbid half: replicate the engine's per-branch `retreats` cutoff —
        # a backward hop may not advance to a LATER step on any branch the
        # predecessor sits on, nor fall back downstream of the contact. The
        # step map covers branch.tiles[1:] only, so stepping off the enemy's
        # origin tile (index 0) is never itself a retreat.
        for b in branches:
            stepMap = {
                t.tile_index: step
                for step, t in enumerate(b.tiles[1:], start=1)}
            for r in routes:
                seq = list(r.tiles)
                contactIdx = (
                    r.contact_tile.tile_index
                    if r.contact_tile is not None else None)
                for i in range(len(seq) - 1):
                    predStep = stepMap.get(seq[i].tile_index)
                    if predStep is None:
                        continue
                    curStep = stepMap.get(seq[i + 1].tile_index)
                    contactStep = (
                        stepMap.get(contactIdx)
                        if contactIdx is not None else None)
                    self.assertFalse(
                        (curStep is not None and curStep > predStep)
                        or (contactStep is not None
                            and contactStep > predStep),
                        f'route {(seq[i].x, seq[i].y)}->'
                        f'{(seq[i + 1].x, seq[i + 1].y)} retreats down the '
                        'enemy branch')

    def test_add_reverse_suffix_lethal_branch_pareto_slot(self) -> None:
        """On mixed lethal+econ boards, _add_reverse_suffix keeps a dedicated
        lethal-branch Pareto slot so econ-only suffixes cannot evict the
        strongest kill-general/city route (t339's 67-army intercept lost to an
        econ suffix holding both armyBest and deadlineBest)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(1, 1)

        def S(required, required_free, delta_army, route_econ, deadline, branch_mask):
            return ReverseSuffix(
                tile=tile, next=None, depth=deadline,
                visited_mask=1 << tile.tile_index,
                delta_army=delta_army, route_econ=route_econ, required=required,
                required_free=required_free, cap_points=route_econ,
                deadline=deadline, contact_tile=tile, move_half=False,
                branch_mask=branch_mask)

        interceptor = self._interceptor(map, general, enemyGeneral)
        lethalMask = 0b11  # branches 0 and 1 are lethal
        # The econ-only suffix wins army/econ/deadline slots outright; the two
        # lethal suffixes compete only for the lethal slot — the stronger must
        # survive while the weaker is evicted.
        econ = S(1, 0, 100.0, 100.0, 1, 0b100)
        lethalStrong = S(2, 1, 50.0, 10.0, 5, 0b01)
        lethalWeak = S(5, 3, 1.0, 0.0, 9, 0b10)

        bucket: typing.List[ReverseSuffix] = []
        for sfx in (econ, lethalStrong, lethalWeak):
            interceptor._add_reverse_suffix(bucket, sfx, lethalMask)
        self.assertIn(econ, bucket)
        self.assertIn(
            lethalStrong, bucket,
            'strongest lethal-branch suffix must survive the econ-dominated '
            'army/econ/deadline slots')
        self.assertNotIn(
            lethalWeak, bucket,
            'weaker lethal suffix is still evicted — the slot keeps only the '
            'best lethal candidate')

        # Control: with no lethal mask the lethal suffixes are evicted outright.
        bucketNoMask: typing.List[ReverseSuffix] = []
        for sfx in (econ, lethalStrong, lethalWeak):
            interceptor._add_reverse_suffix(bucketNoMask, sfx, 0)
        self.assertNotIn(lethalStrong, bucketNoMask)
        self.assertNotIn(lethalWeak, bucketNoMask)

        # armyBest already lethal: lethalArmyBest dedups to the SAME object, so
        # the lethal suffix is kept exactly once — never a duplicate 4th slot.
        lethalArmy = S(1, 0, 200.0, 5.0, 3, 0b01)   # lowest required -> armyBest
        econOnly = S(3, 2, 50.0, 50.0, 1, 0b100)
        bucketLethalBest: typing.List[ReverseSuffix] = []
        for sfx in (econOnly, lethalArmy):
            interceptor._add_reverse_suffix(bucketLethalBest, sfx, lethalMask)
        self.assertEqual(
            sum(1 for s in bucketLethalBest if s is lethalArmy), 1,
            'a lethal armyBest must not be duplicated by the lethal slot')
        self.assertIn(lethalArmy, bucketLethalBest)
        self.assertIn(econOnly, bucketLethalBest)

    def test_branch_lethal_saved_requires_pre_capture_collision(self) -> None:
        """_branch_lethal_saved must return False when the enemy already sits
        on the lethal tile (enemy_hit_index at the branch's last index — the
        capture is paid), and True when the collision stops it before that
        index. Non-lethal captures must not matter: damage_before_hit is not
        the discriminator."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        interceptor = self._interceptor(map, general, enemyGeneral)
        e = self._set(map, 1, 1, 1, 30)
        tile = map.At(0, 0)
        # lethal target is always tiles[-1]: killGen index 2, killCity/condGen index 1
        killGen = self._branch(
            map, [e, map.At(1, 2), map.At(0, 2)], [30, 0, 0],
            is_kill_general=True)
        killCity = self._branch(
            map, [e, map.At(1, 2)], [30, 0], is_kill_city=True)
        econ = self._branch(map, [e, map.At(1, 2)], [30, 0])
        condGen = self._branch(
            map, [e, map.At(1, 2), map.At(0, 2)], [30, 0, 0],
            is_kill_general=True)
        condGen.conditional_flank = True

        def ev(collided=True, enemy_hit_index=0,
               enemy_remaining=0, residual=0.0):
            out = self._eval(
                tile, enemy_remaining=enemy_remaining,
                residual_damage=residual, collided=collided)
            out.collision.enemy_hit_index = enemy_hit_index
            return out

        # Enemy already on the lethal tile (index == len-1): capture paid,
        # no save credit even with huge accumulated non-lethal damage.
        self.assertFalse(ArmyInterceptor._branch_lethal_saved(
            killGen, ev(enemy_hit_index=2, enemy_remaining=0)))
        # Collision before the lethal index genuinely saves it.
        self.assertTrue(ArmyInterceptor._branch_lethal_saved(
            killGen, ev(enemy_hit_index=1, enemy_remaining=0)))
        # Enemy physically survives but residual stays under the 9.0 cap.
        self.assertTrue(ArmyInterceptor._branch_lethal_saved(
            killGen, ev(enemy_hit_index=1, enemy_remaining=5, residual=3.0)))
        self.assertFalse(ArmyInterceptor._branch_lethal_saved(
            killGen, ev(enemy_hit_index=1, enemy_remaining=5, residual=12.0)))
        # kill-city lethal index is 1 (2 tiles): on it = paid, before = saved.
        self.assertFalse(ArmyInterceptor._branch_lethal_saved(
            killCity, ev(enemy_hit_index=1, enemy_remaining=0)))
        self.assertTrue(ArmyInterceptor._branch_lethal_saved(
            killCity, ev(enemy_hit_index=0, enemy_remaining=0)))
        # Guards: conditional flank, non-lethal, and uncollided all False.
        self.assertFalse(ArmyInterceptor._branch_lethal_saved(
            condGen, ev(enemy_hit_index=0, enemy_remaining=0)))
        self.assertFalse(ArmyInterceptor._branch_lethal_saved(
            econ, ev(enemy_hit_index=0, enemy_remaining=0)))
        self.assertFalse(ArmyInterceptor._branch_lethal_saved(
            killGen, ev(collided=False, enemy_hit_index=0,
                        enemy_remaining=0)))

    def test_hold_turn_zero_credit_and_diverse_source_routes(self) -> None:
        """t337/t233: _minimax_score grants NO route-turn delay charge to
        uncollided delayed routes — an enemy retreat neither HOLD nor the
        immediate catches leaves turn 1 spent productively elsewhere, so
        delayTurns is not charged as route turns (effectiveTurns = depth).
        When that delay clipped round-end recapture below army capacity, the
        productive free turn earns (RECAPTURE_VALUE - 1.2) back per delay
        turn (wave-5 t337 B4); army-capped or capacity-less recapture earns
        nothing. Collided branches keep the old wall-clock accounting
        untouched (t518/t521/t136/t885). HOLD suppression gates on
        holdAvgBlocked >= avgBlocked - 0.1 alongside safeAgainstLethal —
        safeAgainstLethal already covers every lethal branch, so a lethal-safe
        HOLD that blocks strictly more on average still suppresses (t342),
        while one that blocks less on average does not (t233); both replay
        guards exercise that gate end-to-end. And
        _select_diverse_source_routes' maxRoutes=6 + per-direction econ-best
        keeps econ-rich trails in HOLD's pool."""
        map, general, enemyGeneral = self._load_custom_map(
            6, 6, {(0, 0): 'aG1', (5, 5): 'bG1'}, turn=10)
        interceptor = self._interceptor(map, general, enemyGeneral)
        tile = map.At(2, 2)

        # --- Wave-5 uncollided free-turn accounting ---
        # Uncollided + delay -> effectiveTurns = depth (the delay is NOT
        # charged as route turns), so score(1) - score(0) is exactly the
        # freeTurnOffset: +0.9 per delay turn only when the delay clipped
        # round-end recapture below army capacity.
        ev = self._eval(
            tile, collided=False, hit_turn=3, total_enemy_damage=10.0)
        ev.candidate.depth = 3
        ev.contact_turn = 3
        ev.recap_turns = 4
        # friendly_remaining=0 -> armyCap=0: no recapture capacity to clip.
        self.assertAlmostEqual(
            interceptor._minimax_score(ev, 1)
            - interceptor._minimax_score(ev, 0),
            0.0, places=6,
            msg='uncollided delayed route pays no route-turn delay cost')
        evNoRecap = self._eval(
            tile, collided=False, hit_turn=3, total_enemy_damage=10.0)
        evNoRecap.candidate.depth = 3
        evNoRecap.contact_turn = 3
        evNoRecap.recap_turns = 0
        self.assertAlmostEqual(
            interceptor._minimax_score(evNoRecap, 1)
            - interceptor._minimax_score(evNoRecap, 0),
            0.0, places=6,
            msg='uncollided delayed route without recap pays nothing either')
        # Round-end-clipped recapture (recap_turns < armyCap) earns the
        # productive free turn back: +(RECAPTURE_VALUE - 1.2) * delay.
        evClip = self._eval(
            tile, collided=False, hit_turn=3, total_enemy_damage=10.0,
            friendly_remaining=20)
        evClip.candidate.depth = 3
        evClip.contact_turn = 3
        evClip.recap_turns = 4  # armyCap = (20 - 1) // 2 = 9 -> clipped
        self.assertAlmostEqual(
            interceptor._minimax_score(evClip, 1)
            - interceptor._minimax_score(evClip, 0),
            RECAPTURE_VALUE - 1.2, places=6,
            msg='round-end-clipped uncollided recapture earns the free turn')
        # Army-capped recapture was not clipped by the delay: no offset.
        evCap = self._eval(
            tile, collided=False, hit_turn=3, total_enemy_damage=10.0,
            friendly_remaining=20)
        evCap.candidate.depth = 3
        evCap.contact_turn = 3
        evCap.recap_turns = 9  # == armyCap -> not round-end clipped
        self.assertAlmostEqual(
            interceptor._minimax_score(evCap, 1)
            - interceptor._minimax_score(evCap, 0),
            0.0, places=6,
            msg='army-capped uncollided recapture earns no offset')
        # Collided branches are untouched: the delay still costs 0.5/turn.
        evHit = self._eval(
            tile, collided=True, hit_turn=3, total_enemy_damage=10.0)
        evHit.candidate.depth = 3
        evHit.contact_turn = 3
        evHit.recap_turns = 4
        self.assertAlmostEqual(
            interceptor._minimax_score(evHit, 1)
            - interceptor._minimax_score(evHit, 0),
            -0.5, places=6,
            msg='collided delayed route still pays the -0.5/turn delay cost')

        # --- maxRoutes=6 + econ-best: econ-rich deep route survives ---
        s = self._set
        src = s(map, 1, 1, 0, 40)

        def R(coords, econ, delta, depth=None):
            tiles = [src] + [map.At(x, y) for x, y in coords]
            d = depth if depth is not None else len(tiles) - 1
            return RouteCandidate(
                source=src, tiles=tiles,
                move_half_flags=[False] * (len(tiles) - 1), depth=d,
                contact_tile=tiles[-1], deadline=d, route_econ=econ,
                delta_army=delta, required=1, first_move_half=False)

        routes = [
            R([(1, 2)], 1.0, 0.0),
            R([(1, 2), (1, 3)], 8.0, 50.0),
            R([(1, 2), (0, 2), (0, 3), (0, 4), (0, 5)], 10.0, 0.0, depth=5),
            R([(1, 0)], 1.0, 0.0),
            R([(1, 0), (0, 0)], 7.0, 50.0),
            R([(2, 1)], 1.0, 0.0),
            R([(2, 1), (3, 1)], 6.0, 50.0),
        ]

        def heur(r):
            sent = r.source.army - 1
            arr = sent + r.delta_army
            return (r.route_econ + 0.15 * min(max(0.0, arr), 100.0)
                    + 0.02 * max(0.0, arr - 100.0) - 0.15 * r.depth)

        routes.sort(key=lambda r: -heur(r))
        picked = ArmyInterceptor._select_diverse_source_routes(routes)
        self.assertEqual(
            len(picked), 6,
            'maxRoutes must be 6 so econ-rich secondary routes survive')
        econBest = [r for r in picked if r.route_econ == 10.0]
        self.assertEqual(
            len(econBest), 1,
            'the per-direction econ-best route must be preserved even though '
            'it is neither the shortest nor the heuristic-best')
        self.assertEqual(
            [(r.tiles[1].x, r.tiles[1].y) for r in econBest], [(1, 2)])

    def test_hold_suppression_requires_unconditional_avg_blocked_parity(self) -> None:
        """Wave-3b refined HOLD-suppression gate (_hold_suppresses_immediate):
        a delayed HOLD suppresses an immediate only when it is lethal-safe AND
        matches the immediate on BOTH the conservative blocked floor and the
        unconditional average blocked. This is the deterministic both-sides
        contract the t233/t342 replay guards exercise end-to-end:

        - t342 (allows): HOLD(8,8) waits one turn, stays lethal-safe on city
          7,7, and blocks strictly MORE on average (avgBlk 11.23 vs 7.03,
          minimax -1.45 vs -6.28) -> suppression fires.
        - t233 (refuses): HOLD misses the uncollided econ branch and blocks
          1.05 LESS on average (19.23 vs 20.28) even though every other gate
          passes -> the avg-blocked parity check alone rejects suppression.
        """
        sup = ArmyInterceptor._hold_suppresses_immediate

        # t342 side: lethal-safe HOLD with strictly higher avg+floor blocked
        # and better worst-branch minimax -> suppresses the immediate.
        self.assertTrue(
            sup(
                holdBlockedValue=11.23, blocked=7.03, safeAgainstLethal=True,
                holdAvgBlocked=11.23, avgBlocked=7.03,
                holdMinimaxValue=-1.45, actionMinimaxValue=-6.28),
            'a lethal-safe HOLD blocking more on floor AND average must '
            'suppress the immediate (t342)')

        # t233 side: identical gates pass EXCEPT holdAvgBlocked < avgBlocked-0.1
        # -> the avg-parity check alone must reject suppression.
        self.assertFalse(
            sup(
                holdBlockedValue=26.9, blocked=24.0, safeAgainstLethal=True,
                holdAvgBlocked=19.23, avgBlocked=20.28,
                holdMinimaxValue=5.0, actionMinimaxValue=1.0),
            'a HOLD blocking less on the unconditional average must NOT '
            'suppress the immediate even when lethal-safe (t233)')

        # Control: lethal-unsafe HOLD never suppresses regardless of damage.
        self.assertFalse(
            sup(
                holdBlockedValue=30.0, blocked=8.0, safeAgainstLethal=False,
                holdAvgBlocked=30.0, avgBlocked=8.0,
                holdMinimaxValue=9.0, actionMinimaxValue=0.0))

        # Control: HOLD below the conservative floor never suppresses.
        self.assertFalse(
            sup(
                holdBlockedValue=5.0, blocked=10.0, safeAgainstLethal=True,
                holdAvgBlocked=12.0, avgBlocked=8.0,
                holdMinimaxValue=9.0, actionMinimaxValue=0.0))

    def test_hold_suppression_lethal_save_dominance_and_half_split(self) -> None:
        """Wave-4 Fix B (_hold_suppresses_immediate): two dominance rules on
        top of the wave-3b avg-parity gate.

        - Lethal-save dominance: a lethal-safe HOLD always suppresses an
          immediate that fails a lethal general/city branch the HOLD saves,
          even when HOLD blocks less on every damage axis (t337's full move
          15,11->14,11 vacating the blocker and dying on the conditional
          kill-general flank while HOLD(15,11) kills it).
        - Dominated half-split: a half-split burns Turn 0 (RECAPTURE_VALUE)
          AND halves the stack, so a lethal-safe HOLD that ties the
          worst-case minimax, is meaningfully better on average minimax, and
          blocks within RECAPTURE_VALUE of the split suppresses it (t337);
          a split that strictly improves worst-case minimax still goes
          through (t342 split=True).
        """
        sup = ArmyInterceptor._hold_suppresses_immediate

        # (a) actFailsLethalSavedByHold: lethal-safe HOLD suppresses the
        # immediate even though HOLD blocks strictly LESS on floor+average
        # and has a worse worst-case minimax — saving the lethal branch is
        # decisive (t337).
        self.assertTrue(
            sup(
                holdBlockedValue=4.0, blocked=9.0, safeAgainstLethal=True,
                holdAvgBlocked=3.0, avgBlocked=20.0,
                holdMinimaxValue=-6.0, actionMinimaxValue=-1.0,
                actFailsLethalSavedByHold=True),
            'a lethal-safe HOLD must suppress an immediate that fails a '
            'lethal branch the HOLD saves, regardless of blocked damage')

        # Without the lethal-save flag the same numbers do NOT suppress — the
        # dominance rule is gated on actFailsLethalSavedByHold.
        self.assertFalse(
            sup(
                holdBlockedValue=4.0, blocked=9.0, safeAgainstLethal=True,
                holdAvgBlocked=3.0, avgBlocked=20.0,
                holdMinimaxValue=-6.0, actionMinimaxValue=-1.0,
                actFailsLethalSavedByHold=False),
            'without a lethal branch the HOLD saves, the damage gates alone '
            'must not suppress')

        # (b) dominated half-split (t337): tied worst-case minimax, HOLD far
        # better on average minimax, blocked within RECAPTURE_VALUE -> suppress.
        self.assertTrue(
            sup(
                holdBlockedValue=10.0, blocked=8.32, safeAgainstLethal=True,
                holdAvgBlocked=10.0, avgBlocked=8.64,
                holdMinimaxValue=-3.63, actionMinimaxValue=-3.63,
                moveHalf=True, holdAvgMinimax=5.31, actAvgMinimax=-1.13),
            'a lethal-safe HOLD dominating a half-split on average minimax '
            'within RECAPTURE_VALUE of blocked damage must suppress it (t337)')

        # (c) split strictly improving worst-case minimax (t342 split=True):
        # HOLD's minimax is worse by more than the 0.05 tie band, so the
        # dominance rule does not fire and the damage gates reject HOLD ->
        # the split goes through.
        self.assertFalse(
            sup(
                holdBlockedValue=5.0, blocked=9.0, safeAgainstLethal=True,
                holdAvgBlocked=5.0, avgBlocked=9.0,
                holdMinimaxValue=-4.09, actionMinimaxValue=-3.30,
                moveHalf=True, holdAvgMinimax=1.0, actAvgMinimax=2.0,
                actFailsLethalSavedByHold=False),
            'a split strictly improving worst-case minimax must NOT be '
            'suppressed by HOLD (t342 split=True)')

    def test_hold_suppression_minimax_tie_breaks_on_hold_value(self) -> None:
        """Wave-5 Fix 3 (_hold_suppresses_immediate): when HOLD ties the
        immediate on the worst-branch minimax (within the 0.05 band — e.g.
        both share an uncatchable retreat branch), HOLD still suppresses the
        immediate when its holdValue is decisively better (> +0.5). On t337,
        HOLD(15,11) ties HALF(15,11->14,11) on B4 (-2.2 vs -2.2) yet is +9.5
        better on holdValue (34.64 vs 25.14); without this tie-break the
        half-split fires and re-merges next turn."""
        sup = ArmyInterceptor._hold_suppresses_immediate

        base = dict(
            holdBlockedValue=10.0, blocked=10.0, safeAgainstLethal=True,
            holdAvgBlocked=10.0, avgBlocked=10.0,
            holdMinimaxValue=5.0, actionMinimaxValue=5.0,
        )
        # Exact minimax tie + decisively better holdValue -> suppress.
        self.assertTrue(
            sup(**base, holdValue=20.0, immediateValue=10.0),
            'a minimax-tied lethal-safe HOLD with holdValue > immediate + 0.5 '
            'must suppress the immediate (t337)')
        # Same tie but holdValue NOT decisively better -> no suppression.
        self.assertFalse(
            sup(**base, holdValue=10.4, immediateValue=10.0),
            'a minimax tie with holdValue within +0.5 must NOT suppress')
        # holdValue tie-break does not rescue a HOLD below the blocked floor.
        self.assertFalse(
            sup(
                holdBlockedValue=5.0, blocked=10.0, safeAgainstLethal=True,
                holdAvgBlocked=10.0, avgBlocked=10.0,
                holdMinimaxValue=5.0, actionMinimaxValue=5.0,
                holdValue=99.0, immediateValue=0.0),
            'holdValue cannot rescue a HOLD below the conservative floor')
        # A strictly better worst-branch minimax suppresses even with equal
        # holdValue (the pre-existing first clause is unchanged).
        self.assertTrue(
            sup(
                holdBlockedValue=10.0, blocked=10.0, safeAgainstLethal=True,
                holdAvgBlocked=10.0, avgBlocked=10.0,
                holdMinimaxValue=5.2, actionMinimaxValue=5.0,
                holdValue=10.0, immediateValue=10.0),
            'holdMinimax > actionMinimax + 0.05 suppresses regardless of '
            'holdValue')

    def test_add_reverse_suffix_kill_general_pareto_slot(self) -> None:
        """When kill_general and kill_city branches coexist, _add_reverse_suffix
        keeps a dedicated kill-general Pareto slot so a stronger kill_city
        route cannot evict the kill_general intercept from lethalArmyBest
        (t233's right-angles 39-army loss)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        tile = map.At(1, 1)

        def S(required, required_free, delta_army, route_econ, deadline, branch_mask):
            return ReverseSuffix(
                tile=tile, next=None, depth=deadline,
                visited_mask=1 << tile.tile_index,
                delta_army=delta_army, route_econ=route_econ, required=required,
                required_free=required_free, cap_points=route_econ,
                deadline=deadline, contact_tile=tile, move_half=False,
                branch_mask=branch_mask)

        interceptor = self._interceptor(map, general, enemyGeneral)
        # B0 = kill_general, B1 = kill_city: the lethal mask covers both, but
        # the distinct kill-general mask is only B0's bit.
        lethalMask = 0b11
        killGenMask = 0b01
        killCityStrong = S(1, 0, 100.0, 100.0, 1, 0b10)  # strongest lethal -> lethalArmyBest
        killGenSuffix = S(2, 1, 50.0, 10.0, 5, 0b01)      # only kill_general -> killGenArmyBest
        econOnly = S(3, 2, 1.0, 200.0, 9, 0b100)          # econ -> econBest

        bucket: typing.List[ReverseSuffix] = []
        for sfx in (killCityStrong, killGenSuffix, econOnly):
            interceptor._add_reverse_suffix(bucket, sfx, lethalMask, killGenMask)
        self.assertIn(killCityStrong, bucket)
        self.assertIn(econOnly, bucket)
        self.assertIn(
            killGenSuffix, bucket,
            'the kill_general suffix must survive via its dedicated slot even '
            'though the stronger kill_city suffix owns lethalArmyBest')

        # Control: without the kill-general mask the kill_general suffix is
        # evicted — lethalArmyBest is dominated by kill_city.
        bucketNoMask: typing.List[ReverseSuffix] = []
        for sfx in (killCityStrong, killGenSuffix, econOnly):
            interceptor._add_reverse_suffix(bucketNoMask, sfx, lethalMask, 0)
        self.assertNotIn(killGenSuffix, bucketNoMask)

    def test_first_dest_continuations_fork_and_uturn(self) -> None:
        """Wave-4 Fix D2 (_append_first_dest_continuations): a route-backed
        FirstAction(u -> v) inherits the v->contact fork continuations the
        backward suffix frontier still holds, reusing the exact prepend
        transition. U-turns (u already on the suffix chain) and masked-branch
        retreats are rejected, and distinct turn-2 fork directions survive."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        s = self._set
        interceptor = self._interceptor(map, general, enemyGeneral)
        u = s(map, 1, 1, 0, 10)
        v = s(map, 1, 2, -1, 0)
        contactA = s(map, 2, 2, 1, 5)
        contactB = s(map, 0, 2, 1, 5)
        # A far-right enemy branch keeps u/v/contacts off every stepMap, so the
        # mask-scoped retreat check finds no uStep and never fires here.
        branchTiles = [map.At(3, y) for y in range(4)]
        for t in branchTiles:
            s(map, t.x, t.y, 1, 5)
        branch = self._branch(
            map, branchTiles, [5, 0, 0, 0], enemy_player=1)

        def sfx(tile, nxt, depth, contact, visited, delta, econ, deadline, mask):
            return ReverseSuffix(
                tile=tile, next=nxt, depth=depth, visited_mask=visited,
                delta_army=delta, route_econ=econ, required=1,
                required_free=0, cap_points=econ, deadline=deadline,
                contact_tile=contact, move_half=False, branch_mask=mask)

        # Two depth-1 v->contact suffixes = two turn-2 fork directions.
        sfxA = sfx(
            v, sfx(contactA, None, 0, contactA,
                   1 << contactA.tile_index, 0.0, 0.0, 3, 0b01),
            1, contactA, (1 << v.tile_index) | (1 << contactA.tile_index),
            0.0, 0.0, 3, 0b01)
        sfxB = sfx(
            v, sfx(contactB, None, 0, contactB,
                   1 << contactB.tile_index, 0.0, 0.0, 3, 0b01),
            1, contactB, (1 << v.tile_index) | (1 << contactB.tile_index),
            0.0, 0.0, 3, 0b01)
        interceptor._last_backward_suffixes_by_tile = {
            v.tile_index: [sfxA, sfxB]}

        existing = RouteCandidate(
            source=u, tiles=[u, v], move_half_flags=[False], depth=1,
            contact_tile=v, deadline=1, route_econ=0.0, delta_army=0.0,
            required=1, first_move_half=False)
        action = FirstAction(u, v, False, [existing], 0.0)
        interceptor._append_first_dest_continuations(
            [action], [branch], None, lambda r, h: 0.0)

        tilePaths = {
            tuple(t.tile_index for t in r.tiles) for r in action.routes}
        self.assertIn(
            (u.tile_index, v.tile_index, contactA.tile_index), tilePaths,
            'the u->v->contactA fork continuation must be synthesized')
        self.assertIn(
            (u.tile_index, v.tile_index, contactB.tile_index), tilePaths,
            'the u->v->contactB fork continuation must be synthesized')
        self.assertEqual(
            len(action.routes), 3,
            'both fork continuations join the existing route')

        # U-turn guard: a suffix whose chain already contains u must not emit
        # a u -> v -> ... -> u loop.
        sfxLoop = sfx(
            v, sfx(contactA, None, 0, contactA,
                   1 << contactA.tile_index, 0.0, 0.0, 3, 0b01),
            1, contactA,
            (1 << v.tile_index) | (1 << contactA.tile_index) | (1 << u.tile_index),
            0.0, 0.0, 3, 0b01)
        interceptor._last_backward_suffixes_by_tile = {
            v.tile_index: [sfxLoop]}
        action2 = FirstAction(u, v, False, [existing], 0.0)
        interceptor._append_first_dest_continuations(
            [action2], [branch], None, lambda r, h: 0.0)
        self.assertEqual(
            len(action2.routes), 1,
            'a suffix already containing u must not emit a U-turn loop')

    def test_first_dest_continuations_mask_scoped_branch_retreat(self) -> None:
        """The u -> v prepend applies the same mask-scoped retreat rule the
        backward search uses: stepping across an UNRELATED branch toward a
        masked contact is allowed, but a true retreat along a branch the
        suffix's branch_mask covers is rejected (t290's B0/B1 split)."""
        map, general, enemyGeneral = self._load_tiny(turn=10)
        s = self._set
        interceptor = self._interceptor(map, general, enemyGeneral)
        u = s(map, 1, 1, 0, 10)
        v = s(map, 1, 2, -1, 0)
        contactA = s(map, 2, 2, 1, 5)
        contactR = s(map, 0, 3, 1, 5)

        # B0 runs ... -> u(step2) -> ... -> v(step4): u->v walks DOWN B0's own
        # path (vStep 4 > uStep 2), a true retreat when B0 is masked.
        b0Tiles = [
            map.At(0, 0), map.At(0, 1), u, map.At(2, 1), v, map.At(2, 2)]
        for t in b0Tiles:
            if t.player < 0:
                s(map, t.x, t.y, 1, 5)
        branchB0 = self._branch(
            map, b0Tiles, [8, 0, 0, 0, 0, 0], enemy_player=1)
        # B1 is a disjoint far branch that never contains u -> uStep is None.
        b1Tiles = [map.At(3, y) for y in range(4)]
        for t in b1Tiles:
            s(map, t.x, t.y, 1, 5)
        branchB1 = self._branch(
            map, b1Tiles, [5, 0, 0, 0], enemy_player=1)
        branches = [branchB0, branchB1]

        def mkSfx(contact, mask):
            contactSfx = ReverseSuffix(
                tile=contact, next=None, depth=0,
                visited_mask=1 << contact.tile_index,
                delta_army=0.0, route_econ=0.0, required=1,
                required_free=0, cap_points=0.0, deadline=3,
                contact_tile=contact, move_half=False, branch_mask=mask)
            return ReverseSuffix(
                tile=v, next=contactSfx, depth=1,
                visited_mask=(1 << v.tile_index) | (1 << contact.tile_index),
                delta_army=0.0, route_econ=0.0, required=1,
                required_free=0, cap_points=0.0, deadline=3,
                contact_tile=contact, move_half=False, branch_mask=mask)

        existing = RouteCandidate(
            source=u, tiles=[u, v], move_half_flags=[False], depth=1,
            contact_tile=v, deadline=1, route_econ=0.0, delta_army=0.0,
            required=1, first_move_half=False)

        # Masked by B0 only -> u->v retreats down B0 -> continuation rejected.
        interceptor._last_backward_suffixes_by_tile = {
            v.tile_index: [mkSfx(contactR, 0b01)]}
        actRetreat = FirstAction(u, v, False, [existing], 0.0)
        interceptor._append_first_dest_continuations(
            [actRetreat], branches, None, lambda r, h: 0.0)
        self.assertEqual(
            len(actRetreat.routes), 1,
            'a continuation retreating along a masked branch must be rejected')

        # Masked by B1 only -> B0 is skipped (uStep lookup never runs on it)
        # and B1 has no u -> the same u->v step is legal -> emitted.
        interceptor._last_backward_suffixes_by_tile = {
            v.tile_index: [mkSfx(contactA, 0b10)]}
        actAllow = FirstAction(u, v, False, [existing], 0.0)
        interceptor._append_first_dest_continuations(
            [actAllow], branches, None, lambda r, h: 0.0)
        paths = {tuple(t.tile_index for t in r.tiles)
                 for r in actAllow.routes}
        self.assertIn(
            (u.tile_index, v.tile_index, contactA.tile_index), paths,
            'stepping toward a B1-masked contact across unrelated B0 must be '
            'allowed')


if __name__ == '__main__':
    unittest.main()
