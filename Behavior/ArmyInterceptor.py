from __future__ import annotations

import math
import typing
from collections import deque

import logbook

import DebugHelper
from ArmyAnalyzer import ArmyAnalyzer
from BoardAnalyzer import BoardAnalyzer
from DangerAnalyzer import ThreatObj, ThreatType
from Interfaces.TilePlanInterface import PathMove
from Models import Move
from Path import Path
from Strategy import OpponentTracker
from ViewInfo import TargetStyle
from base.client.map import MapBase, Tile

from Behavior.ArmyInterceptionModels import (
    DEBUG_BYPASS_BAD_INTERCEPTIONS,
    GENERAL_CAP_VALUE,
    NEUTRAL_CAP_VALUE,
    OTHER_PARTY_CAP_VALUE,
    OWNED_CITY_CAP_VALUE_BONUS,
    RECAPTURE_VALUE,
    TARGET_CAP_VALUE,
    ArmyInterception,
    InterceptCollisionResult,
    InterceptPointTileInfo,
    InterceptionOptionInfo,
    MIN_BLOCK_RESERVE_ARMY,
    ThreatBlockInfo,
    ThreatValueInfo,
    get_contiguous_target_recapture_capacity,
)


class EnemyBranch(object):
    """One concrete forward-simulated enemy path branch from a threat source."""

    __slots__ = (
        'threat',
        'threat_value_info',
        'enemy_player',
        'tiles',
        'nodes',
        'enemy_army',
        'step_gain',
        'step_defense',
        'step_regen',
        'step_hostile',
        'damage_at_step',
        'cum_damage',
        'total_damage',
        'effective_turns',
        'damage_limit',
        'is_kill_general',
        'is_kill_city',
        'conditional_flank',
        'tile_index_set',
        'touch_or_adj_index_set',
    )

    def __init__(
            self,
            threat: ThreatObj,
            threat_value_info: ThreatValueInfo,
            enemy_player: int,
            tiles: typing.List[Tile],
            nodes: typing.List[PathMove],
            enemy_army: typing.List[int],
            step_gain: typing.List[float],
            step_defense: typing.List[int],
            step_regen: typing.List[int],
            step_hostile: typing.List[bool],
            damage_at_step: typing.List[float],
            cum_damage: typing.List[float],
            total_damage: float,
            effective_turns: int,
            damage_limit: int,
            is_kill_general: bool,
            is_kill_city: bool,
            conditional_flank: bool = False,
    ):
        self.threat: ThreatObj = threat
        self.threat_value_info: ThreatValueInfo = threat_value_info
        self.enemy_player: int = enemy_player
        self.tiles: typing.List[Tile] = tiles
        self.nodes: typing.List[PathMove] = nodes
        self.enemy_army: typing.List[int] = enemy_army
        self.step_gain: typing.List[float] = step_gain
        self.step_defense: typing.List[int] = step_defense
        self.step_regen: typing.List[int] = step_regen
        self.step_hostile: typing.List[bool] = step_hostile
        self.damage_at_step: typing.List[float] = damage_at_step
        self.cum_damage: typing.List[float] = cum_damage
        self.total_damage: float = total_damage
        self.effective_turns: int = effective_turns
        self.damage_limit: int = damage_limit
        self.is_kill_general: bool = is_kill_general
        self.is_kill_city: bool = is_kill_city
        # True only for synthesized opposite kill flanks that die in the
        # static sim solely because a friendly blocker currently sits on
        # them — vacating that blocker makes the flank lethal (t337).
        self.conditional_flank: bool = conditional_flank
        # O(1) membership for the collision sim's disjoint/adjacency fast
        # paths: the branch's own tiles, and every tile on or adjacent to
        # them (only a route ending there can walk the vacated enemy trail).
        self.tile_index_set: typing.FrozenSet[int] = frozenset(
            t.tile_index for t in tiles)
        touchOrAdj: typing.Set[int] = set(self.tile_index_set)
        for t in tiles:
            for m in t.movable:
                touchOrAdj.add(m.tile_index)
        self.touch_or_adj_index_set: typing.FrozenSet[int] = frozenset(touchOrAdj)


class ReverseSuffix(object):
    """Backward time-expanded suffix from a tile to a concrete enemy contact seed."""

    __slots__ = (
        'tile',
        'next',
        'depth',
        'visited_mask',
        'delta_army',
        'route_econ',
        'required',
        'required_free',
        'cap_points',
        'deadline',
        'contact_tile',
        'move_half',
        'branch_mask',
        'army_rank_key',
        'econ_rank_key',
        'deadline_rank_key',
    )

    def __init__(
            self,
            tile: Tile,
            next: ReverseSuffix | None,
            depth: int,
            visited_mask: int,
            delta_army: float,
            route_econ: float,
            required: int,
            required_free: int,
            cap_points: float,
            deadline: int,
            contact_tile: Tile,
            move_half: bool = False,
            branch_mask: int = 0,
    ):
        self.tile: Tile = tile
        self.next: ReverseSuffix | None = next
        self.depth: int = depth
        self.visited_mask: int = visited_mask
        self.delta_army: float = delta_army
        self.route_econ: float = route_econ
        self.required: int = required
        self.required_free: int = required_free
        self.cap_points: float = cap_points
        self.deadline: int = deadline
        self.contact_tile: Tile = contact_tile
        self.move_half: bool = move_half
        self.branch_mask: int = branch_mask
        self.army_rank_key: typing.Tuple[int, int, float, float] = (
            required,
            required_free,
            -delta_army,
            -route_econ,
        )
        self.econ_rank_key: typing.Tuple[float, int, float] = (
            -(route_econ + 0.05 * delta_army),
            required,
            -delta_army,
        )
        self.deadline_rank_key: typing.Tuple[int, int, float, float] = (
            deadline,
            required,
            -delta_army,
            -route_econ,
        )


class RouteCandidate(object):
    """A concrete friendly route emitted by the backward search."""

    __slots__ = (
        'source',
        'tiles',
        'move_half_flags',
        'depth',
        'contact_tile',
        'deadline',
        'route_econ',
        'delta_army',
        'required',
        'first_move_half',
    )

    def __init__(
            self,
            source: Tile,
            tiles: typing.List[Tile],
            move_half_flags: typing.List[bool],
            depth: int,
            contact_tile: Tile,
            deadline: int,
            route_econ: float,
            delta_army: float,
            required: int,
            first_move_half: bool = False,
    ):
        self.source: Tile = source
        self.tiles: typing.List[Tile] = tiles
        self.move_half_flags: typing.List[bool] = move_half_flags
        self.depth: int = depth
        self.contact_tile: Tile = contact_tile
        self.deadline: int = deadline
        self.route_econ: float = route_econ
        self.delta_army: float = delta_army
        self.required: int = required
        self.first_move_half: bool = first_move_half


class BranchCollisionResult(object):
    """Exact concrete-branch collision outcome used by scoring and BotDefense."""

    __slots__ = (
        'collided',
        'hit_turn',
        'enemy_hit_index',
        'enemy_resume_index',
        'friendly_hit_index',
        'friendly_army_at_intercept',
        'enemy_physical_army_at_intercept',
        'friendly_remaining',
        'enemy_remaining',
        'route_econ',
        'blocked_damage',
        'residual_damage',
        'damage_before_hit',
        'enemy_trail_tiles',
        'contact_tile',
    )

    def __init__(self):
        self.collided: bool = False
        self.hit_turn: int = 1000
        self.enemy_hit_index: int = -1
        self.enemy_resume_index: int = -1
        self.friendly_hit_index: int = -1
        self.friendly_army_at_intercept: int = 0
        self.enemy_physical_army_at_intercept: int = 0
        self.friendly_remaining: int = 0
        self.enemy_remaining: int = 0
        self.route_econ: float = 0.0
        self.blocked_damage: float = 0.0
        self.residual_damage: float = 0.0
        self.damage_before_hit: float = 0.0
        self.enemy_trail_tiles: int = 0
        self.contact_tile: Tile | None = None


class ActionBranchEval(object):
    """One first-action evaluation against one enemy branch."""

    __slots__ = (
        'collision',
        'candidate',
        'payoff',
        'recap_turns',
        'contact_turn',
        'route_econ',
        'residual_damage',
        'total_enemy_damage',
        'blocked_damage',
        'friendly_remaining',
        'enemy_remaining',
        'base_len',
    )

    def __init__(
            self,
            collision: BranchCollisionResult,
            candidate: RouteCandidate,
            payoff: float,
            recap_turns: int,
            contact_turn: int,
            route_econ: float,
            residual_damage: float,
            total_enemy_damage: float,
            blocked_damage: float,
            friendly_remaining: int,
            enemy_remaining: int,
            base_len: int,
    ):
        self.collision: BranchCollisionResult = collision
        self.candidate: RouteCandidate = candidate
        self.payoff: float = payoff
        self.recap_turns: int = recap_turns
        self.contact_turn: int = contact_turn
        self.route_econ: float = route_econ
        self.residual_damage: float = residual_damage
        self.total_enemy_damage: float = total_enemy_damage
        self.blocked_damage: float = blocked_damage
        self.friendly_remaining: int = friendly_remaining
        self.enemy_remaining: int = enemy_remaining
        self.base_len: int = base_len


class FirstAction(object):
    """A grouped first move/split action scored by the 1-ply minimax."""

    __slots__ = (
        'source',
        'first_dest',
        'move_half',
        'routes',
        'heuristic',
    )

    def __init__(self, source: Tile, first_dest: Tile, move_half: bool, routes: typing.List[RouteCandidate], heuristic: float):
        self.source: Tile = source
        self.first_dest: Tile = first_dest
        self.move_half: bool = move_half
        self.routes: typing.List[RouteCandidate] = routes
        self.heuristic: float = heuristic


def _route_key(route: RouteCandidate) -> typing.Tuple[typing.Tuple[int, ...], bool]:
    """Deterministic identity for a route's tile path + first-move-half flag.

    id()-based dedup made _build_first_actions / _select_diverse_source_routes
    output vary run-to-run (object addresses differ per allocation order), so
    emitted intercept options — and thus replay outcomes — were nondeterministic.
    """
    return (tuple(t.tile_index for t in route.tiles), route.first_move_half)


def _action_key(action: FirstAction) -> typing.Tuple[int, int, bool]:
    """Deterministic identity for a first action's source/dest/half triple."""
    return (action.source.tile_index, action.first_dest.tile_index, action.move_half)


class ArmyInterceptor(object):
    __slots__ = (
        'map',
        'board_analysis',
        'log_debug',
        'log_eval_debug',
        'use_v2_interception',
        'view_info',
        '_collision_memo',
        '_recap_capacity_memo',
        '_last_backward_suffixes_by_tile',
    )

    def __init__(
        self,
        map: MapBase,
        boardAnalysis: BoardAnalyzer,
        useDebugLogging: bool = False,
        viewInfo: typing.Any | None = None,
        useV2Interception: bool = True,
    ):
        self.map: MapBase = map
        self.board_analysis: BoardAnalyzer = boardAnalysis
        self.log_debug: bool = useDebugLogging
        self.log_eval_debug: bool = useDebugLogging and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE
        self.use_v2_interception: bool = useV2Interception
        self.view_info = viewInfo
        self._collision_memo: typing.Dict[typing.Tuple, BranchCollisionResult] = {}
        self._recap_capacity_memo: typing.Dict[typing.Tuple, int] = {}
        self._last_backward_suffixes_by_tile: typing.Dict[int, typing.List[ReverseSuffix]] = {}

    def get_interception_plan(
        self,
        threats: typing.List[ThreatObj],
        turnsLeftInCycle: int,
        otherThreatsBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None = None,
        opponentTracker: OpponentTracker = None,
        contestableEnemyCities: typing.Iterable[Tile] | None = None,
        excludedSourceTiles: frozenset[Tile] = frozenset(),
    ) -> ArmyInterception | None:
        """Build the unified concrete-branch interception plan for one threat source."""
        threatValues, ignoredThreats = self._prune_threats_to_valuable_threat_info(threats, turnsLeftInCycle)
        if len(threatValues) == 0:
            return None

        interception = ArmyInterception(threatValues, ignoredThreats)
        interception.excluded_source_tiles = excludedSourceTiles
        interception.base_threat_army = self._get_threats_army_amount(interception.threats)
        interception.distance_from_threat_to_contestable_en_city = self._get_distance_from_threat_to_contestable_enemy_city(
            interception,
            contestableEnemyCities,
        )
        interception.intercept_options = self._get_intercept_plan_options(
            interception,
            turnsLeftInCycle,
            opponentTracker,
            otherThreatsBlockingTiles,
        )
        return interception

    def _prune_threats_to_valuable_threat_info(self, threats: typing.List[ThreatObj], turnsLeftInCycle: int) -> typing.Tuple[typing.List[ThreatValueInfo], typing.List[ThreatObj]]:
        """Returns threatsToConsider, threatsIgnored using the legacy value pruning."""
        if len(threats) == 0:
            raise AssertionError('Threat list was empty.')

        outThreats = []
        ignoredThreats: typing.List[ThreatObj] = []
        threatTile = threats[0].path.start.tile
        countCity = 0
        countGen = 0
        countExpansion = 0
        for threat in threats:
            if threat.path.length <= 0:
                ignoredThreats.append(threat)
                continue
            if threat.path.start.tile.lastMovedTurn < self.map.turn - 2:
                if not (threat.path.start.tile.visible
                        and threat.threatType == ThreatType.Kill
                        and threat.threatValue > 0
                        and threat.path.tail.tile.isGeneral):
                    ignoredThreats.append(threat)
                    continue
            if threat.path.tail.tile.isGeneral:
                countGen += 1
                if countGen > 2:
                    ignoredThreats.append(threat)
                    continue
            elif threat.path.tail.tile.isCity:
                countCity += 1
                if countCity > 2:
                    ignoredThreats.append(threat)
                    continue
            else:
                countExpansion += 1
                if countExpansion > 6:
                    ignoredThreats.append(threat)
                    continue
            if threat.path.start.tile != threatTile:
                raise AssertionError(f'Can only get an interception plan for threats from one tile at a time. {str(threat.path.start.tile)} vs {str(threatTile)}')
            outThreats.append(threat)

        if len(outThreats) == 0:
            return [], ignoredThreats
        threatValues = self._determine_threat_values(outThreats, turnsLeftInCycle)
        maxLen = 0
        maxBalancedThreat = None
        maxBalancedThreatHeur = -10
        for threat in threatValues:
            maxLen = max(threat.turns_used_by_enemy, maxLen)
            heurVal = threat.econ_value_per_turn - (threat.econ_value_per_turn / (threat.turns_used_by_enemy + 1))
            if heurVal > maxBalancedThreatHeur:
                maxBalancedThreat = threat
                maxBalancedThreatHeur = heurVal
        # Medium-length credible threats (t273's 7t 103a dodge) survive; only
        # paths far longer than a third of the longest branch are noise.
        lenCutoffIfNotCompliant = max(2, min(max(2, turnsLeftInCycle - 2), maxLen // 3))
        # Credible-dodge econ ceiling comes from non-lethal econ threats that
        # are themselves length-compliant: a short high-v/t path the length
        # filter would delete anyway must not inflate the cutoff and rescue
        # medium threats (t273). Kill branches carry GENERAL_CAP_VALUE and
        # would pin the cutoff high, deleting every dodge that steps over even
        # one tile (t240/t337/t339/t518/t289). Falls back to all econ threats
        # when none are length-compliant.
        econThreats = [
            threat for threat in threatValues
            if (threat.threat.threatType == ThreatType.Econ
                and not threat.threat.path.tail.tile.isGeneral
                and not threat.threat.path.tail.tile.isCity)
        ]
        compliantEcon = [
            threat for threat in econThreats
            if threat.turns_used_by_enemy >= lenCutoffIfNotCompliant
        ]
        maxEconVt = max(
            (threat.econ_value_per_turn for threat in (compliantEcon or econThreats)),
            default=0.0,
        )
        econVtCutoff = min(0.85, maxEconVt * 0.45)
        finalThreats = []
        for threat in threatValues:
            if not threat.threat.path.tail.tile.isGeneral and not threat.threat.path.tail.tile.isCity and threat.turns_used_by_enemy < lenCutoffIfNotCompliant:
                ignoredThreats.append(threat.threat)
                continue
            if not threat.threat.path.tail.tile.isGeneral and not threat.threat.path.tail.tile.isCity and threat.econ_value_per_turn <= econVtCutoff:
                ignoredThreats.append(threat.threat)
                continue
            finalThreats.append(threat)
        if len(finalThreats) == 0 and maxBalancedThreat is not None:
            finalThreats.append(maxBalancedThreat)
            if maxBalancedThreat.threat in ignoredThreats:
                ignoredThreats.remove(maxBalancedThreat.threat)
        return finalThreats, ignoredThreats

    def _determine_threat_values(self, threats: typing.List[ThreatObj], turnsLeftInCycle: int) -> typing.List[ThreatValueInfo]:
        """Compute threat economic values without building ArmyAnalyzer objects."""
        threatValues: typing.List[ThreatValueInfo] = []
        for threat in threats:
            enPlayer = threat.threatPlayer
            frPlayer = self.map.player_index
            valWithRecaptures, turnsWithRecap, recapTurns, rawNoRecaptures = self._get_path_econ_values_for_player(
                threat.path,
                enPlayer,
                frPlayer,
                turnsLeftInCycle,
            )
            threatLen = turnsWithRecap - recapTurns
            isKillThreat = threat.threatType == ThreatType.Kill and threat.threatValue > 0
            if threat.path.tail.tile.isGeneral and not isKillThreat:
                valWithRecaptures -= GENERAL_CAP_VALUE
            threatInfo = ThreatValueInfo(
                threat,
                rawNoRecaptures,
                threatLen,
                threat.path.get_positive_subsegment(enPlayer, self.map.team_ids_by_player_index).tileSet,
            )
            threatValues.append(threatInfo)
        return threatValues

    def _get_path_econ_values_for_player(
            self,
            interceptionPath: Path,
            searchingPlayer: int,
            targetPlayer: int,
            turnsLeftInCycle: int,
            friendlyRemainingArmy: int | None = None,
            includeRecaptureEffectiveStartDist: int = -1
    ) -> typing.Tuple[float, int, int, float]:
        """Returns (valWithRecaptures, turnsUsedWithRecaps, recaps, rawValNoRecaptures)."""
        val = 0
        cityCaps = 0
        genCaps = 0
        curTurn = self.map.turn
        cycleEnd = self.map.turn + turnsLeftInCycle
        armyLeft = 0
        pathNode = interceptionPath.start
        cityHoldTurns = 0
        while pathNode is not None:
            tile = pathNode.tile
            if armyLeft <= 0 and curTurn > self.map.turn:
                curTurn += 1
                break
            if not self.map.is_tile_on_team_with(tile, searchingPlayer):
                armyLeft -= tile.army
                if armyLeft > 0:
                    isTarget = self.map.is_tile_on_team_with(tile, targetPlayer)
                    if tile.isGeneral:
                        genCaps += 1
                        if isTarget:
                            val += GENERAL_CAP_VALUE
                    if tile.isCity:
                        cityHoldTurns += cycleEnd - curTurn
                        if isTarget:
                            val += OWNED_CITY_CAP_VALUE_BONUS
                            cityHoldTurns += cycleEnd - curTurn
                    if isTarget:
                        val += TARGET_CAP_VALUE
                    elif tile.player >= 0:
                        val += OTHER_PARTY_CAP_VALUE
                    else:
                        val += NEUTRAL_CAP_VALUE
            else:
                armyLeft += tile.army
                if pathNode.move_half:
                    curTurn += 1
            armyLeft -= 1
            curTurn += 1
            if (curTurn & 1) == 0:
                val += cityCaps
            pathNode = pathNode.next
            if curTurn > cycleEnd:
                break
        curTurn -= 1
        if friendlyRemainingArmy is not None:
            armyLeft = friendlyRemainingArmy
        rawValNoRecaptures = val
        valWithRecaptures = val
        recaps = 0
        if cycleEnd > curTurn and armyLeft > 0:
            left = cycleEnd - curTurn
            valWithRecaptures += cityHoldTurns // 2
            if includeRecaptureEffectiveStartDist >= 0:
                left -= includeRecaptureEffectiveStartDist
                curTurn += includeRecaptureEffectiveStartDist
                armyLimitedRecaps = max(0, min(left, armyLeft // 2))
                contiguousRecapCap = get_contiguous_target_recapture_capacity(
                    self.map,
                    interceptionPath.tileList,
                    targetPlayer,
                    armyLimitedRecaps)
                recaps = min(armyLimitedRecaps, contiguousRecapCap)
                curTurn += recaps
                valWithRecaptures += recaps * RECAPTURE_VALUE
        turnsUsedWithRecaps = curTurn - self.map.turn
        return valWithRecaptures, turnsUsedWithRecaps, recaps, rawValNoRecaptures

    def _get_distance_from_threat_to_contestable_enemy_city(
            self,
            interception: ArmyInterception,
            contestableEnemyCities: typing.Iterable[Tile] | None,
    ) -> int:
        """Distance from the best threat source to the nearest contestable enemy city."""
        if contestableEnemyCities is None:
            return -1
        closestDist = 100000
        threatTile = interception.best_enemy_threat.threat.path.start.tile
        for city in contestableEnemyCities:
            if city is None or not city.isCity:
                continue
            if not self.map.is_tile_on_team_with(city, interception.best_enemy_threat.threat.threatPlayer):
                continue
            dist = self.map.distance_mapper.get_distance_between(threatTile, city)
            if dist is None or dist < 0:
                continue
            closestDist = min(closestDist, dist)
        if closestDist == 100000:
            return -1
        return closestDist

    def _get_threats_army_amount(self, threats: typing.List[ThreatObj]) -> int:
        """Legacy maximum projected threat army used for compatibility fields."""
        maxAmount = 0
        for threat in threats:
            curAmount = 0
            curTurn = self.map.turn + 1
            curOffset = 1
            for tile in threat.path.tileList:
                if self.map.is_tile_on_team_with(tile, threat.threatPlayer):
                    curAmount += tile.army - curOffset
                else:
                    if tile.army < threat.threatValue // 5:
                        curAmount -= tile.army + curOffset
                if curTurn % 50 == 0:
                    curOffset += 1
                curTurn += 1
            maxAmount = max(maxAmount, curAmount)
        return maxAmount

    def _get_max_interception_search_depth(self, threats: typing.List[ThreatObj]) -> int:
        """Legacy depth heuristic retained for compatibility unit tests."""
        maxThreatLen = 0
        minLen = 0
        for threat in threats:
            maxThreatLen = max(threat.turns, maxThreatLen)
            if threat.path.tail.tile.isGeneral or threat.path.tail.tile.isCity:
                minLen = max(minLen, threat.turns)
        lengthToCheck = int(maxThreatLen * 2 / 3) + 1
        return max(lengthToCheck, minLen)

    def ensure_threat_army_analysis(self, threat: ThreatObj) -> bool:
        """Build the legacy ArmyAnalyzer for callers that still require it."""
        if threat.path.value == 0:
            threat.path.calculate_value(threat.threatPlayer, self.map.team_ids_by_player_index)
        if threat.armyAnalysis is None:
            threat.armyAnalysis = ArmyAnalyzer.build_from_path(
                self.map,
                threat.path,
                bypassRetraverse=threat.threatType == ThreatType.Econ,
                maxDist=max(int(6 + threat.turns / 2), self.map.get_distance_between(threat.path.start.tile, threat.path.tail.tile)),
            )
            return True
        return False

    def _is_intercept_from_threatened_friendly_city(self, interception: ArmyInterception, path: Path) -> bool:
        """Whether the path starts on a friendly city targeted by a strong threat."""
        startTile = path.start.tile
        if not startTile.isCity or not self.map.is_tile_friendly(startTile):
            return False
        for threat in interception.threats:
            if threat.path.tail.tile == startTile and threat.threatValue > threat.turns // 2:
                return True
        return False

    def _route_tile_value(self, tile: Tile, targetPlayer: int) -> float:
        """Economic capture value of arriving on a tile during a friendly route."""
        if tile.isObstacle or (tile.isCity and tile.isNeutral):
            return 0.0
        if self.map.is_tile_friendly(tile):
            return 0.0
        if self.map.is_tile_on_team_with(tile, targetPlayer):
            val = TARGET_CAP_VALUE
            if tile.isCity:
                val += OWNED_CITY_CAP_VALUE_BONUS
            if tile.isGeneral:
                val += GENERAL_CAP_VALUE
            return val
        if tile.player >= 0:
            return OTHER_PARTY_CAP_VALUE
        return NEUTRAL_CAP_VALUE

    def _enemy_capture_value(self, tile: Tile, enemyPlayer: int, isKillGeneral: bool) -> float:
        """Damage value when the enemy branch captures a tile."""
        if self.map.is_tile_friendly(tile):
            val = TARGET_CAP_VALUE
            if tile.isCity:
                val += OWNED_CITY_CAP_VALUE_BONUS
            if tile.isGeneral and isKillGeneral:
                val += GENERAL_CAP_VALUE
            return val
        if tile.player < 0:
            return NEUTRAL_CAP_VALUE
        if self.map.is_tile_on_team_with(tile, enemyPlayer):
            return 0.0
        return OTHER_PARTY_CAP_VALUE

    def _path_nodes(self, path: Path) -> typing.List[PathMove]:
        """Return the linked PathMove nodes for a Path."""
        nodes: typing.List[PathMove] = []
        node = path.start
        while node is not None:
            nodes.append(node)
            node = node.next
        return nodes

    def _simulate_enemy_branch(
            self,
            threat: ThreatObj,
            threatInfo: ThreatValueInfo,
            turnsLeftInCycle: int,
    ) -> EnemyBranch:
        """Forward-simulate one threat path with concrete generals.io move/regen physics."""
        tiles = threat.path.tileList
        nodes = self._path_nodes(threat.path)
        enemyPlayer = threat.threatPlayer
        n = len(tiles)
        enemyArmy: typing.List[int] = [max(0, tiles[0].army)]
        stepGain = [0.0] * n
        stepDefense = [-1] * n
        stepRegen = [0] * n
        stepHostile = [False] * n
        damageAt = [0.0] * n
        cumDamage = [0.0] * n
        army = enemyArmy[0]
        alive = army > 1
        cum = 0.0
        isKillGeneral = tiles[-1].isGeneral and self.map.is_tile_friendly(tiles[-1]) and threat.threatType == ThreatType.Kill and threat.threatValue > 0
        isKillCity = tiles[-1].isCity and not tiles[-1].isGeneral and self.map.is_tile_friendly(tiles[-1]) and threat.threatType == ThreatType.Kill and threat.threatValue > 0
        for i in range(1, n):
            dest = tiles[i]
            curTurn = self.map.turn + i
            moveHalf = nodes[i - 1].move_half if i - 1 < len(nodes) else False
            if not alive or army <= 1:
                enemyArmy.append(0)
                cumDamage[i] = cum
                continue
            sent = army // 2 if moveHalf else army - 1
            if sent <= 0:
                alive = False
                enemyArmy.append(0)
                cumDamage[i] = cum
                continue
            sameTeam = dest.player >= 0 and self.map.is_tile_on_team_with(dest, enemyPlayer)
            captured = False
            if sameTeam:
                newArmy = sent + dest.army
                stepGain[i] = float(dest.army)
                stepDefense[i] = -1
                stepHostile[i] = False
            else:
                defense = dest.army
                stepDefense[i] = defense
                stepGain[i] = 0.0
                stepHostile[i] = True
                if sent > defense:
                    newArmy = sent - defense
                    captured = True
                else:
                    newArmy = 0
                    alive = False
            ownsDest = sameTeam or captured
            regen = 0
            if ownsDest:
                if curTurn % 50 == 0:
                    regen += 1
                if curTurn % 2 == 0 and (dest.isCity or dest.isGeneral):
                    regen += 1
            newArmy += regen
            stepRegen[i] = regen
            # damage_at_step records the capture value on EVERY hostile step,
            # captured or not: conditional-flank checks and downstream combat
            # reads only consume it where the enemy actually captures, but a
            # would-be capture (sent <= defense) still needs its price on
            # record for vacate-the-blocker evaluation (t337).
            if stepHostile[i]:
                damageAt[i] = self._enemy_capture_value(dest, enemyPlayer, isKillGeneral)
            if captured:
                cum += damageAt[i]
            cumDamage[i] = cum
            army = newArmy
            enemyArmy.append(army)
            if army <= 0:
                alive = False
        if isKillGeneral and enemyArmy[-1] <= 0 and threat.threatValue <= 0:
            isKillGeneral = False
        damageLimit = turnsLeftInCycle
        if isKillGeneral or isKillCity:
            damageLimit = max(damageLimit, n - 1)
        damageLimit = max(0, min(n - 1, damageLimit))
        totalDamage = cumDamage[damageLimit] if n > 0 else 0.0
        effectiveTurns = min(n - 1, max(1, threat.turns))
        return EnemyBranch(
            threat=threat,
            threat_value_info=threatInfo,
            enemy_player=enemyPlayer,
            tiles=tiles,
            nodes=nodes,
            enemy_army=enemyArmy,
            step_gain=stepGain,
            step_defense=stepDefense,
            step_regen=stepRegen,
            step_hostile=stepHostile,
            damage_at_step=damageAt,
            cum_damage=cumDamage,
            total_damage=totalDamage,
            effective_turns=effectiveTurns,
            damage_limit=damageLimit,
            is_kill_general=isKillGeneral,
            is_kill_city=isKillCity,
        )

    def _build_enemy_branches(
            self,
            threatValues: typing.List[ThreatValueInfo],
            turnsLeftInCycle: int,
    ) -> typing.List[EnemyBranch]:
        """Build the credible enemy branch fan for one threat source."""
        candidates: typing.List[EnemyBranch] = []
        seenPaths: typing.Dict[typing.Tuple[int, ...], EnemyBranch] = {}
        for threatInfo in threatValues:
            threat = threatInfo.threat
            pathTiles = threat.path.tileList
            if len(pathTiles) <= 1:
                continue
            source = pathTiles[0]
            if source.lastMovedTurn < self.map.turn - 2:
                visibleLethalGeneral = (
                    source.visible
                    and threat.threatType == ThreatType.Kill
                    and threat.threatValue > 0
                    and threat.path.tail.tile.isGeneral
                )
                if not visibleLethalGeneral:
                    continue
            branch = self._simulate_enemy_branch(threat, threatInfo, turnsLeftInCycle)
            key = tuple(tile.tile_index for tile in branch.tiles)
            existing = seenPaths.get(key)
            if existing is None or (branch.total_damage, branch.effective_turns) > (existing.total_damage, existing.effective_turns):
                seenPaths[key] = branch
        branches = list(seenPaths.values())
        killBranches = [b for b in branches if b.is_kill_general or b.is_kill_city]
        econBranches = [b for b in branches if not (b.is_kill_general or b.is_kill_city)]
        keptEcon: typing.List[EnemyBranch] = []
        if econBranches:
            bestVt = max(b.threat_value_info.econ_value_per_turn for b in econBranches)
            viable = [
                b for b in econBranches
                if b.threat_value_info.econ_value_per_turn >= bestVt * 0.50 and b.total_damage > 0
            ]
            if not viable:
                viable = [max(econBranches, key=lambda b: (b.threat_value_info.econ_value_per_turn, b.total_damage))]
            # First pass keeps the best branch per distinct first step (up to
            # 5) so multi-direction enemy dodges stay covered; the second
            # pass backfills remaining slots in the same order. 5 keeps
            # branch counts tight for t708/t1142 while preserving dodges.
            firstSteps: typing.Set[int] = set()
            remaining: typing.List[EnemyBranch] = []
            for branch in sorted(viable, key=lambda b: (-b.threat_value_info.econ_value_per_turn, b.tiles[1].tile_index if len(b.tiles) > 1 else -1)):
                firstIndex = branch.tiles[1].tile_index if len(branch.tiles) > 1 else -1
                if firstIndex not in firstSteps and len(keptEcon) < 5:
                    firstSteps.add(firstIndex)
                    keptEcon.append(branch)
                else:
                    remaining.append(branch)
            for branch in remaining:
                if len(keptEcon) >= 5:
                    break
                keptEcon.append(branch)
        alternateFlanks = self._build_alternate_kill_flanks(
            killBranches, set(seenPaths.keys()), turnsLeftInCycle)
        out = killBranches + alternateFlanks + keptEcon
        if len(out) == 0 and len(branches) > 0:
            out = [max(branches, key=lambda b: (b.threat_value_info.econ_value_per_turn, b.total_damage))]
        return out

    def _find_alternate_flank_path(
            self,
            branch: EnemyBranch,
            avoidIndices: typing.Set[int],
            maxMoves: int,
            baseTileIds: typing.Set[int],
            avoidFriendlyBlockers: bool = False,
    ) -> typing.List[Tile] | None:
        """Bounded BFS for an enemy path to the branch endpoint avoiding tiles."""
        start = branch.tiles[0]
        goal = branch.tiles[-1]
        startIndex = start.tile_index
        goalIndex = goal.tile_index
        if startIndex in avoidIndices or goalIndex in avoidIndices:
            return None
        parent: typing.Dict[int, int] = {}
        visited: typing.Set[int] = {startIndex}
        frontier: typing.List[Tile] = [start]
        for _step in range(maxMoves):
            nextFrontier: typing.List[Tile] = []
            for cur in frontier:
                for nxt in cur.movableNoObstacles:
                    if nxt.isCity and nxt.isNeutral:
                        continue
                    nxtIndex = nxt.tile_index
                    if nxtIndex in avoidIndices or nxtIndex in visited:
                        continue
                    if (nxt.army > 3
                            and nxtIndex not in baseTileIds
                            and self.map.is_tile_enemy(nxt)):
                        # A flank detour must never absorb a large sibling
                        # enemy stack — the unweighted BFS walked over the
                        # 131-army stack on t588 and minted an ear=131 phantom.
                        continue
                    if (avoidFriendlyBlockers
                            and nxtIndex != goalIndex
                            and self.map.is_tile_friendly(nxt)
                            and not nxt.isGeneral
                            and not nxt.isCity
                            and nxt.army >= 4):
                        # Prefer a real unblocked opposite kill flank over a
                        # detour that only "works" because it walks through our
                        # own blocking stack (t233's 2,10 conditional mint).
                        continue
                    visited.add(nxtIndex)
                    parent[nxtIndex] = cur.tile_index
                    if nxtIndex == goalIndex:
                        flankTiles = [nxt]
                        while flankTiles[-1].tile_index != startIndex:
                            flankTiles.append(self.map.tiles_by_index[parent[flankTiles[-1].tile_index]])
                        flankTiles.reverse()
                        return flankTiles
                    nextFrontier.append(nxt)
            frontier = nextFrontier
            if not frontier:
                break
        return None

    def _build_alternate_kill_flanks(
            self,
            killBranches: typing.List[EnemyBranch],
            existingKeys: typing.Set[typing.Tuple[int, ...]],
            turnsLeftInCycle: int,
    ) -> typing.List[EnemyBranch]:
        """Synthesize the opposite-flank shortest kill path per lethal branch.

        DangerAnalyzer emits a single shortest path per kill threat, so
        intercepting one flank of the 2D shortest-path rectangle falsely
        certifies safety while the enemy walks the other flank (t297/t289).
        """
        alternates: typing.List[EnemyBranch] = []
        for base in killBranches:
            if base.threat is None or len(base.tiles) < 3 or not base.is_kill_general:
                # General kills only: synthetic 2-flank city branches broke
                # city defense (defend_city_from_inbound, defend_city_and_then_die).
                continue
            baseMoves = len(base.tiles) - 1
            baseTileIds = {t.tile_index for t in base.tiles}
            avoidSets: typing.List[typing.Set[int]] = [{base.tiles[1].tile_index}]
            if len(base.tiles) >= 4:
                avoidSets.append({t.tile_index for t in base.tiles[1:-1]})
            flankTiles: typing.List[Tile] | None = None
            # First prefer a genuinely unblocked opposite flank; only fall
            # back to a detour through our own blocking stack (which then gets
            # marked conditional_flank below) when no unblocked path exists.
            for avoid in avoidSets:
                flankTiles = self._find_alternate_flank_path(
                    base, avoid, baseMoves, baseTileIds, avoidFriendlyBlockers=True)
                if flankTiles is not None:
                    break
            if flankTiles is None:
                for avoid in avoidSets:
                    flankTiles = self._find_alternate_flank_path(
                        base, avoid, baseMoves, baseTileIds, avoidFriendlyBlockers=False)
                    if flankTiles is not None:
                        break
            if flankTiles is None:
                continue
            key = tuple(t.tile_index for t in flankTiles)
            if key in existingKeys:
                continue
            altPath = Path()
            for i, flankTile in enumerate(flankTiles):
                if i == 0:
                    altPath.add_start(flankTile)
                else:
                    altPath.add_next(flankTile)
            baseThreat = base.threat
            altThreat = ThreatObj(
                max(1, len(flankTiles) - 2),
                baseThreat.threatValue,
                altPath,
                baseThreat.threatType,
                baseThreat.saveTile,
                baseThreat.armyAnalysis,
            )
            altBranch = self._simulate_enemy_branch(
                altThreat, base.threat_value_info, turnsLeftInCycle)
            if tuple(t.tile_index for t in altBranch.tiles) == tuple(t.tile_index for t in base.tiles):
                continue
            baseArr = base.enemy_army[-1] if base.enemy_army else 0
            if not altBranch.enemy_army or altBranch.enemy_army[-1] <= 0:
                # The static sim kills this flank only because one of our
                # stacks currently blocks it. If vacating any single
                # intermediate friendly mobile tile lets the flank reach the
                # general alive, the dodge is real and 1-ply minimax must see
                # it — otherwise moving off the blocker looks free (t337's
                # 15,11 stack).
                conditional = False
                for k in range(1, len(altBranch.tiles) - 1):
                    vacated = altBranch.tiles[k]
                    if (not self.map.is_tile_friendly(vacated)
                            or vacated.isGeneral or vacated.isCity
                            or vacated.army < 4):
                        continue
                    army = altBranch.enemy_army[0]
                    for i in range(1, len(altBranch.tiles)):
                        army = self._enemy_arrive(
                            army, altBranch, i, defenseOverride=1 if i == k else None)
                        if army <= 0:
                            break
                    if army > 0 and army <= baseArr + 5:
                        conditional = True
                        break
                if not conditional:
                    continue
                altBranch.conditional_flank = True
            if altBranch.enemy_army[-1] > baseArr + 5:
                # An alternate flank cannot arrive stronger than the threat it mirrors.
                continue
            if not (altBranch.is_kill_general or altBranch.is_kill_city):
                continue
            existingKeys.add(key)
            alternates.append(altBranch)
        return alternates

    def _branch_search_depth(self, branches: typing.List[EnemyBranch], turnsLeftInCycle: int) -> int:
        """Compute the backward-search depth from econ and lethal branch lengths."""
        econLens = [len(b.tiles) - 1 for b in branches if not (b.is_kill_general or b.is_kill_city)]
        killLens = [len(b.tiles) - 1 for b in branches if b.is_kill_general or b.is_kill_city]
        maxDepth = 1
        if econLens:
            # Cap econ depth at 10: deeper backward-BFS layers have the
            # largest frontier yet their routes almost never survive the
            # per-group routeCap / action caps (t708: depth-14 BFS built 724
            # routes to evaluate <=64). Kill branches keep their own cap.
            maxDepth = max(maxDepth, min(turnsLeftInCycle, max(econLens), 10))
        if killLens:
            maxDepth = max(maxDepth, min(22, max(killLens)))
        return max(1, maxDepth)

    def _is_allowed_backward_tile(self, tile: Tile) -> bool:
        """Backward expansion may traverse pathable non-neutral-city tiles."""
        if tile.isObstacle:
            return False
        if tile.isCity and tile.isNeutral:
            return False
        return True

    def _is_threatened_friendly_source(self, tile: Tile, interception: ArmyInterception) -> bool:
        """Whether a friendly source city is directly threatened enough to pin."""
        if not tile.isCity or not self.map.is_tile_friendly(tile):
            return False
        for threat in interception.threats:
            if threat.path.tail.tile == tile and threat.threatValue > threat.turns // 2:
                return True
        return False

    def _add_reverse_suffix(
            self,
            bucket: typing.List[ReverseSuffix],
            suffix: ReverseSuffix,
            lethalBranchMask: int = 0,
            killGenBranchMask: int = 0,
    ) -> None:
        """Keep a Pareto frontier per (tile, depth): army-best, econ-best,
        earliest-deadline, plus the strongest lethal-branch suffix so an
        econ-only route cannot evict a kill-general/city intercept (t339),
        plus a dedicated kill-general slot when kill_general and kill_city
        branches coexist so a stronger kill_city route cannot evict the
        kill_general intercept either (t233)."""
        bucket.append(suffix)
        if len(bucket) <= 1:
            return
        armyBest = econBest = deadlineBest = lethalArmyBest = killGenArmyBest = None
        for s in bucket:
            if armyBest is None or s.army_rank_key < armyBest.army_rank_key:
                armyBest = s
            if econBest is None or s.econ_rank_key < econBest.econ_rank_key:
                econBest = s
            if deadlineBest is None or s.deadline_rank_key < deadlineBest.deadline_rank_key:
                deadlineBest = s
            if (lethalBranchMask != 0 and s.branch_mask & lethalBranchMask
                    and (lethalArmyBest is None
                         or s.army_rank_key < lethalArmyBest.army_rank_key)):
                lethalArmyBest = s
            if (killGenBranchMask != 0 and s.branch_mask & killGenBranchMask
                    and (killGenArmyBest is None
                         or s.army_rank_key < killGenArmyBest.army_rank_key)):
                killGenArmyBest = s
        kept: typing.List[ReverseSuffix] = []
        for best in (armyBest, econBest, deadlineBest, lethalArmyBest, killGenArmyBest):
            if best is not None and all(best is not other for other in kept):
                kept.append(best)
        bucket[:] = kept

    def _build_backward_routes(
            self,
            interception: ArmyInterception,
            branches: typing.List[EnemyBranch],
            maxDepth: int,
            turnsLeftInCycle: int,
            otherThreatsBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None,
    ) -> typing.List[RouteCandidate]:
        """Direct backward time-expanded search from concrete (tile, deadline) seeds."""
        self._last_backward_suffixes_by_tile = {}
        seedDeadlines: typing.Dict[int, int] = {}
        # Bitmask of which branches seeded each surviving (tile, deadline):
        # the perpendicular cutoff may only credit closing on a branch this
        # contact actually belongs to, not an unrelated parallel branch.
        seedBranchMasks: typing.Dict[int, int] = {}

        def addSeed(tile: Tile, deadline: int, bIdx: int) -> None:
            if tile is None or tile.isObstacle:
                return
            deadline = max(1, min(maxDepth, deadline))
            tileIndex = tile.tile_index
            old = seedDeadlines.get(tileIndex, -1)
            if deadline > old:
                seedDeadlines[tileIndex] = deadline
            # Union the branch bit unconditionally: a later seed at a larger
            # deadline (econ +4 trail recapture) must not erase an earlier
            # lethal/threat branch's bit on a shared choke/contact tile.
            seedBranchMasks[tileIndex] = seedBranchMasks.get(tileIndex, 0) | (1 << bIdx)

        def isOwnGeneral(tile: Tile) -> bool:
            # Only OUR general is never an upstream intercept contact for
            # len >= 3 threats — a teammate's general is a legitimate target
            # (defending the ally's kill branch is real work in 2v2).
            return tile.isGeneral and tile.player == self.map.player_index

        for bIdx, branch in enumerate(branches):
            branchLen = len(branch.tiles) - 1
            if branchLen <= 0:
                continue
            lethal = branch.is_kill_general or branch.is_kill_city
            contactLimit = branchLen if lethal else min(branchLen, turnsLeftInCycle)
            contactLimit = min(contactLimit, maxDepth)
            # Our own general is never an upstream intercept contact: stepping
            # onto it is gather-defense reinforcement, not a block (t148). The
            # sole exception is an already-adjacent kill-general threat
            # (len == 2) where reinforcing the general IS the defense.
            allowGeneralSeed = branch.is_kill_general and len(branch.tiles) == 2
            for t in range(1, contactLimit + 1):
                enemyTile = branch.tiles[t]
                if allowGeneralSeed or not isOwnGeneral(enemyTile):
                    addSeed(enemyTile, t, bIdx)
                addSeed(branch.tiles[t - 1], t, bIdx)
                # For t >= 3 the depth-t contact wave already visits every
                # neighbor of enemyTile at depth t - 1, so staging seeds are
                # only needed for the first two contact turns.
                if t <= 2:
                    for neighbor in enemyTile.movable:
                        if not self._is_allowed_backward_tile(neighbor):
                            continue
                        if not allowGeneralSeed and isOwnGeneral(neighbor):
                            continue
                        addSeed(neighbor, max(1, t - 1), bIdx)
                if t <= 8 and not lethal and turnsLeftInCycle >= t + 3:
                    addSeed(enemyTile, min(maxDepth, turnsLeftInCycle - 2, t + 4), bIdx)
            # Seed the enemy origin itself as a trail-recapture contact: the
            # backward walk can then follow the whole vacated corridor back to
            # where the threat started (t441/t442's depth-2 walk-through into
            # the 6-turn enemy trail).
            if not lethal and turnsLeftInCycle >= 4:
                addSeed(branch.tiles[0], min(maxDepth, turnsLeftInCycle - 2, 4), bIdx)

        # Branches that can kill the general/city get a dedicated Pareto slot
        # so econ-only suffixes cannot evict them on mixed boards (t339).
        lethalBranchMask = 0
        for bIdx, branch in enumerate(branches):
            if (branch.is_kill_general or branch.is_kill_city) and not branch.conditional_flank:
                lethalBranchMask |= (1 << bIdx)
        # When kill_general and kill_city branches coexist, lethalArmyBest is
        # dominated by whichever lethal suffix ranks best — often the
        # kill_city route — evicting the kill_general intercept (t233's
        # right-angles 39-army loss). Give kill_general its own slot. With no
        # kill_city branch (or no kill_general) the masks coincide / are zero
        # and no extra slot is added.
        killGenBranchMask = sum(
            (1 << bIdx) for bIdx, branch in enumerate(branches)
            if branch.is_kill_general)
        distinctKillGenMask = (
            killGenBranchMask
            if (killGenBranchMask != 0 and killGenBranchMask != lethalBranchMask)
            else 0)

        if len(seedDeadlines) == 0:
            return []

        layers: typing.List[typing.Dict[int, typing.List[ReverseSuffix]]] = [dict() for _ in range(maxDepth + 1)]
        for tileIndex, deadline in seedDeadlines.items():
            tile = self.map.tiles_by_index[tileIndex]
            suffix = ReverseSuffix(
                tile=tile,
                next=None,
                depth=0,
                visited_mask=1 << tileIndex,
                delta_army=0.0,
                route_econ=0.0,
                required=1,
                required_free=0,
                cap_points=0.0,
                deadline=deadline,
                contact_tile=tile,
                move_half=False,
                branch_mask=seedBranchMasks.get(tileIndex, 0),
            )
            layers[0].setdefault(tileIndex, []).append(suffix)

        targetPlayer = interception.best_enemy_threat.threat.threatPlayer
        routeTileValues: typing.Dict[int, float] = {}

        def routeTileValue(tile: Tile) -> float:
            """Memoized _route_tile_value for the fixed enemy target player."""
            cached = routeTileValues.get(tile.tile_index)
            if cached is None:
                cached = self._route_tile_value(tile, targetPlayer)
                routeTileValues[tile.tile_index] = cached
            return cached

        # Multi-source BFS distance (in moves) from every friendly army>=2 tile.
        # A backward suffix that cannot reach any friendly source before its
        # contact deadline can never emit a route, so its expansion is pruned.
        tileCount = len(self.map.tiles_by_index)
        unreachable = 1 << 30
        allowedTiles = [False] * tileCount
        friendlyDistList = [unreachable] * tileCount
        friendlyTileFlags = [False] * tileCount
        ownTileFlags = [False] * tileCount
        distQueue: typing.Deque[int] = deque()
        for tile in self.map.get_all_tiles():
            tileIndex = tile.tile_index
            # Route sources must be tiles WE own: is_tile_friendly is team-wide
            # and would let a 2v2 teammate's army emit an illegal move (the
            # select_move "tile we didn't own" crash). Team-friendly stays for
            # transit/garrison metrics only.
            if tile.player == self.map.player_index:
                ownTileFlags[tileIndex] = True
            if self._is_allowed_backward_tile(tile):
                allowedTiles[tileIndex] = True
                if self.map.is_tile_friendly(tile):
                    friendlyTileFlags[tileIndex] = True
                if ownTileFlags[tileIndex] and tile.army >= 2:
                    friendlyDistList[tileIndex] = 0
                    distQueue.append(tileIndex)
        distHead = 0
        while distHead < len(distQueue):
            curIndex = distQueue[distHead]
            distHead += 1
            curDistTile = self.map.tiles_by_index[curIndex]
            for nxt in curDistTile.movable:
                if not self._is_allowed_backward_tile(nxt):
                    continue
                nxtIndex = nxt.tile_index
                if friendlyDistList[nxtIndex] != unreachable:
                    continue
                friendlyDistList[nxtIndex] = friendlyDistList[curIndex] + 1
                distQueue.append(nxtIndex)

        # No backing up: an intercept route may never retreat from the threat
        # it is stopping. Forward move pred -> cur is rejected when it walks
        # strictly away from the threat source without approaching any branch's
        # second tile, or when it walks further down a branch's own path (in
        # front of the enemy) instead of cutting across or gathering from behind.
        threatSource = branches[0].tiles[0]
        threatSourceDist = self.map.distance_mapper.get_tile_dist_matrix(threatSource).raw
        branchNextDistMaps: typing.List[typing.List[int]] = []
        seenBranchNext: typing.Set[int] = set()
        for branch in branches:
            if len(branch.tiles) > 1 and branch.tiles[1].tile_index not in seenBranchNext:
                seenBranchNext.add(branch.tiles[1].tile_index)
                branchNextDistMaps.append(
                    self.map.distance_mapper.get_tile_dist_matrix(branch.tiles[1]).raw
                )
        branchStepMaps: typing.List[typing.Dict[int, int]] = []
        for branch in branches:
            stepMap: typing.Dict[int, int] = {}
            for stepIdx, stepTile in enumerate(branch.tiles):
                if stepIdx >= 1 and stepTile.tile_index not in stepMap:
                    stepMap[stepTile.tile_index] = stepIdx
            branchStepMaps.append(stepMap)

        # Per-branch distance (in allowed-tile moves) to that branch's own
        # tiles: a backward hop that adds threat-source distance is still legal
        # when it strictly closes on a branch THIS suffix's contact belongs to
        # (branch_mask) AND on the contact tile — a perpendicular cutoff like
        # t273's 3,9->4,9->5,9->5,8->5,7, or t339's hop off B1 onto B0's contact.
        # The union BFS this replaces could not tell "stepping off B1 toward
        # B0's contact" (B1 dist 0 -> blocked) from a real retreat, so cross-
        # branch cutoffs were wrongly rejected on multi-branch boards.
        branchDistByIdx: typing.List[typing.List[int]] = []
        for branch in branches:
            branchDist = [unreachable] * tileCount
            branchDistQueue: typing.Deque[int] = deque()
            for stepIdx, stepTile in enumerate(branch.tiles):
                if stepIdx > maxDepth:
                    break
                stepIndex = stepTile.tile_index
                if allowedTiles[stepIndex] and branchDist[stepIndex] == unreachable:
                    branchDist[stepIndex] = 0
                    branchDistQueue.append(stepIndex)
            bdHead = 0
            while bdHead < len(branchDistQueue):
                curB = branchDistQueue[bdHead]
                bdHead += 1
                if branchDist[curB] >= maxDepth:
                    continue
                for nxt in self.map.tiles_by_index[curB].movable:
                    nxtIndex = nxt.tile_index
                    if not allowedTiles[nxtIndex]:
                        continue
                    if branchDist[nxtIndex] != unreachable:
                        continue
                    branchDist[nxtIndex] = branchDist[curB] + 1
                    branchDistQueue.append(nxtIndex)
            branchDistByIdx.append(branchDist)
        addReverseSuffix = self._add_reverse_suffix
        for depth in range(0, maxDepth):
            for suffixList in layers[depth].values():
                for suffix in suffixList:
                    if depth + 1 > suffix.deadline:
                        # Suffixes deeper than their contact deadline can never emit a route.
                        continue
                    cur = suffix.tile
                    curIndex = cur.tile_index
                    curIsFriendly = friendlyTileFlags[curIndex]
                    remainingToSource = suffix.deadline - depth - 1
                    # All route metrics depend only on the suffix and its current
                    # tile, not on the predecessor, so compute them once per suffix.
                    needOnCur = suffix.required + 1
                    if curIsFriendly:
                        requiredSent = max(1, needOnCur - cur.army)
                        adjust = float(cur.army)
                    elif depth == 0:
                        # The depth-0 tile IS the contact seed: any arriving
                        # stack engages the enemy there and the exact combat
                        # outcome is resolved by the collision sim, so the
                        # defender's garrison must not be charged into
                        # required/delta_army (it would rank direct trades
                        # like 103-vs-133 dead last and evict them).
                        requiredSent = 1
                        adjust = 0.0
                    else:
                        requiredSent = max(1, cur.army + needOnCur)
                        adjust = -float(cur.army)
                    # required_free tracks the army needed to reach the contact when only
                    # the contact's own garrison is waived (a trade still has to arrive).
                    needOnCurFree = suffix.required_free + 1
                    if curIsFriendly:
                        requiredSentFree = needOnCurFree - cur.army
                    elif depth == 0:
                        requiredSentFree = needOnCurFree
                    else:
                        requiredSentFree = cur.army + needOnCurFree
                    requiredSentFree = max(1, requiredSentFree)
                    newDelta = suffix.delta_army - 1.0 + adjust
                    newEcon = suffix.route_econ + routeTileValue(cur)
                    baseMask = suffix.visited_mask
                    contactTile = suffix.contact_tile
                    contactIdx = contactTile.tile_index
                    contactX = contactTile.x
                    contactY = contactTile.y
                    deadline = suffix.deadline
                    branchMask = suffix.branch_mask
                    newArmyRank = (requiredSent, requiredSentFree, -newDelta, -newEcon)
                    newEconRank = (-(newEcon + 0.05 * newDelta), requiredSent, -newDelta)
                    newDeadlineRank = (deadline, requiredSent, -newDelta, -newEcon)
                    nextLayer = layers[depth + 1]
                    for pred in cur.movable:
                        predIndex = pred.tile_index
                        if not allowedTiles[predIndex]:
                            continue
                        predBit = 1 << predIndex
                        if baseMask & predBit:
                            continue
                        if friendlyDistList[predIndex] > remainingToSource:
                            continue
                        # Forward move pred -> cur must not back away from the
                        # threat: a hop that adds threat-source distance is only
                        # legal when it closes on some branch's next tile. The
                        # earlier approachesContact relaxation let a stack drift
                        # away from the threat then reverse next turn (t518).
                        if threatSourceDist[curIndex] > threatSourceDist[predIndex]:
                            approachesBranchNext = False
                            for nextDist in branchNextDistMaps:
                                if nextDist[curIndex] < nextDist[predIndex]:
                                    approachesBranchNext = True
                                    break
                            if not approachesBranchNext:
                                # Perpendicular cutoff: the hop may add
                                # threat-source distance when it strictly closes
                                # on a branch THIS suffix's contact belongs to
                                # (branch_mask) AND on the contact tile itself
                                # (t273's northward 5,9->5,8->5,7; t339's hop off
                                # a B1 tile onto B0's contact). Manhattan
                                # distance to the contact is an O(1) stand-in for
                                # the old per-contact BFS map.
                                curContactDist = abs(cur.x - contactX) + abs(cur.y - contactY)
                                predContactDist = abs(pred.x - contactX) + abs(pred.y - contactY)
                                closesOnMaskedBranch = False
                                for bIdx, branchDist in enumerate(branchDistByIdx):
                                    if branchMask and not ((branchMask >> bIdx) & 1):
                                        continue
                                    curBD = branchDist[curIndex]
                                    predBD = branchDist[predIndex]
                                    # Strictly closer always counts; a parallel
                                    # hop (curBD == predBD) counts only 1-2 tiles
                                    # off the branch — 0->0 retreat along the
                                    # branch itself and far-field drift stay
                                    # rejected (t240's 6,6->5,6 parallel slam).
                                    if curBD < predBD or (curBD == predBD and 0 < curBD <= 2):
                                        closesOnMaskedBranch = True
                                        break
                                if not (closesOnMaskedBranch
                                        and curContactDist < predContactDist):
                                    continue
                        # Nor may it retreat down a branch's own path or fall
                        # back downstream of the contact tile. Scoped to the
                        # branches this suffix's contact belongs to (branchMask)
                        # exactly like branchDistByIdx above: stepping across an
                        # unrelated branch toward a masked contact is legal —
                        # only true retreats along a masked branch are rejected
                        # (t290's B0/B1 split at 12,6->13,6->14,6).
                        retreats = False
                        for bIdx, stepMap in enumerate(branchStepMaps):
                            if branchMask and not ((branchMask >> bIdx) & 1):
                                continue
                            predStep = stepMap.get(predIndex)
                            if predStep is None:
                                continue
                            curStep = stepMap.get(curIndex)
                            contactStep = stepMap.get(contactIdx)
                            if ((curStep is not None and curStep > predStep)
                                    or (contactStep is not None and contactStep > predStep)):
                                retreats = True
                                break
                        if retreats:
                            continue
                        # Skip construction when the frontier slots already hold
                        # suffixes that beat this candidate on every slot it
                        # could occupy (army-best, econ-best, deadline-best).
                        existingBucket = nextLayer.get(predIndex)
                        if existingBucket:
                            # One pass tracking the per-slot minima — three
                            # min(key=lambda) calls per edge allocated ~40k
                            # lambdas/turn on t708.
                            slotArmy = slotEcon = slotDeadline = slotLethalArmy = slotKillGenArmy = None
                            for s in existingBucket:
                                if slotArmy is None or s.army_rank_key < slotArmy.army_rank_key:
                                    slotArmy = s
                                if slotEcon is None or s.econ_rank_key < slotEcon.econ_rank_key:
                                    slotEcon = s
                                if slotDeadline is None or s.deadline_rank_key < slotDeadline.deadline_rank_key:
                                    slotDeadline = s
                                if (lethalBranchMask != 0
                                        and (s.branch_mask & lethalBranchMask)
                                        and (slotLethalArmy is None
                                             or s.army_rank_key < slotLethalArmy.army_rank_key)):
                                    slotLethalArmy = s
                                if (distinctKillGenMask != 0
                                        and (s.branch_mask & distinctKillGenMask)
                                        and (slotKillGenArmy is None
                                             or s.army_rank_key < slotKillGenArmy.army_rank_key)):
                                    slotKillGenArmy = s
                            if not (
                                newArmyRank < slotArmy.army_rank_key
                                or newEconRank < slotEcon.econ_rank_key
                                or newDeadlineRank < slotDeadline.deadline_rank_key
                                or (lethalBranchMask != 0
                                    and (suffix.branch_mask & lethalBranchMask) != 0
                                    and (slotLethalArmy is None
                                         or newArmyRank < slotLethalArmy.army_rank_key))
                                or (distinctKillGenMask != 0
                                    and (suffix.branch_mask & distinctKillGenMask) != 0
                                    and (slotKillGenArmy is None
                                         or newArmyRank < slotKillGenArmy.army_rank_key))
                            ):
                                continue
                        newSuffix = ReverseSuffix(
                            tile=pred,
                            next=suffix,
                            depth=depth + 1,
                            visited_mask=baseMask | predBit,
                            delta_army=newDelta,
                            route_econ=newEcon,
                            required=requiredSent,
                            required_free=requiredSentFree,
                            cap_points=newEcon,
                            deadline=deadline,
                            contact_tile=contactTile,
                            move_half=False,
                            branch_mask=suffix.branch_mask,
                        )
                        if existingBucket is None:
                            nextLayer[predIndex] = [newSuffix]
                        else:
                            addReverseSuffix(
                                existingBucket, newSuffix,
                                lethalBranchMask, distinctKillGenMask)

        excluded = interception.excluded_source_tiles
        lethalBranches = [b for b in branches if b.is_kill_general]
        maxEnemyArmy = max((b.enemy_army[0] for b in branches if b.enemy_army), default=1)

        # Phase A: cheap feasibility filters and heuristic ranking without
        # materializing tile chains (lethal branches can produce 20k+ suffixes).
        pending: typing.List[typing.Tuple[float, int, ReverseSuffix, bool]] = []
        for depth in range(1, maxDepth + 1):
            for suffixList in layers[depth].values():
                for suffix in suffixList:
                    src = suffix.tile
                    if not ownTileFlags[src.tile_index] or src.army < 2:
                        continue
                    if src in excluded:
                        continue
                    if self._is_threatened_friendly_source(src, interception):
                        continue
                    if depth > suffix.deadline:
                        continue
                    contactEnemy = not friendlyTileFlags[suffix.contact_tile.tile_index]
                    feasible = (src.army - 1 >= suffix.required) or (
                        contactEnemy and depth <= 2 and src.army - 1 >= suffix.required_free
                    )
                    if not feasible:
                        continue
                    firstHalf = False
                    if otherThreatsBlockingTiles:
                        blockInfo = otherThreatsBlockingTiles.get(src)
                        if (blockInfo is not None and blockInfo.amount_needed_to_block > 0
                                and suffix.next is not None
                                and suffix.next.tile in blockInfo.blocked_destinations):
                            remainingHalf = src.army - (src.army // 2)
                            if remainingHalf >= blockInfo.amount_needed_to_block and src.army // 2 >= suffix.required:
                                firstHalf = True
                            else:
                                continue
                    sentFromSrc = (src.army // 2) if firstHalf else (src.army - 1)
                    arrivingArmy = sentFromSrc + suffix.delta_army
                    heuristic = (
                        suffix.route_econ
                        + 0.15 * min(max(0.0, arrivingArmy), float(maxEnemyArmy))
                        + 0.02 * max(0.0, arrivingArmy - maxEnemyArmy)
                        - 0.15 * depth
                    )
                    pending.append((heuristic, depth, suffix, firstHalf))

        # Phase B: keep each source's strongest continuations so no source is
        # starved while bounding route materialization and downstream evals.
        # Also cap the number of distinct non-general/city sources: generals
        # and cities always keep their slots, and _build_first_actions only
        # emits 16 actions anyway, so materializing 85+ sources (845 routes on
        # t708) was wasted Phase-C and eval work.
        pending.sort(key=lambda item: -item[0])
        maxPerSource = 10
        maxSources = 24
        perSourceCount: typing.Dict[int, int] = {}
        acceptedSources: typing.Set[int] = set()
        nonCoreSourceCount = 0
        selected: typing.List[typing.Tuple[float, int, ReverseSuffix, bool]] = []
        for item in pending:
            src = item[2].tile
            srcIndex = src.tile_index
            if srcIndex not in acceptedSources:
                if not (src.isGeneral or src.isCity):
                    if nonCoreSourceCount >= maxSources:
                        continue
                    nonCoreSourceCount += 1
                acceptedSources.add(srcIndex)
            count = perSourceCount.get(srcIndex, 0)
            if count >= maxPerSource:
                continue
            perSourceCount[srcIndex] = count + 1
            selected.append(item)

        # Phase C: materialize chains and apply the expensive general-safety sim.
        routes: typing.List[RouteCandidate] = []
        for _heuristic, depth, suffix, firstHalf in selected:
            src = suffix.tile
            tiles: typing.List[Tile] = []
            node: ReverseSuffix | None = suffix
            while node is not None:
                tiles.append(node.tile)
                node = node.next
            # suffix chain is source -> ... -> contact already.
            if len(tiles) != depth + 1:
                continue
            if otherThreatsBlockingTiles:
                # Interior hops vacate their tile: a route may not step from a
                # blocking tile onto one of its blocked destinations.
                abandonsBlock = False
                for k in range(1, len(tiles) - 1):
                    holdInfo = otherThreatsBlockingTiles.get(tiles[k])
                    if (holdInfo is not None and holdInfo.amount_needed_to_block > 0
                            and tiles[k + 1] in holdInfo.blocked_destinations):
                        abandonsBlock = True
                        break
                if abandonsBlock:
                    continue
            halfFlags = [False] * depth
            if depth > 0 and firstHalf:
                halfFlags[0] = True
            if src.isGeneral and lethalBranches:
                probePath = self._build_path_from_tiles(tiles, halfFlags, 0)
                if not self._is_general_source_intercept_safe(
                        interception,
                        probePath,
                        turnsLeftInCycle,
                        0,
                        lethalBranches,
                ):
                    continue
            routes.append(RouteCandidate(
                source=src,
                tiles=tiles,
                move_half_flags=halfFlags,
                depth=depth,
                contact_tile=suffix.contact_tile,
                deadline=suffix.deadline,
                route_econ=suffix.route_econ,
                delta_army=suffix.delta_army,
                required=suffix.required,
                first_move_half=firstHalf,
            ))
        # Guaranteed direct 1-step trades: frontier competition can evict the
        # suffix for an adjacent stack attacking the enemy origin or first
        # step, so offer the [src, target] route explicitly.
        directTargets: typing.Dict[int, Tile] = {threatSource.tile_index: threatSource}
        for branch in branches:
            if len(branch.tiles) > 1:
                directTargets[branch.tiles[1].tile_index] = branch.tiles[1]
        existingPairs = {
            (r.tiles[0].tile_index, r.tiles[1].tile_index)
            for r in routes if len(r.tiles) == 2
        }
        for target in directTargets.values():
            if not self._is_allowed_backward_tile(target):
                continue
            for src in target.movable:
                if not ownTileFlags[src.tile_index] or src.army < 2:
                    continue
                if src in excluded or self._is_threatened_friendly_source(src, interception):
                    continue
                pair = (src.tile_index, target.tile_index)
                if pair in existingPairs:
                    continue
                firstHalf = False
                if otherThreatsBlockingTiles:
                    blockInfo = otherThreatsBlockingTiles.get(src)
                    if (blockInfo is not None and blockInfo.amount_needed_to_block > 0
                            and target in blockInfo.blocked_destinations):
                        remainingHalf = src.army - (src.army // 2)
                        if remainingHalf >= blockInfo.amount_needed_to_block and src.army // 2 >= 1:
                            firstHalf = True
                        else:
                            continue
                halfFlags = [firstHalf]
                if src.isGeneral and lethalBranches:
                    probePath = self._build_path_from_tiles([src, target], halfFlags, 0)
                    if not self._is_general_source_intercept_safe(
                            interception,
                            probePath,
                            turnsLeftInCycle,
                            0,
                            lethalBranches,
                    ):
                        continue
                deltaArmy = -1.0 + (float(target.army) if friendlyTileFlags[target.tile_index] else 0.0)
                routes.append(RouteCandidate(
                    source=src,
                    tiles=[src, target],
                    move_half_flags=halfFlags,
                    depth=1,
                    contact_tile=target,
                    deadline=1,
                    route_econ=routeTileValue(target),
                    delta_army=deltaArmy,
                    required=1,
                    first_move_half=firstHalf,
                ))
                existingPairs.add(pair)
        # Stash the per-tile backward suffix frontier (layers 1..maxDepth-1) so
        # _build_first_actions can synthesize 1-ply post-first_dest continuations
        # (u -> v prepended onto a v->contact suffix) for fork directions the
        # materialized route list did not already carry (t290's 12,5->12,6->13,6
        # ->14,6 and t233's right-angle cutoffs). Reuses the already-allocated
        # ReverseSuffix nodes — no deep copy.
        suffixesByTile: typing.Dict[int, typing.List[ReverseSuffix]] = {}
        for d in range(1, maxDepth):
            for tileIdx, bucket in layers[d].items():
                suffixesByTile.setdefault(tileIdx, []).extend(bucket)
        self._last_backward_suffixes_by_tile = suffixesByTile
        routes.sort(key=lambda r: (r.depth, -r.route_econ, r.source.tile_index, r.contact_tile.tile_index))
        return routes

    def _build_path_from_tiles(self, tiles: typing.List[Tile], moveHalfFlags: typing.List[bool], requiredDelay: int = 0) -> Path:
        """Build a Path object from concrete tiles and per-edge half flags."""
        path = Path()
        if len(tiles) == 0:
            raise ValueError('Cannot build an interception path with no tiles')
        path.add_start(tiles[0])
        for i in range(1, len(tiles)):
            half = moveHalfFlags[i - 1] if i - 1 < len(moveHalfFlags) else False
            path.add_next(tiles[i], half)
        path._requiredDelay = requiredDelay
        return path

    def _build_first_actions(
            self,
            routes: typing.List[RouteCandidate],
            branches: typing.List[EnemyBranch],
            interception: ArmyInterception | None = None,
            otherThreatsBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None = None,
            turnsLeftInCycle: int = 25,
    ) -> typing.List[FirstAction]:
        """Group routes into first actions and add split variants for multi-branch cases."""
        maxEnemyArmy = max((b.enemy_army[0] for b in branches if b.enemy_army), default=1)

        def routeHeuristic(route: RouteCandidate, half: bool) -> float:
            sentFromSrc = (route.source.army // 2) if half else (route.source.army - 1)
            arrivingArmy = sentFromSrc + route.delta_army
            return (
                route.route_econ
                + 0.15 * min(max(0.0, arrivingArmy), float(maxEnemyArmy))
                + 0.02 * max(0.0, arrivingArmy - maxEnemyArmy)
                - 0.15 * route.depth
            )

        grouped: typing.Dict[typing.Tuple[int, int, bool], typing.List[RouteCandidate]] = {}
        for route in routes:
            if len(route.tiles) < 2:
                continue
            key = (route.source.tile_index, route.tiles[1].tile_index, route.first_move_half)
            grouped.setdefault(key, []).append(route)
        # tile_index -> earliest enemy step t (1-based) for each branch, so a
        # route reservation can require ON-TIME arrival, not mere coverage:
        # a deep trail route passing a t=2 tile must not evict the timely
        # contact route for a t=4 tile (t337/t240).
        branchStepTimes: typing.List[typing.Dict[int, int]] = [
            {t.tile_index: step for step, t in enumerate(b.tiles[1:], start=1)}
            for b in branches
        ]
        # Scale the cap with branch count so every branch's best on-time route
        # keeps a reserved slot: a 5-branch board (t290) needs 6 slots or the
        # B1 continuation 12,5->12,6->13,6->14,6 gets evicted by heuristic fills.
        # Still bounded at 6 to hold t708's collision-sim budget.
        routeCap = max(4, min(6, len(branches) + 1))
        for key, routeList in list(grouped.items()):
            if len(routeList) > routeCap:
                # Keep the strongest representatives — best heuristic, earliest
                # deadline, richest econ — then fill to the cap by heuristic so
                # deep routes survive without exploding collision sims (t708).
                # The first few enemy branches each reserve their best covering
                # route so one branch cannot evict every continuation aimed at
                # another.
                chosen: typing.List[RouteCandidate] = []
                chosenIds: typing.Set[typing.Tuple[typing.Tuple[int, ...], bool]] = set()
                for stepTimes in branchStepTimes[:routeCap]:
                    # Earliest on-time engagement step for this branch: the
                    # contact tile reached by its enemy step, or a tail
                    # neighbor reached one step early. Smaller contactStep =
                    # earlier intercept, so a real step-3 route beats a
                    # step-5 1-step stub (t72).
                    bestForBranch: RouteCandidate | None = None
                    bestKey: typing.Tuple[int, float] | None = None
                    for route in routeList:
                        if _route_key(route) in chosenIds:
                            continue
                        contactStep: int | None = None
                        if route.contact_tile is not None:
                            step = stepTimes.get(route.contact_tile.tile_index)
                            if step is not None and route.depth <= step:
                                contactStep = step
                        for n in route.tiles[-1].movableNoObstacles:
                            step = stepTimes.get(n.tile_index)
                            if step is not None and route.depth <= step - 1:
                                if contactStep is None or step < contactStep:
                                    contactStep = step
                        if contactStep is None:
                            continue
                        timelyKey = (contactStep, -routeHeuristic(route, route.first_move_half))
                        if bestKey is None or timelyKey < bestKey:
                            bestKey = timelyKey
                            bestForBranch = route
                    if bestForBranch is None:
                        # No on-time route: fall back to the best route that at
                        # least covers this branch's tiles late.
                        for route in routeList:
                            if _route_key(route) in chosenIds:
                                continue
                            coversLate = (
                                route.contact_tile is not None
                                and route.contact_tile.tile_index in stepTimes
                            )
                            if not coversLate:
                                for n in route.tiles[-1].movableNoObstacles:
                                    if n.tile_index in stepTimes:
                                        coversLate = True
                                        break
                            if not coversLate:
                                continue
                            if (bestForBranch is None
                                    or routeHeuristic(route, route.first_move_half)
                                    > routeHeuristic(bestForBranch, bestForBranch.first_move_half)):
                                bestForBranch = route
                    if bestForBranch is not None:
                        chosenIds.add(_route_key(bestForBranch))
                        chosen.append(bestForBranch)
                        if len(chosen) >= routeCap:
                            break
                picks = [
                    max(routeList, key=lambda r: routeHeuristic(r, r.first_move_half)),
                    min(routeList, key=lambda r: (r.deadline, -routeHeuristic(r, r.first_move_half))),
                    max(routeList, key=lambda r: (r.route_econ, routeHeuristic(r, r.first_move_half))),
                ]
                for route in picks:
                    if len(chosen) >= routeCap:
                        break
                    if _route_key(route) not in chosenIds:
                        chosenIds.add(_route_key(route))
                        chosen.append(route)
                for route in sorted(
                        routeList,
                        key=lambda r: -routeHeuristic(r, r.first_move_half)):
                    if len(chosen) >= routeCap:
                        break
                    if _route_key(route) not in chosenIds:
                        chosenIds.add(_route_key(route))
                        chosen.append(route)
                grouped[key] = chosen
        actions: typing.List[FirstAction] = []
        for (srcIndex, destIndex, half), routeList in grouped.items():
            src = routeList[0].source
            dest = routeList[0].tiles[1]
            heuristic = max(routeHeuristic(r, half) for r in routeList)
            actions.append(FirstAction(src, dest, half, routeList, heuristic))
        if len(branches) >= 2:
            sourcesWithRoutes = {r.source for r in routes}
            threatSource = branches[0].tiles[0] if branches else None
            seenHalfKeys: typing.Set[typing.Tuple[int, int]] = set()
            for (srcIndex, destIndex, half), routeList in list(grouped.items()):
                if half or routeList[0].source.army < 4:
                    continue
                halfKey = (srcIndex, destIndex)
                if (srcIndex, destIndex, True) in grouped or halfKey in seenHalfKeys:
                    continue
                seenHalfKeys.add(halfKey)
                src = routeList[0].source
                dest = routeList[0].tiles[1]
                heuristic = max(routeHeuristic(r, True) for r in routeList)
                actions.append(FirstAction(src, dest, True, routeList, heuristic))
            if threatSource is not None:
                excluded = (
                    interception.excluded_source_tiles
                    if interception is not None else frozenset()
                )
                branchIndexMaps = [
                    {t.tile_index: idx for idx, t in enumerate(b.tiles)}
                    for b in branches
                ]
                earlyTargets = {
                    b.tiles[1].tile_index for b in branches if len(b.tiles) > 1
                }
                lethalBranches = (
                    [b for b in branches if b.is_kill_general]
                    if interception is not None else []
                )
                for src in self.map.get_all_tiles():
                    # FirstAction sources must be tiles WE own — a 2v2
                    # teammate's army cannot be ordered to move.
                    if src.player != self.map.player_index or src.army < 4 or src in sourcesWithRoutes:
                        continue
                    if src in excluded:
                        continue
                    if (interception is not None
                            and self._is_threatened_friendly_source(src, interception)):
                        continue
                    # dual_cache reuses threatSource's distance matrix (already
                    # built by _build_backward_routes) instead of BFS-building a
                    # matrix per src/dest — keeps t708 under the 40ms budget.
                    dist = self.map.distance_mapper.get_distance_between_dual_cache(src, threatSource)
                    if dist is None or dist > 2:
                        continue
                    neighbors = sorted(
                        (n for n in src.movableNoObstacles
                         if not (n.isCity and n.isNeutral)),
                        key=lambda n: n.tile_index,
                    )[:4]
                    for dest in neighbors:
                        # Never reinforce our own general with a split hop.
                        if dest.isGeneral and self.map.is_tile_friendly(dest):
                            continue
                        # Never retreat down any enemy branch (a later branch
                        # tile is strictly downstream of an earlier one).
                        retreatsDownBranch = False
                        for idxMap in branchIndexMaps:
                            srcIdx = idxMap.get(src.tile_index)
                            dstIdx = idxMap.get(dest.tile_index)
                            if (srcIdx is not None and dstIdx is not None
                                    and dstIdx > srcIdx):
                                retreatsDownBranch = True
                                break
                        if retreatsDownBranch:
                            continue
                        # Stepping away from the threat source is only allowed
                        # onto a step-1 branch tile (an actual early intercept),
                        # never a lateral/fleeing hop (zcwaremGI t309: 7,4->7,5).
                        destDist = self.map.distance_mapper.get_distance_between_dual_cache(dest, threatSource)
                        if destDist is None or destDist > dist:
                            if dest.tile_index not in earlyTargets:
                                continue
                        # Honor other threats' blocking reservations: an
                        # unaffordable reserve cannot cover this hop.
                        if otherThreatsBlockingTiles:
                            blockInfo = otherThreatsBlockingTiles.get(src)
                            if (blockInfo is not None
                                    and blockInfo.amount_needed_to_block > 0
                                    and dest in blockInfo.blocked_destinations
                                    and src.army - (src.army // 2) < blockInfo.amount_needed_to_block):
                                continue
                        # A general source must not suicide into a lethal branch.
                        if (src.isGeneral and interception is not None
                                and lethalBranches):
                            probePath = self._build_path_from_tiles(
                                [src, dest], [True], 0)
                            if not self._is_general_source_intercept_safe(
                                    interception, probePath, turnsLeftInCycle, 0,
                                    lethalBranches):
                                continue
                        halfKey = (src.tile_index, dest.tile_index)
                        if (src.tile_index, dest.tile_index, True) in grouped or halfKey in seenHalfKeys:
                            continue
                        seenHalfKeys.add(halfKey)
                        actions.append(FirstAction(src, dest, True, [], 0.0))
        actions.sort(key=lambda a: (-a.heuristic, a.source.tile_index, a.first_dest.tile_index, a.move_half))
        # Guarantee every direction of the strongest defending stacks before
        # filling by heuristic: weak a=2/a=3 tail-gather tiles inherit the
        # downstream stack's arrivingArmy + route_econ and would otherwise hog
        # the [:16] slots, evicting primary defenders' direct intercepts
        # (t342's (8,8)->(8,7)/(7,8), t486's (13,8)->(12,8), t283/t386).
        strongSourceMin = max(4, maxEnemyArmy // 3)
        strongSources = {
            a.source for a in actions
            if a.source.army >= strongSourceMin and not a.move_half
        }
        bestHeurBySource: typing.Dict[int, float] = {}
        for a in actions:
            srcIndex = a.source.tile_index
            if srcIndex not in bestHeurBySource or a.heuristic > bestHeurBySource[srcIndex]:
                bestHeurBySource[srcIndex] = a.heuristic
        topStrong = sorted(
            strongSources,
            key=lambda s: (-s.army, -bestHeurBySource.get(s.tile_index, 0.0), s.tile_index),
        )[:3]
        topStrongSourceIds = {s.tile_index for s in topStrong}
        guaranteed: typing.List[FirstAction] = []
        guaranteedKeys: typing.Set[typing.Tuple[int, int, bool]] = set()

        def addGuaranteed(a: FirstAction) -> None:
            actionKey = _action_key(a)
            if actionKey not in guaranteedKeys:
                guaranteedKeys.add(actionKey)
                guaranteed.append(a)

        # Pass 1a: every full-move direction of the top-3 strongest sources.
        for a in actions:
            if not a.move_half and a.source.tile_index in topStrongSourceIds:
                addGuaranteed(a)
        # Pass 1b: the single best full-move action of every other strong source.
        seenSources: typing.Set[int] = set()
        for a in actions:
            srcIndex = a.source.tile_index
            if (a.move_half or a.source.army < strongSourceMin
                    or srcIndex in seenSources or srcIndex in topStrongSourceIds):
                continue
            seenSources.add(srcIndex)
            addGuaranteed(a)
        # Pass 2: remaining strong-source actions (half-splits plus secondary
        # directions of 4th+ strong sources) in heuristic order.
        strongRest = [
            a for a in actions
            if _action_key(a) not in guaranteedKeys and a.source.army >= strongSourceMin
        ]
        # Pass 3: weak tail-gather sources last.
        weakRest = [
            a for a in actions
            if _action_key(a) not in guaranteedKeys and a.source.army < strongSourceMin
        ]
        # 16 actions: the tail of the heuristic ordering is the weakest
        # first-steps anyway; t708's in-suite budget needs the ~20% eval cut.
        selected = (guaranteed + strongRest + weakRest)[:16]
        # Synthesize continuations only onto the surviving 16 — the other
        # ~241 pre-slice actions are discarded, so running the 1-ply fork
        # expansion on them was pure waste (t708's 40ms cap).
        self._append_first_dest_continuations(
            selected, branches, interception, routeHeuristic,
            otherThreatsBlockingTiles, turnsLeftInCycle)
        return selected

    def _append_first_dest_continuations(
            self,
            actions: typing.List[FirstAction],
            branches: typing.List[EnemyBranch],
            interception: ArmyInterception | None,
            routeHeuristic: typing.Callable[[RouteCandidate, bool], float],
            otherThreatsBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None = None,
            turnsLeftInCycle: int = 25,
    ) -> None:
        """Synthesize 1-ply post-first_dest continuations onto route-backed actions.

        The backward search materializes at most `routeCap` routes per
        (source, first_dest, half) group, so a first step u -> v can lose the
        fork continuations the v->contact suffix frontier still holds (t290's
        12,5->12,6->13,6->14,6 and t233's right-angle cutoffs). For each such
        action, prepend u -> v onto every legal suffix starting at v, reusing
        the exact transition math _build_backward_routes applies when it
        extends a suffix one step. Empty-route split hops (built near the
        threat source rather than from `routes`) are left untouched.
        """
        suffixesByTile = self._last_backward_suffixes_by_tile
        if not suffixesByTile or not branches:
            return
        if interception is not None and interception.best_enemy_threat is not None:
            targetPlayer = interception.best_enemy_threat.threat.threatPlayer
        else:
            targetPlayer = branches[0].enemy_player
        # Per-branch step index maps (tile_index -> position in branch.tiles,
        # step 0 = enemy origin excluded) for the mask-scoped retreat check.
        branchStepMaps: typing.List[typing.Dict[int, int]] = []
        for branch in branches:
            stepMap: typing.Dict[int, int] = {}
            for stepIdx, stepTile in enumerate(branch.tiles):
                if stepIdx >= 1 and stepTile.tile_index not in stepMap:
                    stepMap[stepTile.tile_index] = stepIdx
            branchStepMaps.append(stepMap)
        routeTileValues: typing.Dict[int, float] = {}

        def routeTileValue(tile: Tile) -> float:
            cached = routeTileValues.get(tile.tile_index)
            if cached is None:
                cached = self._route_tile_value(tile, targetPlayer)
                routeTileValues[tile.tile_index] = cached
            return cached

        # Mirror _build_backward_routes Phase C: lethal general branches gate
        # the general-source safety sim, and otherThreatsBlockingTiles gates
        # interior hops that would abandon a block. Continuations prepend u
        # before the suffix's former source v, so v becomes an interior hop
        # that Phase C never checked on the suffix alone.
        lethalBranches = [b for b in branches if b.is_kill_general]

        for action in actions:
            if not action.routes:
                continue
            v = action.first_dest
            u = action.source
            destSuffixes = suffixesByTile.get(v.tile_index)
            if not destSuffixes:
                continue
            vIsFriendly = self.map.is_tile_friendly(v)
            uBit = 1 << u.tile_index
            existingKeys = {_route_key(r) for r in action.routes}
            newRoutes: typing.List[RouteCandidate] = []
            for suffix in destSuffixes:
                # Forbid U-turns / loops: u must not already sit on the
                # v->contact suffix chain.
                if suffix.visited_mask & uBit:
                    continue
                newDepth = 1 + suffix.depth
                if newDepth > suffix.deadline:
                    continue
                # u -> v must not retreat down a masked branch's own path or
                # fall back downstream of the contact — the same rule the
                # backward search applies to pred -> cur, scoped to
                # suffix.branch_mask.
                retreats = False
                branchMask = suffix.branch_mask
                for bIdx, stepMap in enumerate(branchStepMaps):
                    if branchMask and not ((branchMask >> bIdx) & 1):
                        continue
                    uStep = stepMap.get(u.tile_index)
                    if uStep is None:
                        continue
                    vStep = stepMap.get(v.tile_index)
                    contactStep = stepMap.get(suffix.contact_tile.tile_index)
                    if ((vStep is not None and vStep > uStep)
                            or (contactStep is not None and contactStep > uStep)):
                        retreats = True
                        break
                if retreats:
                    continue
                # Exact 1-step transition prepending u before v (v becomes an
                # intermediate tile): mirror _build_backward_routes' cur/pred
                # math with cur = v = suffix.tile and pred = u.
                needOnCur = suffix.required + 1
                if vIsFriendly:
                    requiredSent = max(1, needOnCur - v.army)
                    adjust = float(v.army)
                elif suffix.depth == 0:
                    requiredSent = 1
                    adjust = 0.0
                else:
                    requiredSent = max(1, v.army + needOnCur)
                    adjust = -float(v.army)
                needOnCurFree = suffix.required_free + 1
                if vIsFriendly:
                    requiredSentFree = needOnCurFree - v.army
                elif suffix.depth == 0:
                    requiredSentFree = needOnCurFree
                else:
                    requiredSentFree = v.army + needOnCurFree
                requiredSentFree = max(1, requiredSentFree)
                newDelta = suffix.delta_army - 1.0 + adjust
                newEcon = suffix.route_econ + routeTileValue(v)
                # Phase-A feasibility: u must be able to send the required army.
                contactEnemy = not self.map.is_tile_friendly(suffix.contact_tile)
                feasible = (u.army - 1 >= requiredSent) or (
                    contactEnemy and newDepth <= 2 and u.army - 1 >= requiredSentFree
                )
                if not feasible:
                    continue
                tiles: typing.List[Tile] = [u]
                node: ReverseSuffix | None = suffix
                while node is not None:
                    tiles.append(node.tile)
                    node = node.next
                if len(tiles) != newDepth + 1:
                    continue
                halfFlags = [action.move_half] + [False] * suffix.depth
                # Phase-C parity: interior hops (v and the suffix's own
                # intermediates) must not abandon a block onto a blocked
                # destination.
                if otherThreatsBlockingTiles:
                    abandonsBlock = False
                    for k in range(1, len(tiles) - 1):
                        holdInfo = otherThreatsBlockingTiles.get(tiles[k])
                        if (holdInfo is not None and holdInfo.amount_needed_to_block > 0
                                and tiles[k + 1] in holdInfo.blocked_destinations):
                            abandonsBlock = True
                            break
                    if abandonsBlock:
                        continue
                # Phase-C parity: a general-sourced continuation must survive
                # every lethal general branch just like a backward route.
                if (u.isGeneral and lethalBranches and interception is not None):
                    probePath = self._build_path_from_tiles(tiles, halfFlags, 0)
                    if not self._is_general_source_intercept_safe(
                            interception,
                            probePath,
                            turnsLeftInCycle,
                            0,
                            lethalBranches,
                    ):
                        continue
                newRoute = RouteCandidate(
                    source=u,
                    tiles=tiles,
                    move_half_flags=halfFlags,
                    depth=newDepth,
                    contact_tile=suffix.contact_tile,
                    deadline=suffix.deadline,
                    route_econ=newEcon,
                    delta_army=newDelta,
                    required=requiredSent,
                    first_move_half=action.move_half,
                )
                key = _route_key(newRoute)
                if key in existingKeys:
                    continue
                existingKeys.add(key)
                newRoutes.append(newRoute)
            if not newRoutes:
                continue

            def turn2Key(route: RouteCandidate) -> int:
                return route.tiles[2].tile_index if len(route.tiles) > 2 else -1

            # Only keep continuations that open a turn-2 fork direction the
            # action's existing routes do not already cover — same-direction
            # duplicates just burn collision-sim budget (t708's 40ms cap).
            existingDirs = {turn2Key(r) for r in action.routes}
            diverseNew = [
                r for r in newRoutes if turn2Key(r) not in existingDirs]
            if not diverseNew:
                continue
            # Best continuation per new turn-2 direction, capped so one
            # first_dest cannot flood the eval budget.
            bestByDir: typing.Dict[int, RouteCandidate] = {}
            for r in sorted(
                    diverseNew,
                    key=lambda r: -routeHeuristic(r, r.first_move_half)):
                d = turn2Key(r)
                if d not in bestByDir:
                    bestByDir[d] = r
            newRoutes = list(bestByDir.values())[:4]
            combined = list(action.routes) + newRoutes
            if len(combined) <= 8:
                action.routes = combined
                continue
            # Bound to 8 by turn-2 direction diversity: keep the best-heuristic
            # route per distinct route.tiles[2] fork direction (tiles[1] is v
            # for every route here, so it cannot discriminate), then fill the
            # remaining slots by descending heuristic.
            ordered = sorted(combined, key=lambda r: -routeHeuristic(r, r.first_move_half))
            kept: typing.List[RouteCandidate] = []
            keptKeys: typing.Set[typing.Tuple[typing.Tuple[int, ...], bool]] = set()
            seenDirs: typing.Set[int] = set()
            for route in ordered:
                direction = turn2Key(route)
                if direction in seenDirs:
                    continue
                seenDirs.add(direction)
                kept.append(route)
                keptKeys.add(_route_key(route))
            for route in ordered:
                if len(kept) >= 8:
                    break
                key = _route_key(route)
                if key not in keptKeys:
                    keptKeys.add(key)
                    kept.append(route)
            action.routes = kept[:8]

    def _enemy_arrive(self, army: int, branch: EnemyBranch, index: int, defenseOverride: int | None = None) -> int:
        """Advance an enemy army from branch.tiles[index-1] onto branch.tiles[index]."""
        if index <= 0 or index >= len(branch.tiles):
            return army
        if army <= 1:
            return 0
        sent = army - 1
        if branch.step_hostile[index]:
            defense = defenseOverride if defenseOverride is not None else branch.step_defense[index]
            if sent <= defense:
                return 0
            newArmy = sent - defense
        else:
            newArmy = sent + int(branch.step_gain[index])
        return newArmy + branch.step_regen[index]

    def _friendly_arrive(
            self,
            army: int,
            dest: Tile,
            moveHalf: bool,
            turn: int,
            departedTrail: typing.Dict[int, int] | None = None,
    ) -> int:
        """Advance a friendly moving army onto a destination tile."""
        if army <= 1:
            return 0
        sent = army // 2 if moveHalf else army - 1
        if sent <= 0:
            return 0
        garrison = dest.army if departedTrail is None else departedTrail.get(dest.tile_index, dest.army)
        if self.map.is_tile_friendly(dest):
            newArmy = sent + garrison
        else:
            if sent <= garrison:
                return 0
            newArmy = sent - garrison
        nowFriendly = self.map.is_tile_friendly(dest) or newArmy > 0
        if nowFriendly:
            regen = 0
            if turn % 50 == 0:
                regen += 1
            if turn % 2 == 0 and (dest.isCity or dest.isGeneral):
                regen += 1
            newArmy += regen
        return newArmy

    def _simulate_enemy_residual_damage(
            self,
            branch: EnemyBranch,
            startIndex: int,
            startArmy: int,
            vacatedFriendlyArmy: typing.Dict[int, int] | None = None,
    ) -> float:
        """Damage dealt by a weakened enemy continuing strictly after startIndex."""
        if startArmy <= 0 or startIndex < 0 or startIndex >= len(branch.tiles) - 1:
            return 0.0
        army = startArmy
        damage = 0.0
        for i in range(startIndex + 1, len(branch.tiles)):
            if i > branch.damage_limit:
                break
            defenseOverride = None
            if vacatedFriendlyArmy is not None:
                tile = branch.tiles[i]
                if tile.tile_index in vacatedFriendlyArmy and self.map.is_tile_friendly(tile):
                    defenseOverride = vacatedFriendlyArmy[tile.tile_index]
            army = self._enemy_arrive(army, branch, i, defenseOverride)
            if army <= 0:
                break
            damage += branch.damage_at_step[i]
        return damage

    def _resolve_attack(self, attackerSent: int, defenderArmy: int) -> typing.Tuple[int, int]:
        """Return (attacker_left, defender_left) for a single simultaneous attack."""
        if attackerSent > defenderArmy:
            return attackerSent - defenderArmy, 0
        return 0, max(0, defenderArmy - attackerSent)

    def _simulate_collision_on_branch(
            self,
            friendly_tiles: typing.List[Tile],
            move_half_flags: typing.List[bool],
            delay: int,
            branch: EnemyBranch,
            turns_left_in_cycle: int,
            friendly_start_army: int | None = None,
            _stepwise_disjoint: bool = False,
    ) -> BranchCollisionResult:
        """Exact collision physics mirroring Sim/MoveResolver move ordering.

        ``_stepwise_disjoint`` is a test-only seam: when True a fully-disjoint
        route runs the original per-step loop instead of the closed-form fast
        path so unit tests can diff the two for field-for-field equivalence.
        """
        result = BranchCollisionResult()
        if len(friendly_tiles) == 0 or len(branch.tiles) == 0:
            return result
        memoKey = (
            tuple(t.tile_index for t in friendly_tiles),
            tuple(bool(h) for h in move_half_flags),
            int(delay),
            branch,
            int(turns_left_in_cycle),
            friendly_start_army,
        )
        cached = self._collision_memo.get(memoKey)
        if cached is not None:
            return cached
        fTiles = list(friendly_tiles)
        # Hoist per-branch attribute/list lookups out of the step loop: this sim
        # performs tens of thousands of tile and damage accesses per turn across
        # the whole intercept set (t708's build_intercept_plans budget).
        bTiles = branch.tiles
        bTilesLen = len(bTiles)
        bDamageAt = branch.damage_at_step
        bStepRegen = branch.step_regen
        bDamageLimit = branch.damage_limit
        bIsKillGeneral = branch.is_kill_general
        fPos = fTiles[0]
        fIdx = 0
        fArmy = friendly_start_army if friendly_start_army is not None else fPos.army
        ePos = bTiles[0]
        eIdx = 0
        eArmy = branch.enemy_army[0] if branch.enemy_army else 0
        # Bound the sim by the routes themselves, never turns_left_in_cycle:
        # once both stacks are parked the remaining steps only regen, and
        # ~37 empty idle steps per sim were 57% of t708's intercept cost.
        maxSteps = min(90, max(len(fTiles) + max(0, delay) + 1, bTilesLen + 1))
        econGained = 0.0
        residualDamage = 0.0
        # Uncollided-run damage bookkeeping: when our route vacates a garrison
        # the enemy branch walks over, static branch.total_damage (which
        # assumed that garrison still stood) under-prices the real damage and
        # the extra surviving enemy army (t885's 10,9->9,9 vacating 103a).
        uncollidedDamage = 0.0
        vacatedHit = False
        enemyPlayer = branch.enemy_player
        friendlyPlayer = self.map.player_index
        teamIds = self.map.team_ids_by_player_index
        frTeam = teamIds[friendlyPlayer]
        enTeam = teamIds[enemyPlayer]
        departedSync = [0]
        departedTrail: typing.Dict[int, int] = {}
        departedTrailPlayer: typing.Dict[int, int] = {}
        # Actual friendly garrisons left behind on tiles our stack vacates
        # (reserve for splits, 1 for full moves); the residual enemy must
        # fight these instead of the stale map garrison (ghost-garrison fix).
        vacatedFriendlyArmy: typing.Dict[int, int] = {}

        def noteVacated(tile: Tile, army: int) -> None:
            if army > 0 and self.map.is_tile_friendly(tile):
                vacatedFriendlyArmy[tile.tile_index] = army

        def syncTrail() -> None:
            while departedSync[0] < eIdx:
                departedIndex = bTiles[departedSync[0]].tile_index
                departedTrail[departedIndex] = 1
                departedTrailPlayer[departedIndex] = enemyPlayer
                departedSync[0] += 1

        def noteRouteArrival(tile: Tile) -> None:
            nonlocal econGained
            econGained += self._route_tile_value(tile, enemyPlayer)

        def arrivalRegen(tile: Tile, turn: int) -> int:
            regen = 0
            if turn % 50 == 0:
                regen += 1
            if turn % 2 == 0 and (tile.isCity or tile.isGeneral):
                regen += 1
            return regen

        def fightTile(sent: int, dstArmy: int, dstPlayer: int, moverPlayer: int) -> typing.Tuple[int, int, int, bool, bool]:
            """Resolve one move onto a tile.

            Returns (dstArmy, dstPlayer, moverOnTile, took, captured): same-team
            destinations reinforce, captures flip ownership, and a bounce leaves
            the defender weakened while the mover keeps its source reserve.
            """
            if dstPlayer >= 0 and teamIds[dstPlayer] == teamIds[moverPlayer]:
                return dstArmy + sent, dstPlayer, dstArmy + sent, True, False
            remaining = dstArmy - sent
            if remaining < 0:
                return -remaining, moverPlayer, -remaining, True, True
            return remaining, dstPlayer, 0, False, False

        def markCollision(step: int, fIndex: int, eIndex: int, contact: Tile, fArmyAt: int, eArmyAt: int) -> None:
            if result.collided:
                return
            result.collided = True
            result.hit_turn = step
            result.friendly_hit_index = fIndex
            result.enemy_hit_index = eIndex
            result.friendly_army_at_intercept = fArmyAt
            result.enemy_physical_army_at_intercept = eArmyAt
            result.contact_tile = contact

        def enemyAdvance(index: int) -> bool:
            """Enemy moves ePos -> bTiles[index]; True when it captures."""
            nonlocal ePos, eIdx, eArmy, uncollidedDamage, vacatedHit
            if eArmy <= 1 or index <= eIdx or index >= bTilesLen:
                return False
            dst = bTiles[index]
            eSent = eArmy - 1
            departedIndex = dst.tile_index
            # The enemy advancing onto a tile we vacated below its static
            # garrison got a free pass the static branch model never priced.
            if (departedIndex in vacatedFriendlyArmy
                    and dst.army > vacatedFriendlyArmy[departedIndex]):
                vacatedHit = True
            dstArmy = vacatedFriendlyArmy.get(
                departedIndex,
                departedTrail.get(departedIndex, dst.army),
            )
            dstPlayer = departedTrailPlayer.get(departedIndex)
            if dstPlayer is None:
                dstPlayer = dst.player
            dArmy, dPlayer, eOn, took, captured = fightTile(eSent, dstArmy, dstPlayer, enemyPlayer)
            if took:
                if captured and index <= bDamageLimit:
                    stepDmg = bDamageAt[index]
                    if stepDmg <= 0.0:
                        stepDmg = self._enemy_capture_value(dst, enemyPlayer, bIsKillGeneral)
                    uncollidedDamage += stepDmg
                eArmy = eOn + bStepRegen[index]
                ePos, eIdx = dst, index
                syncTrail()
                return captured
            eArmy = 1
            return False

        def friendlyAdvance(dst: Tile, dstIdx: int, half: bool, turn: int) -> None:
            """Friendly moves fPos -> dst with sequential combat rules."""
            nonlocal fPos, fIdx, fArmy
            sent = fArmy // 2 if half else fArmy - 1
            if sent <= 0:
                return
            reserve = fArmy - sent
            departedIndex = dst.tile_index
            dstArmy = departedTrail.get(departedIndex, dst.army)
            dstPlayer = departedTrailPlayer.get(departedIndex)
            if dstPlayer is None:
                dstPlayer = dst.player
            if dstPlayer >= 0 and teamIds[dstPlayer] == frTeam:
                # A friendly tile we previously vacated defends with the
                # reserve actually left there, not the stale map garrison.
                dstArmy = vacatedFriendlyArmy.get(departedIndex, dstArmy)
                fArmy = sent + dstArmy + arrivalRegen(dst, turn)
                noteVacated(fPos, reserve)
                fPos, fIdx = dst, dstIdx
                noteRouteArrival(dst)
                return
            dArmy, dPlayer, fOn, took, captured = fightTile(sent, dstArmy, dstPlayer, friendlyPlayer)
            if took:
                fArmy = fOn + arrivalRegen(dst, turn)
                noteVacated(fPos, reserve)
                fPos, fIdx = dst, dstIdx
                noteRouteArrival(dst)
            else:
                # Lost the attack: only the reserve remains at fPos, so the
                # residual enemy must fight that — not the stale map garrison.
                fArmy = reserve
                noteVacated(fPos, reserve)

        # Never auto-lunge onto our own general for len >= 3 threats:
        # stepping onto it is gather-defense reinforcement, not a block, and
        # it fabricated a fake intercept on t194 (16,18 -> 16,17). An
        # already-adjacent kill-general threat (len == 2) may still reinforce.
        # Also never U-turn back onto a tile the route already visited:
        # [7,4, 7,3] lunging 7,3 -> 7,4 fabricates a turn-2 collision on 7,4
        # (zcwaremGI t309).
        routeTileIndices = {t.tile_index for t in fTiles}
        # The lunge is only ever evaluated once the route is finished, i.e.
        # with fPos == fTiles[-1]. When that final tile is neither on nor
        # adjacent to any branch tile its movable set can never contain a
        # branch tile, so the whole lunge probe is dead work on every
        # post-route step (the bulk of t708's remaining sim cost).
        endTileCanReachBranch = fTiles[-1].tile_index in branch.touch_or_adj_index_set
        # Fully disjoint route: no route tile lies on the branch and the final
        # tile is neither on nor adjacent to it, so the friendly stack can never
        # coincide with the enemy (which only ever occupies branch tiles) and
        # can never lunge. Every engagement branch is dead — run only the two
        # independent advances with the same helpers for a bit-identical result
        # while skipping the priority tuples, lunge probe, and dispatch (t708's
        # 105/310 fully-disjoint sims).
        disjointRoute = (
            not endTileCanReachBranch
            and all(t.tile_index not in branch.tile_index_set for t in fTiles)
        )

        def canLunge(target: Tile) -> bool:
            if target.tile_index in routeTileIndices:
                return False
            return not (
                target.isGeneral
                and target.player == self.map.player_index
                and bTilesLen >= 3
            )

        if disjointRoute and not _stepwise_disjoint:
            # Closed-form disjoint route: no fTile lies on the branch and the
            # route end cannot reach it, so the enemy advance is a
            # turn-independent recurrence over the branch tiles (every
            # vacatedFriendlyArmy/engagement lookup provably misses) and the
            # friendly stack only ever walks its own tiles. Run the enemy
            # recurrence once, then step only the friendly route with the same
            # helpers — bit-identical to the interleaved loop while skipping
            # ~bTilesLen enemyAdvance calls and the per-step engagement
            # bookkeeping (t708's fully-disjoint sims).
            if fArmy > 0 and eArmy > 0:
                # Enemy recurrence == enemyAdvance(eIdx + 1) on each active
                # step. eCalls counts the advances so enemyDone(step) is
                # step > eCalls for the shared quiescence break.
                eCalls = 0
                while (eCalls < maxSteps and eIdx < bTilesLen - 1 and eArmy > 1):
                    eNextIdx = eIdx + 1
                    eDst = bTiles[eNextIdx]
                    eSent = eArmy - 1
                    departedIndex = eDst.tile_index
                    dstArmyD = departedTrail.get(departedIndex, eDst.army)
                    dstPlayerD = departedTrailPlayer.get(departedIndex)
                    if dstPlayerD is None:
                        dstPlayerD = eDst.player
                    dArmy, dPlayer, eOn, eTook, eCap = fightTile(
                        eSent, dstArmyD, dstPlayerD, enemyPlayer)
                    if eTook:
                        eArmy = eOn + bStepRegen[eNextIdx]
                        ePos, eIdx = eDst, eNextIdx
                        while departedSync[0] < eIdx:
                            departedIndex2 = bTiles[departedSync[0]].tile_index
                            departedTrail[departedIndex2] = 1
                            departedTrailPlayer[departedIndex2] = enemyPlayer
                            departedSync[0] += 1
                    else:
                        eArmy = 1
                    eCalls += 1
                # Friendly route walk == the disjoint branch of the step loop.
                # eArmy can never reach <= 0 here (enemyAdvance floors it at 1
                # and both armies started > 0), so only fArmy's top-break and
                # the shared quiescence break remain live.
                fStep = 0
                while fStep < maxSteps:
                    fStep += 1
                    if fArmy <= 0:
                        break
                    if (fStep > delay and fIdx + 1 >= len(fTiles)
                            and fStep > eCalls):
                        break
                    if fStep > delay and fArmy > 1 and fIdx + 1 < len(fTiles):
                        flagIndex = fIdx
                        fHalf = (move_half_flags[flagIndex]
                                 if flagIndex < len(move_half_flags) else False)
                        friendlyAdvance(fTiles[fIdx + 1], fIdx + 1, fHalf, self.map.turn + fStep)
                    elif fArmy > 0:
                        fArmy += arrivalRegen(fPos, self.map.turn + fStep)
            # vacatedHit/uncollidedDamage are unreachable on a disjoint route
            # (the enemy never steps on a tile we vacated), so residual damage
            # is the static branch total — same as the uncollided finalization.
            result.enemy_remaining = max(0, eArmy)
            result.residual_damage = branch.total_damage
            result.damage_before_hit = 0.0
            result.blocked_damage = 0.0
            result.route_econ = econGained
            result.friendly_remaining = max(0, fArmy)
            result.friendly_army_at_intercept = fArmy
            result.enemy_physical_army_at_intercept = branch.enemy_army[-1] if branch.enemy_army else 0
            result.enemy_trail_tiles = (
                max(0, bTilesLen - 1)
                if fPos.tile_index in branch.touch_or_adj_index_set else 0
            )
            result.contact_tile = bTiles[-1]
            result.hit_turn = 1000
            self._collision_memo[memoKey] = result
            return result

        for step in range(1, maxSteps + 1):
            if eArmy <= 0 or fArmy <= 0:
                break
            simTurn = self.map.turn + step
            if disjointRoute:
                # Bit-identical disjoint fast path: friendly and enemy advance
                # independently (no shared tile can ever be occupied), so skip
                # the engagement flags, priority ordering, and lunge probe that
                # provably cannot fire. Same helpers, same per-step calls.
                dFMoving = False
                dFHalf = False
                dFNext = fPos
                dFNextIdx = fIdx
                if step > delay and fArmy > 1 and fIdx + 1 < len(fTiles):
                    dFNextIdx = fIdx + 1
                    dFNext = fTiles[dFNextIdx]
                    dFMoving = True
                    flagIndex = dFNextIdx - 1
                    dFHalf = move_half_flags[flagIndex] if flagIndex < len(move_half_flags) else False
                dEMoving = eIdx < bTilesLen - 1 and eArmy > 1
                if (step > delay and fIdx + 1 >= len(fTiles)
                        and not dFMoving and not dEMoving):
                    break
                if dFMoving:
                    friendlyAdvance(dFNext, dFNextIdx, dFHalf, simTurn)
                elif fArmy > 0:
                    fArmy += arrivalRegen(fPos, simTurn)
                if dEMoving:
                    enemyAdvance(eIdx + 1)
                continue
            # This step's moves: the friendly stack takes one route step (or a
            # concrete one-step lunge once its route is finished); the enemy takes
            # its next branch step while it still has an army that can move.
            fMoving = False
            fHalf = False
            fNext = fPos
            fNextIdx = fIdx
            if step > delay and fArmy > 1:
                if fIdx + 1 < len(fTiles):
                    fNextIdx = fIdx + 1
                    fNext = fTiles[fNextIdx]
                    fMoving = True
                    flagIndex = fNextIdx - 1
                    fHalf = move_half_flags[flagIndex] if flagIndex < len(move_half_flags) else False
                elif (endTileCanReachBranch
                        and eIdx < bTilesLen - 1 and eArmy > 1 and not fPos.isGeneral):
                    lunge: Tile | None = None
                    if (not self.map.has_slippery
                            and canLunge(bTiles[eIdx])
                            and bTiles[eIdx] in fPos.movable):
                        lunge = bTiles[eIdx]
                    elif (canLunge(bTiles[eIdx + 1])
                            and bTiles[eIdx + 1] in fPos.movable):
                        lunge = bTiles[eIdx + 1]
                    if lunge is not None:
                        fNext = lunge
                        fMoving = True
            eMoving = eIdx < bTilesLen - 1 and eArmy > 1
            eNextIdx = eIdx + 1 if eMoving else eIdx
            eNext = bTiles[eNextIdx] if eMoving else ePos
            if (step > delay
                    and fIdx + 1 >= len(fTiles)
                    and not fMoving
                    and not eMoving):
                # True quiescence: friendly route is finished with no lunge
                # available (the lunge needs a live advancing enemy, which is
                # frozen whenever eMoving is False), the enemy can never move
                # again, and delay has expired. Remaining steps only regen.
                break
            headOn = fMoving and eMoving and fNext is ePos and eNext is fPos
            sameDest = fMoving and eMoving and fNext is eNext and not headOn
            flank = fMoving and fNext is ePos and not headOn
            rearEnd = eMoving and eNext is fPos and not headOn
            # MoveResolver ordering: on non-slippery maps a move whose source is
            # attacked must wait (attacker first); on slippery maps a move onto a
            # vacated source must wait (vacater first); otherwise sort order.
            prioTurn = self.map.turn + step - 1
            fPrio = self.map.player_has_priority_over_other(friendlyPlayer, enemyPlayer, prioTurn)
            ePrio = self.map.player_has_priority_over_other(enemyPlayer, friendlyPlayer, prioTurn)
            fKey = (
                not (fNext.player >= 0 and teamIds[fNext.player] == frTeam),
                fNext.isGeneral,
                -fArmy,
                not fPrio,
            )
            eKey = (
                not (eNext.player >= 0 and teamIds[eNext.player] == enTeam),
                eNext.isGeneral,
                -eArmy,
                not ePrio,
            )
            if not self.map.has_slippery:
                if flank:
                    fFirst = True
                elif rearEnd:
                    fFirst = False
                else:
                    fFirst = fKey < eKey
            else:
                fDep = fMoving and fNext is ePos and eNext is not fPos and not eNext.isGeneral
                eDep = eMoving and eNext is fPos and fNext is not ePos and not fNext.isGeneral
                if fDep != eDep:
                    fFirst = eDep
                else:
                    fFirst = fKey < eKey

            if headOn:
                if fFirst:
                    # Friendly strikes ePos before the enemy can leave.
                    fSent = fArmy // 2 if fHalf else fArmy - 1
                    fReserve = fArmy - fSent
                    noteVacated(fPos, fReserve)
                    markCollision(step, fIdx, eIdx, ePos, fSent, eArmy)
                    dArmy, dPlayer, fOn, fTook, fCaptured = fightTile(fSent, eArmy, enemyPlayer, friendlyPlayer)
                    if fTook:
                        eArmy = 0
                        fArmy = fOn + arrivalRegen(ePos, simTurn)
                        noteVacated(fPos, fReserve)
                        fPos, fIdx = ePos, fNextIdx
                        noteRouteArrival(ePos)
                        result.friendly_remaining = fArmy
                        result.enemy_remaining = 0
                        result.enemy_resume_index = -1
                    else:
                        fArmy = fReserve
                        # The attacking stack died; the reserve back at fPos is
                        # not on the enemy trail and earns no recapture credit.
                        result.friendly_remaining = 0
                        ePosArmy = dArmy
                        if eMoving and ePosArmy > 1:
                            # The weakened enemy still executes its move onto fPos.
                            eSent2 = ePosArmy - 1
                            d2, d2Player, eOnF, eTook2, eCap2 = fightTile(eSent2, fReserve, friendlyPlayer, enemyPlayer)
                            if eTook2:
                                fArmy = 0
                                result.friendly_remaining = 0
                                eArmy = eOnF + bStepRegen[eNextIdx]
                                ePos, eIdx = fPos, eNextIdx
                                result.enemy_remaining = eArmy
                                result.enemy_resume_index = eNextIdx
                                if eCap2 and eNextIdx <= bDamageLimit:
                                    residualDamage += bDamageAt[eNextIdx]
                            else:
                                fArmy = d2
                                noteVacated(fPos, d2)
                                result.friendly_remaining = fArmy
                                # Failed enemy attack: only the immobile 1-army
                                # garrison remains, which can never advance.
                                eArmy = 0
                                result.enemy_remaining = 0
                                result.enemy_resume_index = -1
                        else:
                            eArmy = ePosArmy
                            # A leftover single army is parked forever.
                            result.enemy_remaining = eArmy if eArmy > 1 else 0
                            result.enemy_resume_index = eIdx if eArmy > 1 else -1
                else:
                    # Enemy strikes fPos first; a surviving stack counters ePos.
                    eSent = eArmy - 1
                    markCollision(step, fIdx, eIdx, fPos, fArmy, eArmy)
                    dArmy, dPlayer, eOnF, eTook, eCap = fightTile(eSent, fArmy, friendlyPlayer, enemyPlayer)
                    if eTook:
                        fArmy = 0
                        result.friendly_remaining = 0
                        eArmy = eOnF + bStepRegen[eNextIdx]
                        ePos, eIdx = fPos, eNextIdx
                        result.enemy_remaining = eArmy
                        result.enemy_resume_index = eNextIdx
                        if eCap and eNextIdx <= bDamageLimit:
                            residualDamage += bDamageAt[eNextIdx]
                    else:
                        fSrcArmy = dArmy
                        eArmy = 1
                        # A leftover single army is parked forever — it can
                        # never advance, so it is not an active threat. Keep
                        # eArmy=1 for the counterattack fightTile below.
                        result.enemy_remaining = eArmy if eArmy > 1 else 0
                        result.enemy_resume_index = eIdx if eArmy > 1 else -1
                        fSent2 = fSrcArmy // 2 if fHalf else fSrcArmy - 1
                        if fSent2 > 0:
                            # Counterattack onto the 1-army reserve the enemy left.
                            fReserve2 = fSrcArmy - fSent2
                            d3, d3Player, fOnE, fTook3, fCap3 = fightTile(fSent2, 1, enemyPlayer, friendlyPlayer)
                            if fTook3:
                                eArmy = 0
                                result.enemy_remaining = 0
                                result.enemy_resume_index = -1
                                fArmy = fOnE + arrivalRegen(ePos, simTurn)
                                noteVacated(fPos, fReserve2)
                                fPos, fIdx = ePos, fNextIdx
                                noteRouteArrival(ePos)
                                result.friendly_remaining = fArmy
                            else:
                                eArmy = 0
                                fArmy = fReserve2
                                noteVacated(fPos, fReserve2)
                                result.friendly_remaining = fArmy
                                result.enemy_remaining = 0
                                result.enemy_resume_index = -1
                        else:
                            fArmy = fSrcArmy
                            result.friendly_remaining = fArmy
            elif sameDest:
                # Both moves contest the same destination; sort order resolves them.
                D = fNext
                fSent = fArmy // 2 if fHalf else fArmy - 1
                eSent = eArmy - 1
                fReserve = fArmy - fSent
                noteVacated(fPos, fReserve)
                # The shared destination may have been vacated earlier this
                # sim: defend with the reserve actually left there, not the
                # stale map garrison (t885's 10,9 ghost-garrison double-count).
                dIdx = D.tile_index
                dArmy = vacatedFriendlyArmy.get(dIdx, departedTrail.get(dIdx, D.army))
                dPlayer = departedTrailPlayer.get(dIdx)
                if dPlayer is None:
                    dPlayer = D.player
                fOnD = 0
                eOnD = 0
                fTook = False
                eTook = False
                fCapD = False
                eCapD = False
                if fFirst:
                    dArmy, dPlayer, fOnD, fTook, fCapD = fightTile(fSent, dArmy, dPlayer, friendlyPlayer)
                    dArmy, dPlayer, eOnD, eTook, eCapD = fightTile(eSent, dArmy, dPlayer, enemyPlayer)
                else:
                    dArmy, dPlayer, eOnD, eTook, eCapD = fightTile(eSent, dArmy, dPlayer, enemyPlayer)
                    dArmy, dPlayer, fOnD, fTook, fCapD = fightTile(fSent, dArmy, dPlayer, friendlyPlayer)
                fAt = fSent + (dArmy if (dPlayer >= 0 and teamIds[dPlayer] == frTeam) else 0)
                markCollision(step, fNextIdx, eIdx, D, fAt, eArmy)
                if fTook:
                    if dPlayer >= 0 and teamIds[dPlayer] == frTeam:
                        fArmy = dArmy + arrivalRegen(D, simTurn)
                        noteVacated(fPos, fReserve)
                        fPos, fIdx = D, fNextIdx
                        noteRouteArrival(D)
                    else:
                        fArmy = 0
                else:
                    fArmy = fReserve
                # A lost same-destination attack leaves only the reserve at
                # fPos, which is not on the enemy trail.
                result.friendly_remaining = fArmy if fTook else 0
                if eTook:
                    if dPlayer >= 0 and teamIds[dPlayer] == enTeam:
                        ePos, eIdx = D, eNextIdx
                        eArmy = dArmy + bStepRegen[eNextIdx]
                        result.enemy_resume_index = eNextIdx
                    else:
                        eArmy = 0
                        result.enemy_resume_index = -1
                else:
                    eArmy = 0
                    result.enemy_resume_index = -1
                # sameDest never lets the enemy advance: a leftover single
                # army is parked forever, so it reports as dead (ear<=0).
                # Only the flank-advance path below keeps an honest count —
                # there the enemy actually maneuvered before dropping to 1
                # (t148/t185 vs t386).
                result.enemy_remaining = eArmy if eArmy > 1 else 0
                if eArmy <= 1:
                    result.enemy_resume_index = -1
                if eTook and eCapD and eNextIdx <= bDamageLimit:
                    residualDamage += bDamageAt[eNextIdx]
            elif flank:
                if fFirst or not eMoving:
                    # Friendly strikes ePos before the enemy can leave (or the
                    # enemy is parked at the branch end and cannot leave at all).
                    fSent = fArmy // 2 if fHalf else fArmy - 1
                    fReserve = fArmy - fSent
                    noteVacated(fPos, fReserve)
                    markCollision(step, fNextIdx, eIdx, ePos, fSent, eArmy)
                    dArmy, dPlayer, fOn, fTook, fCaptured = fightTile(fSent, eArmy, enemyPlayer, friendlyPlayer)
                    if fTook:
                        eArmy = 0
                        fArmy = fOn + arrivalRegen(ePos, simTurn)
                        noteVacated(fPos, fReserve)
                        fPos, fIdx = ePos, fNextIdx
                        noteRouteArrival(ePos)
                        result.friendly_remaining = fArmy
                        result.enemy_remaining = 0
                        result.enemy_resume_index = -1
                    else:
                        fArmy = fReserve
                        # The attacking stack died; the reserve back at fPos is
                        # not on the enemy trail and earns no recapture credit.
                        result.friendly_remaining = 0
                        ePosArmy = dArmy
                        if eMoving and ePosArmy > 1:
                            eArmy = ePosArmy
                            if enemyAdvance(eNextIdx) and eNextIdx <= bDamageLimit:
                                residualDamage += bDamageAt[eNextIdx]
                            # A leftover single army is parked forever (resume
                            # -1). When its next step is the lethal target
                            # itself on a kill branch it still threatens the
                            # kill, so keep the honest count (t148); on an
                            # ordinary intermediate step the parked remnant is
                            # dead and reports ear <= 0 (t386).
                            hitLethalTarget = (
                                (branch.is_kill_general or branch.is_kill_city)
                                and eNextIdx >= bTilesLen - 1
                            )
                            result.enemy_remaining = (
                                eArmy if (eArmy > 1 or hitLethalTarget) else 0)
                            result.enemy_resume_index = eIdx if eArmy > 1 else -1
                        else:
                            eArmy = ePosArmy
                            # No enemyAdvance ran (parked or already at 1):
                            # direct immobilization reports the remnant dead.
                            result.enemy_remaining = eArmy if eArmy > 1 else 0
                            result.enemy_resume_index = eIdx if eArmy > 1 else -1
                else:
                    # Slippery: the enemy slips away first and the friendly stack
                    # hits only the 1-army reserve — a trail capture, not a collision.
                    ePosBefore = ePos
                    enemyAdvance(eNextIdx)
                    fSent = fArmy // 2 if fHalf else fArmy - 1
                    fReserve = fArmy - fSent
                    noteVacated(fPos, fReserve)
                    dArmy, dPlayer, fOn, fTook, fCaptured = fightTile(fSent, 1, enemyPlayer, friendlyPlayer)
                    if fTook:
                        fArmy = fOn + arrivalRegen(ePosBefore, simTurn)
                        noteVacated(fPos, fReserve)
                        fPos, fIdx = ePosBefore, fNextIdx
                        noteRouteArrival(ePosBefore)
                    else:
                        fArmy = fReserve
            elif rearEnd:
                if not fMoving:
                    # Parked stack: the enemy attacks it where it sits.
                    eSent = eArmy - 1
                    markCollision(step, fIdx, eIdx, fPos, fArmy, eArmy)
                    dArmy, dPlayer, eOnF, eTook, eCap = fightTile(eSent, fArmy, friendlyPlayer, enemyPlayer)
                    if eTook:
                        fArmy = 0
                        result.friendly_remaining = 0
                        eArmy = eOnF + bStepRegen[eNextIdx]
                        ePos, eIdx = fPos, eNextIdx
                        result.enemy_remaining = eArmy
                        result.enemy_resume_index = eNextIdx
                        if eCap and eNextIdx <= bDamageLimit:
                            residualDamage += bDamageAt[eNextIdx]
                    else:
                        fArmy = dArmy
                        result.friendly_remaining = fArmy
                        eArmy = 0
                        result.enemy_remaining = 0
                        result.enemy_resume_index = -1
                elif fFirst:
                    # Slippery: the friendly stack vacates first and the enemy
                    # hits only the reserve it left behind.
                    fIdxBefore = fIdx
                    vacated = fPos
                    vacatedArmy = fArmy - (fArmy // 2 if fHalf else fArmy - 1)
                    friendlyAdvance(fNext, fNextIdx, fHalf, simTurn)
                    eSent = eArmy - 1
                    markCollision(step, fIdxBefore, eIdx, vacated, vacatedArmy, eArmy)
                    dArmy, dPlayer, eOnV, eTook2, eCap2 = fightTile(eSent, vacatedArmy, friendlyPlayer, enemyPlayer)
                    if eTook2:
                        eArmy = eOnV + bStepRegen[eNextIdx]
                        ePos, eIdx = vacated, eNextIdx
                        result.enemy_remaining = eArmy
                        result.enemy_resume_index = eNextIdx
                        if eCap2 and eNextIdx <= bDamageLimit:
                            residualDamage += bDamageAt[eNextIdx]
                    else:
                        eArmy = 0
                        result.enemy_remaining = 0
                        result.enemy_resume_index = -1
                else:
                    # Enemy strikes fPos before the friendly stack can leave.
                    eSent = eArmy - 1
                    markCollision(step, fIdx, eIdx, fPos, fArmy, eArmy)
                    dArmy, dPlayer, eOnF, eTook, eCap = fightTile(eSent, fArmy, friendlyPlayer, enemyPlayer)
                    if eTook:
                        fArmy = 0
                        result.friendly_remaining = 0
                        eArmy = eOnF + bStepRegen[eNextIdx]
                        ePos, eIdx = fPos, eNextIdx
                        result.enemy_remaining = eArmy
                        result.enemy_resume_index = eNextIdx
                        if eCap and eNextIdx <= bDamageLimit:
                            residualDamage += bDamageAt[eNextIdx]
                    else:
                        fSrcArmy = dArmy
                        eArmy = 0
                        result.enemy_remaining = 0
                        result.enemy_resume_index = -1
                        fArmy = fSrcArmy
                        friendlyAdvance(fNext, fNextIdx, fHalf, simTurn)
                        result.friendly_remaining = fArmy
            else:
                # No engagement: both sides advance independently.
                if fMoving:
                    friendlyAdvance(fNext, fNextIdx, fHalf, simTurn)
                elif fArmy > 0:
                    fArmy += arrivalRegen(fPos, simTurn)
                if eMoving:
                    enemyAdvance(eNextIdx)
            if result.collided:
                break

        if not result.collided:
            # branch.total_damage assumes every static garrison still stood.
            # When our route vacated a garrison the enemy walked over, price
            # the real per-step captures plus the extra surviving enemy army's
            # remaining-cycle recapture damage instead (t885's 10,9->9,9).
            actualDamage = branch.total_damage
            if vacatedHit:
                actualDamage = max(actualDamage, uncollidedDamage)
                staticEndArmy = branch.enemy_army[-1] if branch.enemy_army else 0
                extraEnemyArmy = max(0, eArmy - staticEndArmy)
                if extraEnemyArmy > 0:
                    remCycleTurns = max(0, turns_left_in_cycle - eIdx)
                    extraCycleTiles = min(remCycleTurns, extraEnemyArmy // 2)
                    actualDamage += (
                        extraCycleTiles * RECAPTURE_VALUE
                        + 0.35 * max(0, extraEnemyArmy - 2 * extraCycleTiles)
                    )
            result.enemy_remaining = max(0, eArmy)
            result.residual_damage = actualDamage
            result.damage_before_hit = 0.0
            result.blocked_damage = 0.0
            result.route_econ = econGained
            result.friendly_remaining = max(0, fArmy)
            result.friendly_army_at_intercept = fArmy
            result.enemy_physical_army_at_intercept = branch.enemy_army[-1] if branch.enemy_army else 0
            # Only a route whose final tile lands on or adjacent to the
            # branch can walk onto its freshly-captured trail; a distant
            # uncollided route earns no phantom recapture credit (t290/t291/
            # t341/t233's away-moving stacks claiming rc=8-12).
            result.enemy_trail_tiles = (
                max(0, bTilesLen - 1)
                if fPos.tile_index in branch.touch_or_adj_index_set else 0
            )
            result.contact_tile = bTiles[-1]
            result.hit_turn = 1000
            self._collision_memo[memoKey] = result
            return result
        # The stack's final resting tile defends with its live army, not the
        # stale map garrison, for any residual enemy steps that reach it.
        if fArmy > 0:
            noteVacated(fPos, fArmy)
        if result.enemy_remaining > 0 and result.enemy_resume_index >= 0:
            residualDamage += self._simulate_enemy_residual_damage(
                branch, result.enemy_resume_index, result.enemy_remaining, vacatedFriendlyArmy)
        elif result.enemy_remaining > 0 and result.enemy_resume_index < 0:
            residualDamage += self._simulate_enemy_residual_damage(
                branch, result.enemy_hit_index, result.enemy_remaining, vacatedFriendlyArmy)
        result.residual_damage = residualDamage
        result.damage_before_hit = branch.cum_damage[result.enemy_hit_index] if 0 <= result.enemy_hit_index < len(branch.cum_damage) else 0.0
        result.blocked_damage = max(0.0, branch.total_damage - (result.damage_before_hit + result.residual_damage))
        result.route_econ = econGained
        result.enemy_trail_tiles = max(0, bTilesLen - 1 - max(0, result.enemy_resume_index if result.enemy_resume_index >= 0 else result.enemy_hit_index))
        result.friendly_remaining = max(0, result.friendly_remaining)
        result.enemy_remaining = max(0, result.enemy_remaining)
        self._collision_memo[memoKey] = result
        return result

    def _get_result_of_executing_paths_to_intercept_point(
            self,
            interception: ArmyInterception,
            best_enemy_threat: ThreatObj,
            interceptPath: Path,
            turnsLeftInCycle: int
    ) -> InterceptCollisionResult:
        """Public collision certificate used by BotDefense; delegates to the unified simulator."""
        originalCycleTurns = turnsLeftInCycle
        threatInfo = None
        for info in interception.threat_values:
            if info.threat is best_enemy_threat:
                threatInfo = info
                break
        if threatInfo is None:
            threatInfo = ThreatValueInfo(best_enemy_threat, 0.0, max(1, best_enemy_threat.path.length), set())
        branch = self._simulate_enemy_branch(best_enemy_threat, threatInfo, max(turnsLeftInCycle, best_enemy_threat.path.length + 1))
        delay = interceptPath.requiredDelay
        friendlyTiles = interceptPath.tileList
        halfFlags: typing.List[bool] = []
        node = interceptPath.start
        while node is not None and node.next is not None:
            halfFlags.append(node.move_half)
            node = node.next
        collision = self._simulate_collision_on_branch(
            friendlyTiles,
            halfFlags,
            delay,
            branch,
            turnsLeftInCycle,
        )
        hitIndex = collision.enemy_hit_index if collision.enemy_hit_index >= 0 else max(0, len(branch.nodes) - 1)
        enemyNode = branch.nodes[hitIndex] if 0 <= hitIndex < len(branch.nodes) else branch.nodes[-1]
        turnsLeft = originalCycleTurns - collision.hit_turn if collision.collided else originalCycleTurns - min(len(friendlyTiles) - 1, len(branch.tiles) - 1)
        friendlyArmyAtIntercept = collision.friendly_army_at_intercept
        tailTile = best_enemy_threat.path.tail.tile
        if tailTile in friendlyTiles[1:] and self.map.is_tile_friendly(tailTile):
            # threatValue already deducted the tail garrison; don't charge it
            # twice against the reaching army.
            friendlyArmyAtIntercept = max(0, friendlyArmyAtIntercept - tailTile.army)
        return InterceptCollisionResult(
            turns_left=turnsLeft,
            friendly_army_at_intercept=friendlyArmyAtIntercept,
            best_case_intercept_turn=collision.hit_turn if collision.collided else 1000,
            worst_case_intercept_turn=collision.hit_turn if collision.collided else 1000,
            enemy_intercept_point_node=enemyNode,
            enemy_physical_army_at_intercept=collision.enemy_physical_army_at_intercept,
        )

    def _get_value_of_threat_blocked(
            self,
            interception: ArmyInterception,
            interceptPath: Path,
            best_enemy_threat_info: ThreatValueInfo,
            turnsLeftInCycle: int,
    ) -> typing.Tuple[Tile, float, int, int, int, int]:
        """Compatibility wrapper returning the legacy blocked-value tuple."""
        collisionResult = self._get_result_of_executing_paths_to_intercept_point(
            interception,
            best_enemy_threat_info.threat,
            interceptPath,
            turnsLeftInCycle,
        )
        branch = self._simulate_enemy_branch(best_enemy_threat_info.threat, best_enemy_threat_info, turnsLeftInCycle)
        friendlyTiles = interceptPath.tileList
        halfFlags: typing.List[bool] = []
        node = interceptPath.start
        while node is not None and node.next is not None:
            halfFlags.append(node.move_half)
            node = node.next
        branchCollision = self._simulate_collision_on_branch(
            friendlyTiles,
            halfFlags,
            interceptPath.requiredDelay,
            branch,
            turnsLeftInCycle,
        )
        enInterceptPointTile = collisionResult.enemy_intercept_point_node.tile
        econBlocked = branchCollision.blocked_damage
        enemyRemaining = branchCollision.enemy_remaining if branchCollision.collided else max(0, branch.enemy_army[-1])
        enemyIntercepted = branchCollision.enemy_physical_army_at_intercept if branchCollision.collided else 0
        return (
            enInterceptPointTile,
            econBlocked,
            enemyRemaining,
            enemyIntercepted,
            collisionResult.best_case_intercept_turn,
            collisionResult.worst_case_intercept_turn,
        )

    def _is_general_source_intercept_safe(
            self,
            interception: ArmyInterception,
            path: Path,
            turnsLeftInCycle: int,
            requiredDelay: int,
            lethalBranches: typing.List[EnemyBranch] | None = None,
    ) -> bool:
        """Route-level general safety against every lethal general branch."""
        source = path.start.tile if path.start is not None else None
        if source is None or not source.isGeneral or requiredDelay or path.start.next is None:
            return True
        if lethalBranches is None:
            lethalBranches = [
                b for b in self._build_enemy_branches(interception.threat_values, max(turnsLeftInCycle, 30))
                if b.is_kill_general
            ]
        if len(lethalBranches) == 0:
            return True
        halfFlags: typing.List[bool] = []
        node = path.start
        while node is not None and node.next is not None:
            halfFlags.append(node.move_half)
            node = node.next
        for branch in lethalBranches:
            simTurns = max(turnsLeftInCycle, len(branch.tiles))
            collision = self._simulate_collision_on_branch(
                path.tileList,
                halfFlags,
                0,
                branch,
                simTurns,
            )
            if not collision.collided:
                return False
            if collision.enemy_remaining <= 0:
                continue
            resumeIndex = collision.enemy_resume_index if collision.enemy_resume_index >= 0 else collision.enemy_hit_index
            army = collision.enemy_remaining
            for i in range(resumeIndex + 1, len(branch.tiles)):
                army = self._enemy_arrive(army, branch, i)
                if army <= 0:
                    break
            if army > 0:
                return False
        return True

    def _action_leaves_general_dead(
            self,
            evals: typing.Dict[int, ActionBranchEval],
            branches: typing.List[EnemyBranch],
    ) -> bool:
        """True when a general-sourced action still loses a kill-general branch.

        Vacating home is only legal when every lethal branch is actually
        stopped: the enemy must be dead (enemy_remaining <= 0) or reduced to a
        survivor that deals less than a general capture (< 9.0 residual).
        """
        return any(
            b.is_kill_general
            and evals[i].enemy_remaining > 0
            and (not evals[i].collision.collided
                 or evals[i].collision.residual_damage >= 9.0)
            for i, b in enumerate(branches)
        )

    @staticmethod
    def _exposes_conditional_general_kill(
            evals: typing.Dict[int, ActionBranchEval],
            branches: typing.List[EnemyBranch],
    ) -> bool:
        """True when the action vacates a conditional-flank general kill.

        A conditional flank only becomes lethal because we moved its blocker
        off the tile; an action that does exactly that — the enemy survives
        and the branch's damage spikes past its static baseline to a
        general-capture level — must be rejected outright (t337's 15,11->14,11,
        t136's chase-around-obstacle).
        """
        return any(
            b.conditional_flank
            and b.is_kill_general
            and evals[i].enemy_remaining > 0
            and evals[i].total_enemy_damage >= 9.0
            and evals[i].total_enemy_damage > b.total_damage + 1.0
            for i, b in enumerate(branches)
        )

    def _hold_is_lethal_safe(
            self,
            holdEvals: typing.Dict[int, ActionBranchEval],
            actionEvals: typing.Dict[int, ActionBranchEval],
            branches: typing.List[EnemyBranch],
    ) -> bool:
        """HOLD counts as lethal-safe when it kills the threat outright or is
        no worse than the immediate move on that branch — an immediate move
        that also leaves the enemy alive (t885's 103-vs-133) must not force
        an early lunge."""
        return all(
            (not branch.is_kill_general)
            or (
                holdEvals[i].collision.collided
                and (
                    holdEvals[i].enemy_remaining <= 0
                    or (
                        holdEvals[i].enemy_remaining <= actionEvals[i].enemy_remaining + 2
                        and holdEvals[i].total_enemy_damage <= actionEvals[i].total_enemy_damage + 0.5
                    )
                )
            )
            for i, branch in enumerate(branches)
        )

    @staticmethod
    def _hold_suppresses_immediate(
            holdBlockedValue: float,
            blocked: float,
            safeAgainstLethal: bool,
            holdAvgBlocked: float,
            avgBlocked: float,
            holdMinimaxValue: float,
            actionMinimaxValue: float,
            actFailsLethalSavedByHold: bool = False,
            moveHalf: bool = False,
            holdAvgMinimax: float = 0.0,
            actAvgMinimax: float = 0.0,
            holdValue: float = 0.0,
            immediateValue: float = 0.0,
    ) -> bool:
        """True when a delayed HOLD should suppress this immediate action.

        Lethal-save dominance: a lethal-safe HOLD always suppresses an
        immediate that fails a lethal general/city branch the HOLD saves —
        holdAvgBlocked must never protect that (t337's vacate-the-blocker
        full move dying on the conditional kill-general flank).

        Dominated half-split: a half-split burns Turn 0 (worth
        RECAPTURE_VALUE) AND halves our stack, so when HOLD is lethal-safe,
        ties the worst-case minimax, and is meaningfully better on the
        average minimax while blocking within RECAPTURE_VALUE of the split,
        the split is dominated and HOLD suppresses it (t337). A split that
        strictly improves the worst-case minimax still goes through (t342).

        Otherwise the HOLD must match the immediate on the conservative
        blocked floor AND on the unconditional average blocked —
        safeAgainstLethal already covers every lethal branch, so a delay that
        blocks strictly less on average is never a safe suppression (t233's
        avg-miss) — and it must improve the worst-branch minimax, dominate a
        zero-blocked immediate, or win a minimax tie on holdValue. The
        holdValue tie-break lets a HOLD that merely TIES the worst-case
        minimax (e.g. on a shared uncatchable retreat branch) still suppress
        the immediate when its value is decisively better — on t337,
        HOLD(15,11) ties HALF(15,11->14,11) on B4 (-2.2 vs -2.2) yet is +9.5
        better on holdValue (34.64 vs 25.14); without this the half-split
        fires and re-merges next turn."""
        if safeAgainstLethal and actFailsLethalSavedByHold:
            return True
        if (moveHalf and safeAgainstLethal
                and holdMinimaxValue >= actionMinimaxValue - 0.05
                and holdAvgMinimax > actAvgMinimax + 0.5
                and holdBlockedValue + RECAPTURE_VALUE >= blocked - 0.1
                and holdAvgBlocked + RECAPTURE_VALUE >= avgBlocked - 0.1):
            return True
        return (
            holdBlockedValue >= blocked - 0.1
            and safeAgainstLethal
            and holdAvgBlocked >= avgBlocked - 0.1
            and (
                holdMinimaxValue > actionMinimaxValue + 0.05
                or (holdMinimaxValue >= actionMinimaxValue - 0.05
                    and holdValue > immediateValue + 0.5)
                or (holdBlockedValue > blocked + 0.5 and blocked <= 0.1)
            )
        )

    def _hold_kills_all_lethal(
            self,
            holdEvals: typing.Dict[int, ActionBranchEval],
            holdDefenseEvals: typing.List[ActionBranchEval],
            branches: typing.List[EnemyBranch],
    ) -> bool:
        """A del1 HOLD is certifiable only when every lethal branch collided
        and no defense-branch enemy survives (enemy_remaining == 0 everywhere)."""
        lethalBranches = [b for b in branches if b.is_kill_general or b.is_kill_city]
        if len(lethalBranches) == 0:
            return True
        everyLethalCollided = all(
            holdEvals[i].collision.collided
            for i, b in enumerate(branches)
            if b.is_kill_general or b.is_kill_city
        )
        return everyLethalCollided and max(
            (ev.enemy_remaining for ev in holdDefenseEvals), default=0) <= 0

    def _hold_intercepts_before_kill_deadline(
            self,
            holdEvals: typing.Dict[int, ActionBranchEval],
            branches: typing.List[EnemyBranch],
    ) -> bool:
        """A del1 HOLD must reach every kill-general branch strictly before the
        threat lands on our general — delaying past the kill turn is fatal even
        when the delayed intercept eventually wins (t437)."""
        return all(
            holdEvals[i].collision.hit_turn < b.threat.turns
            for i, b in enumerate(branches)
            if b.is_kill_general and b.threat is not None
        )

    def _hold_lethal_no_worse_than(
            self,
            holdEvals: typing.Dict[int, ActionBranchEval],
            branches: typing.List[EnemyBranch],
            refEvals: typing.Dict[int, ActionBranchEval],
    ) -> bool:
        """A del1 HOLD is lethal-safe when every lethal branch collided and is
        no worse than the reference immediate evals — the same +2/+0.5
        tolerance _hold_is_lethal_safe uses, extended to kill-city branches.
        Needed when even the immediate cannot kill the threat (t885's
        103-vs-131): an equally-safe delay must stay emittable."""
        return all(
            (not (b.is_kill_general or b.is_kill_city))
            or (
                holdEvals[i].collision.collided
                and (
                    holdEvals[i].enemy_remaining <= 0
                    or (
                        holdEvals[i].enemy_remaining <= refEvals[i].enemy_remaining + 2
                        and holdEvals[i].total_enemy_damage <= refEvals[i].total_enemy_damage + 0.5
                    )
                )
            )
            for i, b in enumerate(branches)
        )

    def _hold_lethal_certified(
            self,
            holdEvals: typing.Dict[int, ActionBranchEval],
            branches: typing.List[EnemyBranch],
            holdDefenseEvals: typing.List[ActionBranchEval],
            refEvals: typing.Dict[int, ActionBranchEval] | None,
            depth: int,
    ) -> bool:
        """Whether a del1 HOLD is lethal-safe on the lethal branches.

        With a reference immediate AND a one-step commit, HOLD only needs to
        be no worse than it on lethal branches (t885: the immediate cannot
        kill the 131-stack either, so an equal delayed trade is legal).
        Deeper commits and missing references keep the strict
        kill-everything certification — a 10-step del1 that leaves ear=37
        alive is not a defense (t370)."""
        if not any(b.is_kill_general or b.is_kill_city for b in branches):
            return True
        if refEvals is not None and depth <= 1:
            return self._hold_lethal_no_worse_than(holdEvals, branches, refEvals)
        return self._hold_kills_all_lethal(holdEvals, holdDefenseEvals, branches)

    @staticmethod
    @staticmethod
    def _coupled_branch_econ(
            evals: typing.Dict[int, ActionBranchEval],
            rc: int,
            unconditionalIndices: typing.List[int],
            baselineDamage: float,
            branchCount: int,
    ) -> float:
        """Coupled per-branch conservative econ for a recapture budget rc.

        Eliminates the double-pessimism bug where a single min(blk) from
        one branch was paired with a different branch's min(rc): the
        unconditional AVERAGE and the all-branch MINIMAX are each computed
        with the SAME per-branch (blocked + route_econ + capped recap)
        term, then the option claims the weaker of the two — so it can
        never exceed either bound (t290/t72/t339)."""
        avgTotal = (
            sum(
                evals[i].blocked_damage
                + evals[i].route_econ
                + min(rc, evals[i].recap_turns) * RECAPTURE_VALUE
                for i in unconditionalIndices)
            / len(unconditionalIndices)
        )
        minimaxTotal = min(
            (baselineDamage - evals[i].total_enemy_damage)
            + evals[i].route_econ
            + min(rc, evals[i].recap_turns) * RECAPTURE_VALUE
            for i in range(branchCount)
        )
        return min(minimaxTotal, avgTotal)

    @staticmethod
    def _minimax_score(ev: ActionBranchEval, delayTurns: int, branchCount: int = 2) -> float:
        """Turn-cost-aware comparison score for HOLD-vs-commit decisions.

        effectiveTurns is the wall-clock turns the route spends: a >=2-step
        march pays depth + delay floored at the actual contact turn, while a
        <=1-step commit spends only its own depth — turn 1 is spent elsewhere
        on the map, so a delayed 1-step still only costs one route turn and a
        HOLD that the enemy meets a turn later is not charged for it (t885).
        The old `contact_turn - delayTurns` term gave every multi-step route
        arriving >=1 turn early a free +0.50 HOLD bonus, suppressing
        immediates and emitting spurious del1 HOLDs (t518/t521/t136).
        The delay itself earns +0.25 only for a collided 1-step commit on a
        multi-branch board (t885); surviving enemy army is penalized so a
        stronger kill wins ties.
        """
        if not ev.collision.collided and delayTurns > 0:
            # An uncollided branch (e.g. an enemy retreat neither HOLD nor the
            # immediate catches) leaves a delayed start's turn 1 spent
            # productively elsewhere on the map: do not charge delayTurns as
            # route turns. When the delay clipped round-end recapture turns
            # below what the surviving stack could still farm, credit the
            # productive free turn so it offsets the clipped recapture (t337's
            # uncatchable B4). Collided branches are untouched (t518/t521/
            # t136/t885).
            effectiveTurns = ev.candidate.depth
            armyCap = max(0, (ev.collision.friendly_remaining - 1) // 2)
            freeTurnOffset = (
                (RECAPTURE_VALUE - 1.2) * delayTurns
                if ev.recap_turns < armyCap
                else 0.0
            )
        else:
            if ev.candidate.depth <= 1:
                effectiveTurns = max(ev.candidate.depth, ev.contact_turn - delayTurns)
            else:
                effectiveTurns = max(ev.candidate.depth + delayTurns, ev.contact_turn)
            freeTurnOffset = 0.0
        # The delay tie-break only applies to 1-step adjacent commits: a stack
        # already on the contact tile deals identical damage now or next turn,
        # so waiting is free insurance (t885). A >=2-step approach gains
        # nothing from sitting still — HOLD must win on real payoff only, or
        # BotDefense skips defending threats it should meet (v7's +0.25 let
        # multi-step HOLDs suppress approaches -> DEFENSE INTERCEPT SAID
        # DELAYED x47). Single-branch boards get no delay bonus at all: with
        # nothing else to cover, waiting never hedges (t518).
        delayBonus = (
            0.25 * delayTurns
            if ev.collision.collided and ev.candidate.depth <= 1 and branchCount >= 2
            else 0.0
        )
        return (
            -ev.total_enemy_damage
            + ev.route_econ
            + ev.recap_turns * (RECAPTURE_VALUE - 1.2)
            - 0.5 * effectiveTurns
            - 0.03 * ev.enemy_remaining
            + delayBonus
            + freeTurnOffset
        )

    def _continuation_rank_key(
            self,
            ev: ActionBranchEval,
            branch: EnemyBranch,
            delay: int,
            branchCount: int,
    ) -> typing.Tuple[int, int, float]:
        """Lexicographic continuation ranking for route selection.

        A route that stops a lethal branch always beats one that lets it land
        (t885: an uncollided counter-farm with high recapture must not outrank
        the collided intercept that saves the general). Within lethal and
        non-lethal tiers a substantive collision beats an uncollided
        counter-farm, while a worthless 1-army tap cannot hijack a genuine
        trail farm; _minimax_score then breaks ties by damage, turn cost,
        surviving enemy army, and recapture.
        """
        isLethal = branch.is_kill_general or branch.is_kill_city
        if isLethal:
            stopsLethal = 1 if (
                ev.enemy_remaining <= 0
                or (branch.is_kill_general and ev.collision.residual_damage < 9.0)
                or (branch.is_kill_city
                    and ev.collision.residual_damage < OWNED_CITY_CAP_VALUE_BONUS)
            ) else 0
        else:
            stopsLethal = 1
        baseEnemy = branch.enemy_army[0] if branch.enemy_army else 0
        substantiveHit = 1 if (
            ev.collision.collided
            and (ev.blocked_damage > 0.0
                 or (baseEnemy > 0
                     and baseEnemy - ev.enemy_remaining >= max(5, baseEnemy // 4)))
        ) else 0
        return (stopsLethal, substantiveHit, self._minimax_score(ev, delay, branchCount))

    def _route_recapture_turns(
            self,
            collision: BranchCollisionResult,
            candidate: RouteCandidate,
            branch: EnemyBranch,
            turnsLeftInCycle: int,
            enemyPlayer: int,
            delay: int = 0,
            cheap: bool = False,
    ) -> int:
        """Bounded post-intercept recapture turns for one action/branch eval."""
        if collision.friendly_remaining <= 1:
            return 0
        arrivedOnEnemyGround = collision.collided or (
            candidate.contact_tile is not None
            and self.map.is_tile_on_team_with(candidate.contact_tile, enemyPlayer)
        )
        if not arrivedOnEnemyGround:
            return 0
        # Wall-clock contact turn: an uncollided route arrives at depth +
        # delay, not raw depth — otherwise HOLD gets a phantom +1 recapture
        # turn over an immediate move on the same route (t290/t291/t341/t233).
        contactTurn = (collision.hit_turn if collision.collided
                       else candidate.depth + max(0, delay))
        armyCap = max(0, (collision.friendly_remaining - 1) // 2)
        roundCap = max(0, turnsLeftInCycle - contactTurn)
        if armyCap <= 0:
            # friendly_remaining <= 2 can never recapture; skip the BFS.
            return 0
        if cheap:
            # Upper bound used while ranking routes; the winning route gets the
            # exact contiguous-capacity bound afterwards.
            return int(max(0, min(roundCap, armyCap)))
        cap = min(roundCap, armyCap)
        if collision.enemy_trail_tiles >= cap:
            # The surviving enemy trail alone saturates the recapture cap, so
            # the contiguous-component bound cannot lower the result — skip
            # the BFS entirely (t708 stays under the 40ms budget).
            return int(max(0, cap))
        contiguousCap = self._recapture_capacity_bound(candidate, enemyPlayer, armyCap) + collision.enemy_trail_tiles
        return int(max(0, min(roundCap, armyCap, contiguousCap)))

    def _recapture_capacity_bound(
            self,
            candidate: RouteCandidate,
            enemyPlayer: int,
            armyCap: int,
    ) -> int:
        """Memoized get_contiguous_target_recapture_capacity for this plan call.

        The BFS result is min(componentCapacity, limit) where the component
        capacity does not depend on the limit, so one capped query per route
        serves every armyCap: cached = min(C, 25), returned as
        min(armyCap, cached). Exact whenever armyCap <= 25 or the round cap
        binds first (roundCap <= turnsLeftInCycle is almost always <= 25).

        The model function only reads the route's tail tile and which of its
        tiles are already on the target team — friendly intermediate tiles
        are never inspected — so routes sharing a tail and the same
        enemy-owned tile set share one BFS (t708: many actions converge on
        the same contact tile).
        """
        if len(candidate.tiles) == 0:
            return 0
        tail = candidate.tiles[-1]
        pathTargetKey = tuple(sorted(
            t.tile_index for t in candidate.tiles
            if self.map.is_tile_on_team_with(t, enemyPlayer)))
        key = (
            self.map.turn,
            tail.tile_index,
            pathTargetKey,
            enemyPlayer,
        )
        cached = self._recap_capacity_memo.get(key)
        if cached is None:
            cached = get_contiguous_target_recapture_capacity(
                self.map, candidate.tiles, enemyPlayer, 25)
            self._recap_capacity_memo[key] = cached
        return min(armyCap, cached)

    def _evaluate_candidate_against_branch(
            self,
            candidate: RouteCandidate,
            branch: EnemyBranch,
            turnsLeftInCycle: int,
            delayOverride: int | None = None,
            startArmyOverride: int | None = None,
            forceHalfFirst: bool | None = None,
            cheapRecap: bool = False,
    ) -> ActionBranchEval:
        """Evaluate one concrete route against one enemy branch."""
        halfFlags = list(candidate.move_half_flags)
        if forceHalfFirst is not None and len(halfFlags) > 0:
            halfFlags[0] = forceHalfFirst
        collision = self._simulate_collision_on_branch(
            candidate.tiles,
            halfFlags,
            delayOverride if delayOverride is not None else 0,
            branch,
            turnsLeftInCycle,
            friendly_start_army=startArmyOverride,
        )
        achievedEcon = collision.route_econ
        recapTurns = self._route_recapture_turns(
            collision, candidate, branch, turnsLeftInCycle, branch.enemy_player,
            delay=delayOverride or 0, cheap=cheapRecap)
        # Total enemy damage = what it dealt before the hit plus everything it
        # still deals after; equals branch.total_damage when never intercepted.
        totalEnemyDamage = collision.damage_before_hit + collision.residual_damage
        payoff = achievedEcon + recapTurns * RECAPTURE_VALUE - totalEnemyDamage
        # Wall-clock arrival turn: an uncollided route still pays its delay
        # offset, so a split reserve (turn 0 spent splitting) cannot steal it
        # for free the way raw depth did (t337's ACT-vs-HOLD tie).
        contactTurn = (collision.hit_turn if collision.collided
                       else candidate.depth + max(0, delayOverride or 0))
        cityBonus = 0.0
        # City contestation is priced by the caller through opponentTracker when available; keep a small deterministic bonus here.
        return ActionBranchEval(
            collision=collision,
            candidate=candidate,
            payoff=payoff,
            recap_turns=recapTurns,
            contact_turn=contactTurn,
            route_econ=achievedEcon,
            residual_damage=collision.residual_damage,
            total_enemy_damage=totalEnemyDamage,
            blocked_damage=collision.blocked_damage,
            friendly_remaining=collision.friendly_remaining,
            enemy_remaining=collision.enemy_remaining,
            base_len=candidate.depth,
        )

    @staticmethod
    def _select_diverse_source_routes(
            sourceRoutes: typing.List[RouteCandidate],
            maxRoutes: int = 6,
    ) -> typing.List[RouteCandidate]:
        """Direction-diverse subset of heuristic-sorted source routes.

        Long multi-step routes in one direction must not evict the short
        direct intercepts in every other direction, or HOLD loses sight of
        branches reachable only sideways (t342). The input must already be
        sorted by descending route heuristic so first-seen order encodes rank.
        maxRoutes=6 (was 4) keeps econ-rich trails like t337's
        [(15,11),(15,10),(14,10),(14,9)] (d=3, ec=4.2) in HOLD's route pool.
        """
        if len(sourceRoutes) <= maxRoutes:
            return list(sourceRoutes)
        byDirection: typing.Dict[int, typing.List[RouteCandidate]] = {}
        directionOrder: typing.List[int] = []
        for route in sourceRoutes:
            key = route.tiles[1].tile_index if len(route.tiles) > 1 else -1
            if key not in byDirection:
                byDirection[key] = []
                directionOrder.append(key)
            byDirection[key].append(route)
        selected: typing.List[RouteCandidate] = []
        selectedIds: typing.Set[typing.Tuple[typing.Tuple[int, ...], bool]] = set()

        def add(route: RouteCandidate) -> None:
            routeKey = _route_key(route)
            if routeKey not in selectedIds:
                selectedIds.add(routeKey)
                selected.append(route)

        # Pass 1: the shortest route in each direction — every 1-step direct
        # intercept is guaranteed a slot (ties keep the first-seen, i.e.
        # highest-heuristic, route of that depth).
        pass1Keys: typing.Set[typing.Tuple[typing.Tuple[int, ...], bool]] = set()
        for key in directionOrder:
            shortest = min(byDirection[key], key=lambda r: r.depth)
            add(shortest)
            pass1Keys.add(_route_key(shortest))
        # Pass 2: the highest-heuristic route in each direction (routes[0] is
        # first-seen under the heuristic sort) when it differs from Pass 1,
        # then the highest-route_econ route in the direction so econ-rich
        # trails the heuristic under-ranks still reach HOLD/split-reserve
        # evaluation (t337).
        for key in directionOrder:
            if len(selected) >= maxRoutes:
                break
            add(byDirection[key][0])
            if len(selected) >= maxRoutes:
                break
            econBest = max(byDirection[key], key=lambda r: r.route_econ)
            add(econBest)
        # Guarantee the single globally-highest route_econ route survives
        # direction competition: a globally econ-rich trail must reach
        # HOLD's pool even when its own direction's heuristic/econ slots went
        # to other routes (t337's (15,11)->(15,10)->(14,10)->(14,9)). Fill a
        # free slot, else evict only a non-Pass-1 route — the shortest
        # per-direction intercepts are never evicted.
        bestEcon = max(sourceRoutes, key=lambda r: (r.route_econ, -r.depth))
        if bestEcon.route_econ > 0.0 and _route_key(bestEcon) not in selectedIds:
            if len(selected) < maxRoutes:
                add(bestEcon)
            else:
                evictIdx = -1
                evictEcon: float | None = None
                for idx, route in enumerate(selected):
                    if _route_key(route) in pass1Keys:
                        continue
                    if evictEcon is None or route.route_econ < evictEcon:
                        evictEcon = route.route_econ
                        evictIdx = idx
                if evictIdx >= 0 and evictEcon is not None and bestEcon.route_econ > evictEcon:
                    selectedIds.discard(_route_key(selected[evictIdx]))
                    selected[evictIdx] = bestEcon
                    selectedIds.add(_route_key(bestEcon))
        # Pass 3: guarantee the small evaluation floor, bounded by maxRoutes.
        floor = min(3, len(sourceRoutes))
        if len(selected) < floor:
            for route in sourceRoutes:
                if len(selected) >= maxRoutes or len(selected) >= floor:
                    break
                add(route)
        return selected

    def _evaluate_first_action_against_branch(
            self,
            action: FirstAction,
            branch: EnemyBranch,
            turnsLeftInCycle: int,
            routesBySource: typing.Dict[int, typing.List[RouteCandidate]],
            branchCount: int = 2,
            branchIndex: int = -1,
            reserveEvalCache: typing.Dict[
                typing.Tuple[int, int],
                typing.Tuple[ActionBranchEval | None, typing.Tuple[int, int, float] | None],
            ] | None = None,
    ) -> ActionBranchEval:
        """Pick the best continuation for a first action against one branch."""
        best: ActionBranchEval | None = None
        bestKey: typing.Tuple[int, int, float] | None = None
        routes = action.routes

        def rankKey(ev: ActionBranchEval, delay: int) -> typing.Tuple[int, int, float]:
            # Lethal-stop and substantive-hit tiers dominate before the
            # delay-aware minimax, so a collided general-save is never
            # outranked by an uncollided high-recapture counter-farm (t885).
            return self._continuation_rank_key(ev, branch, delay, branchCount)

        if action.move_half:
            for route in routes:
                movingHalfFlags = list(route.move_half_flags)
                if len(movingHalfFlags) > 0:
                    movingHalfFlags[0] = True
                movingCandidate = RouteCandidate(
                    source=route.source,
                    tiles=route.tiles,
                    move_half_flags=movingHalfFlags,
                    depth=route.depth,
                    contact_tile=route.contact_tile,
                    deadline=route.deadline,
                    route_econ=route.route_econ,
                    delta_army=route.delta_army,
                    required=route.required,
                    first_move_half=True,
                )
                ev = self._evaluate_candidate_against_branch(
                    movingCandidate,
                    branch,
                    turnsLeftInCycle,
                    delayOverride=0,
                    startArmyOverride=route.source.army,
                    forceHalfFirst=True,
                )
                key = rankKey(ev, 0)
                if bestKey is None or key > bestKey:
                    bestKey = key
                    best = ev
            # The stationary reserve half can continue in ANY direction from the
            # source on turn 2, not just the moving half's first destination.
            # Like HOLD, only the strongest few continuations can win it — the
            # passed list is already direction-diverse and bounded (<= maxRoutes).
            # The reserve army and route pool depend only on (source, branch),
            # so every move_half action from the same source re-derives the
            # identical best — cache it per (source, branchIndex) (t708).
            reserveBest: ActionBranchEval | None = None
            reserveBestKey: typing.Tuple[int, int, float] | None = None
            cacheKey = (action.source.tile_index, branchIndex)
            useCache = reserveEvalCache is not None and branchIndex >= 0
            if useCache and cacheKey in reserveEvalCache:
                reserveBest, reserveBestKey = reserveEvalCache[cacheKey]
            else:
                reserve = action.source.army - (action.source.army // 2)
                for alt in routesBySource.get(action.source.tile_index, []):
                    ev = self._evaluate_candidate_against_branch(
                        alt,
                        branch,
                        turnsLeftInCycle,
                        delayOverride=1,
                        startArmyOverride=reserve,
                        forceHalfFirst=False,
                    )
                    # The split already spent turn 0 moving the other half, so the
                    # stationary reserve does not get HOLD's turn-0 delay discount
                    # or delayBonus — rank it at delay 0 like a real commit (t337).
                    key = rankKey(ev, 0)
                    if reserveBestKey is None or key > reserveBestKey:
                        reserveBestKey = key
                        reserveBest = ev
                if useCache:
                    reserveEvalCache[cacheKey] = (reserveBest, reserveBestKey)
            if reserveBestKey is not None and (bestKey is None or reserveBestKey > bestKey):
                bestKey = reserveBestKey
                best = reserveBest
        else:
            for route in routes:
                ev = self._evaluate_candidate_against_branch(
                    route,
                    branch,
                    turnsLeftInCycle,
                    delayOverride=0,
                    startArmyOverride=route.source.army,
                    forceHalfFirst=False,
                )
                key = rankKey(ev, 0)
                if bestKey is None or key > bestKey:
                    bestKey = key
                    best = ev
        if best is None:
            # Split actions without a concrete route still get a conservative zero eval.
            dummyTiles = [action.source, action.first_dest]
            dummyCandidate = RouteCandidate(
                source=action.source,
                tiles=dummyTiles,
                move_half_flags=[action.move_half],
                depth=1,
                contact_tile=action.first_dest,
                deadline=1,
                route_econ=0.0,
                delta_army=0.0,
                required=1,
                first_move_half=action.move_half,
            )
            best = self._evaluate_candidate_against_branch(
                dummyCandidate,
                branch,
                turnsLeftInCycle,
                delayOverride=0,
                startArmyOverride=action.source.army,
                forceHalfFirst=action.move_half,
            )
        return best

    def _evaluate_hold_against_branch(
            self,
            source: Tile,
            sourceRoutes: typing.List[RouteCandidate],
            branch: EnemyBranch,
            turnsLeftInCycle: int,
            branchCount: int = 2,
    ) -> ActionBranchEval:
        """Evaluate HOLD(source): wait one turn, then take the best route for this branch."""
        best: ActionBranchEval | None = None
        bestKey: typing.Tuple[int, int, float] | None = None

        def rankKey(ev: ActionBranchEval) -> typing.Tuple[int, int, float]:
            return self._continuation_rank_key(ev, branch, 1, branchCount)

        # sourceRoutes arrives as a direction-diverse, heuristic-bounded list
        # (see _select_diverse_source_routes); HOLD evaluates all of them so a
        # multi-step route cluster in one direction cannot hide another's.
        for route in sourceRoutes:
            ev = self._evaluate_candidate_against_branch(
                route,
                branch,
                turnsLeftInCycle,
                delayOverride=1,
                startArmyOverride=source.army,
                forceHalfFirst=False,
            )
            key = rankKey(ev)
            if bestKey is None or key > bestKey:
                bestKey = key
                best = ev
        if best is None:
            dummyCandidate = RouteCandidate(
                source=source,
                tiles=[source],
                move_half_flags=[],
                depth=0,
                contact_tile=source,
                deadline=0,
                route_econ=0.0,
                delta_army=0.0,
                required=1,
                first_move_half=False,
            )
            best = self._evaluate_candidate_against_branch(
                dummyCandidate,
                branch,
                turnsLeftInCycle,
                delayOverride=1,
                startArmyOverride=source.army,
                forceHalfFirst=False,
            )
        return best

    @staticmethod
    def _marginal_lethal_stripped(
            branches: typing.List[EnemyBranch],
            evals: typing.Dict[int, ActionBranchEval]) -> int:
        """Army OUR intercept stripped at the collision point only.

        b.enemy_army[0] - enemy_remaining also counted natural
        tile-capture attrition the enemy picked up en route (garrisons
        already sitting on the contact tile), letting a move that left
        MORE enemy army and MORE damage still pass stopsLethal (zcwaremGI
        t309). Measure the marginal drop from the army baseline at the
        hit/resume index instead, and only when the route actually
        collided while still inflicting no more total damage than the
        un-intercepted branch would have.
        """
        stripped = []
        for i, b in enumerate(branches):
            if not ((b.is_kill_general or b.is_kill_city)
                    and not b.conditional_flank
                    and b.enemy_army
                    and evals[i].collision.collided
                    and evals[i].total_enemy_damage <= b.total_damage + 1e-6
                    and evals[i].collision.friendly_army_at_intercept
                    >= max(10, b.enemy_army[0] // 3)):
                continue
            refIdx = (evals[i].collision.enemy_resume_index
                      if evals[i].collision.enemy_resume_index >= 0
                      else evals[i].collision.enemy_hit_index)
            baselineAtHit = (b.enemy_army[refIdx]
                             if 0 <= refIdx < len(b.enemy_army)
                             else b.enemy_army[0])
            stripped.append(max(0, baselineAtHit - evals[i].enemy_remaining))
        return max(stripped, default=0)

    @staticmethod
    def _branch_lethal_saved(branch: EnemyBranch, ev: ActionBranchEval) -> bool:
        """True when the eval's collision genuinely saves a lethal branch.

        A collision that lands after the enemy already reached the lethal
        tile cannot claim the save: the lethal target is always the branch's
        last tile and enemy_hit_index is the enemy's branch position at the
        collision, so enemy_hit_index at/past the final index means the
        capture is already paid.
        """
        if branch.conditional_flank:
            return False
        if not (branch.is_kill_general or branch.is_kill_city):
            return False
        if not ev.collision.collided:
            return False
        # The lethal target is always the branch's last tile, and
        # enemy_hit_index is the enemy's branch position at the collision.
        # Reaching the final index means the enemy already sits on the
        # lethal tile — the capture is paid and no later intercept can claim
        # the save. Collisions before that index (including the contested
        # approach onto the lethal tile) still count when they stop the
        # enemy: dead, or residual below the capture cost.
        lethalIndex = len(branch.tiles) - 1
        if ev.collision.enemy_hit_index >= lethalIndex:
            return False
        threshold = 9.0 if branch.is_kill_general else OWNED_CITY_CAP_VALUE_BONUS
        return (ev.enemy_remaining <= 0
                or ev.collision.residual_damage < threshold)

    def _get_intercept_plan_options(
            self,
            interception: ArmyInterception,
            turnsLeftInCycle: int,
            opponentTracker: OpponentTracker,
            otherThreatsBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None = None,
            includeNonMiddlestPositiveDepthFallback: bool = False,
            relaxedSearchDirection: bool = False,
    ) -> typing.Dict[int, InterceptionOptionInfo]:
        """Unified stage-3/4/5 engine: backward routes, collision sim, and 1-ply minimax."""
        branches = self._build_enemy_branches(interception.threat_values, turnsLeftInCycle)
        if len(branches) == 0:
            return {}
        # Collision results are only valid within this plan call: branch objects
        # are rebuilt every call, so stale entries can never collide across plans.
        self._collision_memo = {}
        self._recap_capacity_memo = {}
        maxDepth = self._branch_search_depth(branches, turnsLeftInCycle)

        # Lightweight choke population for rendering/debug compatibility.
        chokes: typing.Dict[Tile, InterceptPointTileInfo] = {}
        for branch in branches:
            limit = min(len(branch.tiles) - 1, maxDepth)
            for t in range(1, limit + 1):
                tile = branch.tiles[t]
                if tile in chokes:
                    continue
                chokes[tile] = InterceptPointTileInfo(tile, t, 0, 1, 0)
        interception.common_intercept_chokes = chokes
        interception.middlest_intercept_tiles = set(chokes.keys())

        routes = self._build_backward_routes(
            interception,
            branches,
            maxDepth,
            turnsLeftInCycle,
            otherThreatsBlockingTiles,
        )
        if len(routes) == 0:
            return {}
        actions = self._build_first_actions(
            routes, branches, interception, otherThreatsBlockingTiles, turnsLeftInCycle)
        if len(actions) == 0:
            return {}

        # Per-source route lists (heuristic-sorted) let split reserves and HOLD
        # evaluations consider every direction from a source, not one choke.
        routesBySource: typing.Dict[int, typing.List[RouteCandidate]] = {}
        for route in routes:
            routesBySource.setdefault(route.source.tile_index, []).append(route)
        maxEnemyArmy = max((b.enemy_army[0] for b in branches if b.enemy_army), default=1)

        def sourceRouteHeuristic(route: RouteCandidate) -> float:
            sentFromSrc = (route.source.army // 2) if route.first_move_half else (route.source.army - 1)
            arrivingArmy = sentFromSrc + route.delta_army
            return (
                route.route_econ
                + 0.15 * min(max(0.0, arrivingArmy), float(maxEnemyArmy))
                + 0.02 * max(0.0, arrivingArmy - maxEnemyArmy)
                - 0.15 * route.depth
            )

        for sourceRoutes in routesBySource.values():
            sourceRoutes.sort(key=lambda r: -sourceRouteHeuristic(r))

        # Direction-diverse per-source route lists for HOLD and split-reserve
        # evaluation: a cluster of high-econ multi-step routes in one direction
        # must not evict the short direct intercepts in the others (t342).
        diverseRoutesBySource: typing.Dict[int, typing.List[RouteCandidate]] = {
            srcIndex: self._select_diverse_source_routes(srcRoutes)
            for srcIndex, srcRoutes in routesBySource.items()
        }

        # Conditional flanks only exist because we might vacate their
        # blocker — they are not credible unconditional enemy branches, so
        # the damage baseline, average-blocked bound, and recapture floors
        # are computed over the unconditional set only (t337). They DO still
        # count in maxEnemyDamage: vacating a lethal blocker spikes it and
        # the conservative bound collapses on its own.
        unconditionalIndices = [
            i for i, b in enumerate(branches) if not b.conditional_flank
        ]
        if len(unconditionalIndices) == 0:
            unconditionalIndices = list(range(len(branches)))
        baselineDamage = max(branches[i].total_damage for i in unconditionalIndices)
        bestThreatIndex = next(
            (i for i, b in enumerate(branches) if b.threat is interception.best_enemy_threat.threat),
            None,
        )
        # Defense certification scope: when lethal general/city branches exist
        # (INCLUDING conditional_flank ones — vacating a lethal blocker must
        # still mark wct=1000), the defense report covers ONLY those lethal
        # branches. A non-lethal ThreatType.Econ best_enemy_threat must never
        # be mixed into lethal wct/ear certification (t233's 5,5->4,5 caught
        # both kill-general branches yet got stamped wct=1000/ear=34 because
        # best_enemy_threat was an eastward Econ dodge). With no lethal
        # branches, fall back to the best-threat branch, then all branches.
        lethalIndices = [
            i for i, b in enumerate(branches)
            if b.is_kill_general or b.is_kill_city
        ]
        if len(lethalIndices) > 0:
            defenseIndices = lethalIndices
        elif bestThreatIndex is not None:
            defenseIndices = [bestThreatIndex]
        else:
            defenseIndices = list(range(len(branches)))

        actionEvals: typing.Dict[typing.Tuple[int, int, bool], typing.Dict[int, ActionBranchEval]] = {}
        actionBlocked: typing.Dict[typing.Tuple[int, int, bool], float] = {}
        actionValue: typing.Dict[typing.Tuple[int, int, bool], float] = {}
        actionMinimax: typing.Dict[typing.Tuple[int, int, bool], float] = {}
        # Stationary split-reserve evals are identical across every move_half
        # action sharing a (source, branch): cache them once per pair (t708).
        reserveEvalCache: typing.Dict[
            typing.Tuple[int, int],
            typing.Tuple[ActionBranchEval | None, typing.Tuple[int, int, float] | None],
        ] = {}

        for action in actions:
            key = (action.source.tile_index, action.first_dest.tile_index, action.move_half)
            evals: typing.Dict[int, ActionBranchEval] = {}
            for branchIndex, branch in enumerate(branches):
                ev = self._evaluate_first_action_against_branch(
                    action, branch, turnsLeftInCycle, diverseRoutesBySource,
                    len(branches), branchIndex=branchIndex,
                    reserveEvalCache=reserveEvalCache)
                evals[branchIndex] = ev
            actionEvals[key] = evals
            # Conservative bound: never claim more blocked damage than the
            # average across credible unconditional branches, and never more
            # than the minimax worst-case residual (t337/t240).
            maxEnemyDamage = max(ev.total_enemy_damage for ev in evals.values())
            minimaxBlocked = max(0.0, baselineDamage - maxEnemyDamage)
            avgBlocked = (
                sum(evals[i].blocked_damage for i in unconditionalIndices)
                / len(unconditionalIndices)
            )
            blocked = min(minimaxBlocked, avgBlocked)
            minPayoff = min(ev.payoff for ev in evals.values())
            baseLen = min(ev.base_len for ev in evals.values()) if evals else 1
            value = baselineDamage + minPayoff - 0.06 * baseLen
            actionBlocked[key] = blocked
            actionValue[key] = value
            actionMinimax[key] = min(
                self._minimax_score(ev, 0, len(branches)) for ev in evals.values())

        def isGenuineTrailRecapture(ev: ActionBranchEval) -> bool:
            """A damaging threat line the route physically reaches and can farm.

            A collided route only qualifies when it actually blocked damage —
            a slippery tap that reduces nothing is a failed intercept, not a
            recapture (t144's blk=0.0 tap). An uncollided route must be a deep
            trail farm: 1-2 tile captures belong to FlowExpansion, not
            ArmyInterceptor.
            """
            if baselineDamage <= 0.0:
                return False
            if ev.collision.collided:
                return ev.blocked_damage > 0.0
            # Uncollided trail recapture must be a genuine corridor farm:
            # depth>=3 needs >=2 recap turns, while a depth==2 walk-through
            # (t441's 11,10->11,9->11,8 into the vacated 61-army corridor)
            # needs >=3 so shallow grabs still belong to FlowExpansion.
            return (
                ev.collision.friendly_remaining > 1
                and ((ev.candidate.depth >= 3 and ev.recap_turns >= 2)
                     or (ev.candidate.depth == 2 and ev.recap_turns >= 3))
            )

        def actionPassesValueGates(
                evals: typing.Dict[int, ActionBranchEval],
                value: float,
                blocked: float,
        ) -> bool:
            """Replicates the per-action value gates for a candidate action key."""
            # An action that vacates a conditional-flank general kill is never
            # a valid intercept, regardless of what it saves elsewhere.
            if self._exposes_conditional_general_kill(evals, branches):
                return False
            # savesLethal mirrors the emission-side split: only an
            # unconditional lethal branch the action actually saves (enemy
            # dead, or residual below a general/city capture) counts — a
            # conditional flank or a mere damage chip must not inflate the
            # gate (t337).
            savesLethalGate = max(
                (evals[i].blocked_damage for i, b in enumerate(branches)
                 if (b.is_kill_general or b.is_kill_city)
                 and not b.conditional_flank
                 and evals[i].collision.collided
                 and (evals[i].enemy_remaining <= 0
                      or (b.is_kill_general and evals[i].collision.residual_damage < 9.0)
                      or (b.is_kill_city and evals[i].collision.residual_damage < OWNED_CITY_CAP_VALUE_BONUS))),
                default=0.0,
            )
            lethalStrippedGate = self._marginal_lethal_stripped(branches, evals)
            stopsLethalGate = savesLethalGate > 0.0 or lethalStrippedGate >= 10
            if value <= 0.0 and not stopsLethalGate:
                return False
            collidedAnyGate = any(ev.collision.collided for ev in evals.values())
            trailValueGate = any(ev.recap_turns > 0 for ev in evals.values())
            if not collidedAnyGate and not trailValueGate:
                return False
            suicidalTapGate = blocked <= 0.0 and all(
                ev.friendly_remaining <= 0 and ev.route_econ <= 0.0 for ev in evals.values())
            if suicidalTapGate and not stopsLethalGate:
                return False
            if baselineDamage <= 0.0:
                return False
            worstEvGate = min(evals.values(), key=lambda ev: ev.payoff)
            if blocked <= 0.0 and not isGenuineTrailRecapture(worstEvGate) and not stopsLethalGate:
                return False
            return True

        # HOLD comparison per source — skip weak fringe sources that produced
        # no viable immediate action and aren't among the strongest eight, so
        # the per-source 4xN HOLD sims stay cheap (t708 budget).
        holdBySource: typing.Dict[int, typing.Dict[int, ActionBranchEval]] = {}
        holdValue: typing.Dict[int, float] = {}
        holdBlocked: typing.Dict[int, float] = {}
        holdMinimax: typing.Dict[int, float] = {}
        holdAvgMinimax: typing.Dict[int, float] = {}
        sources = sorted({a.source for a in actions}, key=lambda t: t.tile_index)
        viableSourceIds = {
            action.source.tile_index
            for action in actions
            if actionPassesValueGates(
                actionEvals[(action.source.tile_index, action.first_dest.tile_index, action.move_half)],
                actionValue[(action.source.tile_index, action.first_dest.tile_index, action.move_half)],
                actionBlocked[(action.source.tile_index, action.first_dest.tile_index, action.move_half)],
            )
        }
        topArmySourceIds = {
            t.tile_index
            for t in sorted(sources, key=lambda t: -t.army)[:4]
        }
        # A single-branch board never hedges via HOLD — there is no second
        # threat to cover while the stack waits — so skip the per-source HOLD
        # sims entirely (t708 budget).
        holdSources = sources if len(branches) >= 2 else []
        for source in holdSources:
            if (source.tile_index not in viableSourceIds
                    and source.tile_index not in topArmySourceIds):
                continue
            evals: typing.Dict[int, ActionBranchEval] = {}
            for branchIndex, branch in enumerate(branches):
                evals[branchIndex] = self._evaluate_hold_against_branch(
                    source, diverseRoutesBySource.get(source.tile_index, []), branch,
                    turnsLeftInCycle, len(branches))
            holdBySource[source.tile_index] = evals
            maxEnemyDamage = max(ev.total_enemy_damage for ev in evals.values())
            minimaxBlocked = max(0.0, baselineDamage - maxEnemyDamage)
            avgBlocked = (
                sum(evals[i].blocked_damage for i in unconditionalIndices)
                / len(unconditionalIndices)
            )
            holdBlocked[source.tile_index] = min(minimaxBlocked, avgBlocked)
            minPayoff = min(ev.payoff for ev in evals.values())
            baseLen = min(ev.base_len for ev in evals.values()) if evals else 1
            holdValue[source.tile_index] = baselineDamage + minPayoff - 0.06 * baseLen
            holdMinimax[source.tile_index] = min(
                self._minimax_score(ev, 1, len(branches)) for ev in evals.values())
            # Average worst-branch minimax over the unconditional branches —
            # the dominated-half-split comparison in _hold_suppresses_immediate.
            holdAvgMinimax[source.tile_index] = (
                sum(self._minimax_score(evals[i], 1, len(branches))
                    for i in unconditionalIndices)
                / len(unconditionalIndices)
            )

        def holdEmissionParts(
                srcIndex: int,
                evals: typing.Dict[int, ActionBranchEval],
                refEvals: typing.Dict[int, ActionBranchEval] | None = None,
        ) -> typing.Optional[typing.Tuple[ActionBranchEval, typing.List[ActionBranchEval], float, float]]:
            """Shared del1-HOLD eligibility: returns (bestHoldEv,
            holdDefenseEvals, holdEconValue, holdEffBlocked) only when a HOLD
            option from this source would actually be emitted. Suppression
            must never kill an immediate move for a HOLD that cannot itself
            be emitted.
            refEvals is the best immediate action's per-branch evals for the
            lethal no-worse-than comparison; strict kill-all applies without it."""
            if not evals:
                return None
            # HOLD gets the same savesLethal parity as an immediate action:
            # a delayed start that saves a kill-general/city branch earns the
            # blocked credit even when an unrelated unconditional branch
            # (t337's retreating B4) leaves the aggregate holdBlocked at 0 —
            # still bounded by the unconditional average so it stays
            # conservative.
            holdAvgBlocked = (
                sum(evals[i].blocked_damage for i in unconditionalIndices)
                / len(unconditionalIndices)
            )
            holdSavesLethalBlocked = max(
                (evals[i].blocked_damage for i, b in enumerate(branches)
                 if self._branch_lethal_saved(b, evals[i])),
                default=0.0,
            )
            if holdSavesLethalBlocked > 0.0:
                holdEffBlocked = max(
                    holdBlocked[srcIndex],
                    min(holdAvgBlocked, holdSavesLethalBlocked))
                holdEffValue = max(holdValue[srcIndex], holdEffBlocked)
            else:
                holdEffBlocked = holdBlocked[srcIndex]
                holdEffValue = holdValue[srcIndex]
            # A delayed start is only certifiable when it actually blocks
            # damage: blk==0 HOLDs told BotDefense to skip real defenses and
            # got generals/cities killed (t370, t121).
            if holdEffBlocked <= 0.0 or holdEffValue <= 0.0:
                return None
            # Defense report covers the defenseIndices scope (lethal branches
            # when any exist, else best-threat, else all) — never a non-lethal
            # Econ best_enemy_threat mixed into lethal certification (t233).
            holdDefenseEvals = [evals[i] for i in defenseIndices]
            holdDefenseCollided = [ev for ev in holdDefenseEvals if ev.collision.collided]
            holdCollided = [ev for ev in evals.values() if ev.collision.collided]
            # A delayed start is only certifiable when it actually collides
            # with at least one defense branch — a HOLD that only wins on an
            # econ branch while every lethal/general branch runs free is not a
            # defense (preserves the t370/t121 blk==0 guard). The collision
            # gate is on holdDefenseCollided specifically: on t337, HOLD(15,11)
            # collided with and killed 5/6 branches including ALL 3 defense
            # branches B0,B1,B2, yet a global min(payoff) pick landed on
            # uncatchable north-retreat B4 (collided==False) and dropped the
            # HOLD entirely.
            if len(holdDefenseCollided) == 0:
                return None
            # The representative eval mirrors the immediate-action repEv pick:
            # the best-threat collision when it is in scope and engaged, else
            # the cheapest defense-branch collision — never an uncollided econ
            # branch that merely farmed recapture turns (t337).
            if (bestThreatIndex is not None
                    and bestThreatIndex in defenseIndices
                    and evals[bestThreatIndex].collision.collided):
                bestHoldEv = evals[bestThreatIndex]
            else:
                bestHoldEv = min(holdDefenseCollided, key=lambda ev: ev.payoff)
            if not self._hold_lethal_certified(
                    evals, branches, holdDefenseEvals, refEvals,
                    bestHoldEv.candidate.depth):
                # Never certify a delay that leaves a lethal threat alive.
                return None
            if not self._hold_intercepts_before_kill_deadline(evals, branches):
                # A delayed start that lands after the general-kill deadline is
                # fatal even when the intercept itself eventually wins.
                return None
            if not routesBySource.get(srcIndex):
                return None
            # Eligibility prices the coupled conservative econ at the deepest
            # guaranteed recapture budget (t290/t72/t339).
            holdMaxRecap = max(evals[i].recap_turns for i in unconditionalIndices)
            holdEconValue = self._coupled_branch_econ(
                evals, holdMaxRecap, unconditionalIndices, baselineDamage,
                len(branches))
            if holdEconValue <= 0.0:
                return None
            return bestHoldEv, holdDefenseEvals, holdEconValue, holdEffBlocked

        # Emit options, suppressing premature commits that HOLD beats outright.
        optionsByDist: typing.Dict[int, InterceptionOptionInfo] = {}
        bestImmediateValue: typing.Dict[int, float] = {}
        bestImmediateBlocked: typing.Dict[int, float] = {}
        bestImmediateMinimax: typing.Dict[int, float] = {}
        bestActionValueBySource: typing.Dict[int, float] = {}
        bestActionEvalsBySource: typing.Dict[int, typing.Dict[int, ActionBranchEval]] = {}
        for action in actions:
            key = (action.source.tile_index, action.first_dest.tile_index, action.move_half)
            if action.move_half:
                # A half-split is pointless when the full-move twin scores the
                # same and survives the same value gates (t194 -z> splits).
                fullKey = (action.source.tile_index, action.first_dest.tile_index, False)
                if (fullKey in actionMinimax
                        and actionMinimax[fullKey] >= actionMinimax[key] - 0.05
                        and actionPassesValueGates(
                            actionEvals[fullKey], actionValue[fullKey], actionBlocked[fullKey])):
                    continue
            evals = actionEvals[key]
            # An action that vacates a conditional-flank general kill exposes
            # the general to a branch that only becomes lethal because we moved
            # its blocker — never a valid intercept (t337 15,11->14,11, t136).
            if self._exposes_conditional_general_kill(evals, branches):
                continue
            # Moving the general is illegal when it still loses a kill-general
            # branch: vacating home while the enemy captures the general is
            # never a valid intercept, even when stopsLethal would fire
            # (t393 16,8->15,8, t194 16,17->16,16).
            if action.source.isGeneral and self._action_leaves_general_dead(evals, branches):
                continue
            value = actionValue[key]
            blocked = actionBlocked[key]
            # Conservative aggregates over unconditional branches: the
            # reported econ may only claim the WORST unconditional route's
            # econ/recapture, never the best branch's fantasy (t337).
            avgBlocked = (
                sum(evals[i].blocked_damage for i in unconditionalIndices)
                / len(unconditionalIndices)
            )
            consRouteEcon = min(evals[i].route_econ for i in unconditionalIndices)
            consRecapTurns = min(evals[i].recap_turns for i in unconditionalIndices)
            # Lethal general/city trades are certified even when aggregate
            # value looks poor, but savesLethal and partial lethalStripped
            # are priced separately: only a branch the action actually SAVES
            # (enemy dead, or residual below a general/city capture) may
            # claim its blocked damage, and even that stays under the
            # unconditional average (t337's vacate-the-blocker spike).
            savesLethalBlocked = max(
                (evals[i].blocked_damage for i, b in enumerate(branches)
                 if self._branch_lethal_saved(b, evals[i])),
                default=0.0,
            )
            lethalStripped = self._marginal_lethal_stripped(branches, evals)
            stopsLethal = savesLethalBlocked > 0.0 or lethalStripped >= 10
            if savesLethalBlocked > 0.0:
                effectiveBlocked = max(blocked, min(avgBlocked, savesLethalBlocked))
            elif lethalStripped >= 10:
                effectiveBlocked = min(avgBlocked, max(blocked, 0.1 * lethalStripped))
                if avgBlocked <= 0.0:
                    # A direct turn-1 slam that collided on EVERY branch with
                    # zero extra damage stripped a real kill-stack but blocked
                    # nothing statically — price the conservative strip
                    # (<=0.1 per army, capped 4.0) so it is not priced as a
                    # worthless 0.05 tap (t432's 11,11->11,12 killing a 71-stack).
                    allTurnOneClean = (
                        all(ev.collision.collided and ev.collision.hit_turn <= 1
                            for ev in evals.values())
                        and all(evals[i].total_enemy_damage <= b.total_damage + 1e-6
                                for i, b in enumerate(branches))
                    )
                    if allTurnOneClean:
                        effectiveBlocked = min(4.0, 0.1 * lethalStripped)
                    else:
                        # Keep the reported damage at 0 when the route has its
                        # own econ, else a 0.05 token so BotDefense still sees
                        # the partial chip without FlowExpansion overvaluing it.
                        effectiveBlocked = 0.0 if consRouteEcon > 0.0 else 0.05
            else:
                effectiveBlocked = blocked
            effectiveValue = max(value, effectiveBlocked) if stopsLethal else value
            if value <= 0.0 and not stopsLethal:
                continue
            collidedAny = any(ev.collision.collided for ev in evals.values())
            trailValue = any(ev.recap_turns > 0 for ev in evals.values())
            if not collidedAny and not trailValue:
                continue
            suicidalTap = blocked <= 0.0 and all(ev.friendly_remaining <= 0 and ev.route_econ <= 0.0 for ev in evals.values())
            if suicidalTap and not stopsLethal:
                continue
            if baselineDamage <= 0.0:
                continue
            # Choose the candidate that produced the minimum payoff branch eval for honest fields.
            worstEv = min(evals.values(), key=lambda ev: ev.payoff)
            if blocked <= 0.0 and not isGenuineTrailRecapture(worstEv) and not stopsLethal:
                continue
            # Remember the best-valued immediate evals per source — the lethal
            # no-worse-than reference for HOLD eligibility, recorded before
            # suppression so a fully-suppressed source still has one.
            srcIndex = action.source.tile_index
            if effectiveValue > bestActionValueBySource.get(srcIndex, -1000000.0):
                bestActionValueBySource[srcIndex] = effectiveValue
                bestActionEvalsBySource[srcIndex] = evals
            # HOLD comparison per source: a safe delayed start suppresses the
            # commit — but only when the HOLD would actually be emitted, or the
            # suppression would leave the source with no option at all.
            holdEvals = holdBySource.get(srcIndex)
            holdParts = (
                holdEmissionParts(srcIndex, holdEvals, refEvals=evals)
                if holdEvals is not None else None
            )
            if holdParts is not None:
                holdBlockedValue = holdBlocked[action.source.tile_index]
                holdMinimaxValue = holdMinimax[action.source.tile_index]
                safeAgainstLethal = self._hold_is_lethal_safe(holdEvals, evals, branches)
                # HOLD must also match the immediate on the unconditional
                # average blocked, not just the conservative floor —
                # safeAgainstLethal already covers every lethal branch, so a
                # delayed start that blocks strictly less on average is never
                # a safe suppression (t233's avg-miss).
                holdAvgBlocked = (
                    sum(holdEvals[i].blocked_damage for i in unconditionalIndices)
                    / len(unconditionalIndices)
                )
                # Does this immediate fail a lethal general/city branch that
                # HOLD saves? A lethal-safe HOLD then dominates it outright —
                # holdAvgBlocked must never protect the vacate-the-blocker
                # move (t337's 15,11->14,11 dying on the conditional flank).
                actFailsLethalSavedByHold = any(
                    (b.is_kill_general or b.is_kill_city)
                    and self._branch_lethal_saved(b, holdEvals[i])
                    and not self._branch_lethal_saved(b, evals[i])
                    for i, b in enumerate(branches))
                actAvgMinimax = (
                    sum(self._minimax_score(evals[i], 0, len(branches))
                        for i in unconditionalIndices)
                    / len(unconditionalIndices)
                )
                # A HOLD that blocks strictly less damage than the immediate
                # must never suppress it — delay is only worth it when the
                # delayed intercept stops at least as much.
                if self._hold_suppresses_immediate(
                        holdBlockedValue, blocked, safeAgainstLethal,
                        holdAvgBlocked, avgBlocked, holdMinimaxValue,
                        actionMinimax[key],
                        actFailsLethalSavedByHold=actFailsLethalSavedByHold,
                        moveHalf=action.move_half,
                        holdAvgMinimax=holdAvgMinimax[srcIndex],
                        actAvgMinimax=actAvgMinimax,
                        holdValue=holdValue[srcIndex],
                        immediateValue=effectiveValue):
                    continue
            if effectiveValue > bestImmediateValue.get(srcIndex, -1000000.0):
                bestImmediateValue[srcIndex] = effectiveValue
                bestImmediateBlocked[srcIndex] = effectiveBlocked
                bestImmediateMinimax[srcIndex] = actionMinimax[key]
            collidedEvals = [ev for ev in evals.values() if ev.collision.collided]
            # Defense report covers the defenseIndices scope (lethal branches
            # when any exist, else best-threat, else all) — never a non-lethal
            # Econ best_enemy_threat mixed into lethal certification (t233).
            defenseEvals = [evals[i] for i in defenseIndices]
            defenseCollided = [ev for ev in defenseEvals if ev.collision.collided]
            # The emitted path follows the best-threat collision when it is in
            # scope and engaged, else the best defense-branch collision.
            if (bestThreatIndex is not None
                    and bestThreatIndex in defenseIndices
                    and evals[bestThreatIndex].collision.collided):
                repEv = evals[bestThreatIndex]
            elif len(defenseCollided) > 0:
                repEv = min(defenseCollided, key=lambda ev: ev.payoff)
            else:
                repEv = worstEv
            candidate = repEv.candidate
            emitHalfFlags: typing.List[bool] | None = None
            if action.move_half and (
                    len(candidate.tiles) < 2
                    or candidate.tiles[1] is not action.first_dest
                    or not candidate.move_half_flags
                    or not candidate.move_half_flags[0]):
                # repEv can be the stationary reserve half — its candidate
                # continues turn 2 in ANY direction from the source, so
                # emitting it verbatim turns a split `src -z> first_dest`
                # into a wrong-direction full move (t337's 15,11 -z> 15,10
                # becoming 15,11->14,11). A move_half action must always emit
                # its MOVING half: source -> first_dest with move_half on
                # hop 1 — never a full move or the reserve's turn-2 direction.
                movingPool = defenseCollided if defenseCollided else collidedEvals
                movingEvals = [
                    ev for ev in movingPool
                    if len(ev.candidate.tiles) > 1
                    and ev.candidate.tiles[1] is action.first_dest
                    and ev.candidate.move_half_flags
                    and ev.candidate.move_half_flags[0]
                ]
                if movingEvals:
                    candidate = min(movingEvals, key=lambda ev: ev.payoff).candidate
                elif action.routes:
                    candidate = action.routes[0]
                emitHalfFlags = list(candidate.move_half_flags)
                if len(emitHalfFlags) == 0:
                    emitHalfFlags = [True]
                else:
                    emitHalfFlags[0] = True
            # Honest certification: worst case is only as good as the WORST
            # defense branch; any uncollided defense branch leaves it open.
            if len(defenseEvals) > 0 and len(defenseCollided) == len(defenseEvals):
                worstCase = max(ev.collision.hit_turn for ev in defenseCollided)
            else:
                worstCase = 1000
            bestCase = min(
                (ev.collision.hit_turn for ev in defenseCollided),
                default=min((ev.collision.hit_turn for ev in collidedEvals), default=1000),
            )
            if not collidedAny and isGenuineTrailRecapture(worstEv):
                # Trail-recapture line: no certified head-catch, but the route
                # length is still meaningful for option.length consumers.
                bestCase = candidate.depth
                worstCase = 1000
            bestThreatEv = (
                evals[bestThreatIndex]
                if (bestThreatIndex is not None
                        and bestThreatIndex in defenseIndices)
                else None
            )
            if bestThreatEv is not None and bestThreatEv.collision.collided:
                reachEv = bestThreatEv
            elif len(defenseCollided) > 0:
                reachEv = min(defenseCollided, key=lambda ev: ev.collision.friendly_army_at_intercept)
            elif worstEv.collision.collided:
                reachEv = worstEv
            else:
                reachEv = None
            friendlyReaching = reachEv.collision.friendly_army_at_intercept if reachEv is not None else 0
            if reachEv is not None and interception.best_enemy_threat is not None:
                tailTile = interception.best_enemy_threat.threat.path.tail.tile
                if tailTile in candidate.tiles[1:] and self.map.is_tile_friendly(tailTile):
                    # threatValue already deducted the tail garrison; don't
                    # charge it twice against the reaching army.
                    friendlyReaching = max(0, friendlyReaching - tailTile.army)
            # Honest enemy-remaining: report the worst defense-branch survivor,
            # never a missed econ branch's zero; when the enemy dies everywhere,
            # report the surviving friendly recapture army as a negative.
            maxDefEnemyRem = max(
                (ev.enemy_remaining for ev in defenseEvals),
                default=worstEv.enemy_remaining,
            )
            if maxDefEnemyRem > 0:
                interceptingArmyRemaining = maxDefEnemyRem
            else:
                interceptingArmyRemaining = -min(
                    (ev.friendly_remaining for ev in defenseEvals),
                    default=worstEv.friendly_remaining,
                )
            path = self._build_path_from_tiles(
                candidate.tiles,
                emitHalfFlags if emitHalfFlags is not None else candidate.move_half_flags,
                0)
            # Price the option by the later of the honest representative
            # contact turn and the best-case intercept turn — never a bct=6
            # path as "1t" (t708-era 1-step stubs were outvaluing real
            # multi-step intercepts), and never candidate.depth which
            # double-charges post-collision suffix hops the collision already
            # advanced past (t291's 5th hop after a t=4 collision).
            contactTurn = max(
                repEv.contact_turn,
                bestCase if bestCase < 1000 else worstEv.contact_turn,
            )
            # A zero-blocked non-lethal line only earns its keep through deep
            # trail recapture: never emit rc 0/1 taps that block nothing
            # (t144's 11,5->12,5 slippery 0.0-damage tap).
            rcStart = 2 if (effectiveBlocked <= 0.0 and not stopsLethal) else 0
            # Certified intercepts (worstCase < 1000) may claim deep recapture
            # budgets — t137's counter-cap needs rc=8. Unconfirmed wct==1000
            # speculative lines stay conservative so they cannot flood
            # FlowExpansion with phantom deep-rc options (t309).
            recapBranchCap = (
                max(evals[i].recap_turns for i in unconditionalIndices)
                if worstCase < 1000
                else min(evals[i].recap_turns for i in unconditionalIndices)
            )
            maxRecapTurns = min(
                max(0, turnsLeftInCycle - contactTurn),
                recapBranchCap,
            )
            prevEconValue: float | None = None
            for rc in range(rcStart, maxRecapTurns + 1):
                turns = max(1, contactTurn + rc)
                coupledEcon = self._coupled_branch_econ(
                    evals, rc, unconditionalIndices, baselineDamage,
                    len(branches))
                if stopsLethal:
                    lethalFloor = (
                        effectiveBlocked
                        + consRouteEcon
                        + min(rc, consRecapTurns) * RECAPTURE_VALUE
                    )
                    econValue = max(lethalFloor, coupledEcon)
                else:
                    econValue = coupledEcon
                if econValue <= 0.0:
                    continue
                if prevEconValue is not None and econValue <= prevEconValue + 1e-6:
                    break
                prevEconValue = econValue
                opt = InterceptionOptionInfo(
                    path=path,
                    econValue=econValue,
                    turns=turns,
                    damageBlocked=effectiveBlocked,
                    interceptingArmyRemaining=interceptingArmyRemaining,
                    bestCaseInterceptMoves=bestCase,
                    worstCaseInterceptMoves=worstCase,
                    recaptureTurns=rc,
                    requiredDelay=0,
                    friendlyArmyReachingIntercept=friendlyReaching,
                )
                opt.intercept = interception
                existing = optionsByDist.get(turns)
                if existing is None or self._should_replace_best_intercept_option(interception, existing, opt):
                    optionsByDist[turns] = opt

        # Emit explicit HOLD options only where the delay beat every immediate
        # action from the same source (or no immediate action survived).
        for source in sources:
            srcIndex = source.tile_index
            evals = holdBySource.get(srcIndex, {})
            holdParts = holdEmissionParts(
                srcIndex, evals, refEvals=bestActionEvalsBySource.get(srcIndex))
            if holdParts is None:
                continue
            bestHoldEv, holdDefenseEvals, holdEconValue, holdEffBlocked = holdParts
            bestImmediate = bestImmediateValue.get(srcIndex)
            if bestImmediate is not None:
                # HOLD beats the best immediate when its worst-branch minimax
                # strictly improves, OR when it merely ties the minimax (e.g.
                # on a shared uncatchable retreat branch) yet is decisively
                # better on value — on t337, HOLD(15,11) ties HALF on B4
                # (-2.2 vs -2.2) but is +9.5 on holdValue, so the half-split
                # would fire and re-merge next turn without this tie-break.
                bestImmediateMm = bestImmediateMinimax.get(srcIndex, -1000000.0)
                holdBeatsImmediate = (
                    holdMinimax[srcIndex] > bestImmediateMm + 0.05
                    or (holdMinimax[srcIndex] >= bestImmediateMm - 0.05
                        and holdValue[srcIndex] > bestImmediate + 0.5)
                )
                if not holdBeatsImmediate:
                    continue
            # And it must block at least as much damage as the best immediate
            # actually claimed — a HOLD priced below the immediate's honest
            # blocked figure is a downgrade, not a delay (t518).
            if (bestImmediate is not None
                    and holdBlocked[srcIndex] < bestImmediateBlocked.get(srcIndex, 0.0) - 0.1):
                continue
            candidate = bestHoldEv.candidate
            holdDefenseCollided = [ev for ev in holdDefenseEvals if ev.collision.collided]
            if len(holdDefenseEvals) > 0 and len(holdDefenseCollided) == len(holdDefenseEvals):
                holdWorstCase = max(ev.collision.hit_turn for ev in holdDefenseCollided)
            else:
                holdWorstCase = 1000
            holdCollidedEvals = [ev for ev in evals.values() if ev.collision.collided]
            holdBestCase = min(
                (ev.collision.hit_turn for ev in holdDefenseCollided),
                default=min((ev.collision.hit_turn for ev in holdCollidedEvals), default=1000),
            )
            holdReachEv = None
            if bestThreatIndex is not None:
                threatEv = evals.get(bestThreatIndex)
                if threatEv is not None and threatEv.collision.collided:
                    holdReachEv = threatEv
            if holdReachEv is None and len(holdDefenseCollided) > 0:
                holdReachEv = min(holdDefenseCollided, key=lambda ev: ev.collision.friendly_army_at_intercept)
            if holdReachEv is None and bestHoldEv.collision.collided:
                holdReachEv = bestHoldEv
            holdFriendlyReaching = holdReachEv.collision.friendly_army_at_intercept if holdReachEv is not None else 0
            if holdReachEv is not None and interception.best_enemy_threat is not None:
                tailTile = interception.best_enemy_threat.threat.path.tail.tile
                if tailTile in candidate.tiles[1:] and self.map.is_tile_friendly(tailTile):
                    # threatValue already deducted the tail garrison.
                    holdFriendlyReaching = max(0, holdFriendlyReaching - tailTile.army)
            maxHoldDefEnemyRem = max(
                (ev.enemy_remaining for ev in holdDefenseEvals),
                default=bestHoldEv.enemy_remaining,
            )
            if maxHoldDefEnemyRem > 0:
                holdInterceptingRemaining = maxHoldDefEnemyRem
            else:
                holdInterceptingRemaining = -min(
                    (ev.friendly_remaining for ev in holdDefenseEvals),
                    default=bestHoldEv.friendly_remaining,
                )
            path = self._build_path_from_tiles(candidate.tiles, candidate.move_half_flags, 1)
            # Price each recapture rung honestly: rc recaptures cost rc extra
            # turns AND add rc * RECAPTURE_VALUE — emitting the max-rc econ at
            # the base contact turn fake-priced del1 HOLDs at ~7.7 v/t and
            # crushed every real immediate option (t138 large_tile). A
            # collided HOLD reports its honest contact_turn; an uncollided one
            # still pays the +1 delay turn.
            holdBaseTurn = (
                bestHoldEv.contact_turn
                if bestHoldEv.collision.collided
                else bestHoldEv.candidate.depth + 1
            )
            holdContactTurn = max(
                holdBaseTurn,
                holdBestCase if holdBestCase < 1000 else bestHoldEv.contact_turn,
            )
            holdRecapBranchCap = (
                max(evals[i].recap_turns for i in unconditionalIndices)
                if holdWorstCase < 1000
                else min(evals[i].recap_turns for i in unconditionalIndices)
            )
            holdMaxRecapTurns = min(
                max(0, turnsLeftInCycle - holdContactTurn),
                holdRecapBranchCap,
            )
            prevHoldEconValue: float | None = None
            for rc in range(0, holdMaxRecapTurns + 1):
                turns = max(1, holdContactTurn + rc)
                econValue = self._coupled_branch_econ(
                    evals, rc, unconditionalIndices, baselineDamage,
                    len(branches))
                if econValue <= 0.0:
                    continue
                if (prevHoldEconValue is not None
                        and econValue <= prevHoldEconValue + 1e-6):
                    break
                prevHoldEconValue = econValue
                opt = InterceptionOptionInfo(
                    path=path,
                    econValue=econValue,
                    turns=turns,
                    damageBlocked=holdEffBlocked,
                    interceptingArmyRemaining=holdInterceptingRemaining,
                    bestCaseInterceptMoves=holdBestCase,
                    worstCaseInterceptMoves=holdWorstCase,
                    recaptureTurns=rc,
                    requiredDelay=1,
                    friendlyArmyReachingIntercept=holdFriendlyReaching,
                )
                opt.intercept = interception
                existing = optionsByDist.get(turns)
                if existing is None or self._should_replace_best_intercept_option(interception, existing, opt):
                    optionsByDist[turns] = opt

        return optionsByDist

    def _should_replace_best_intercept_option(
            self,
            interception: ArmyInterception,
            existing: InterceptionOptionInfo,
            candidate: InterceptionOptionInfo,
    ) -> bool:
        """Prefer higher value, then earlier worst-case intercept, then full moves."""
        if candidate.econValue < existing.econValue - 0.000001:
            return False
        if candidate.econValue > existing.econValue + 0.000001:
            return True
        if candidate.worst_case_intercept_moves < existing.worst_case_intercept_moves:
            return True
        if candidate.worst_case_intercept_moves > existing.worst_case_intercept_moves:
            return False
        # Prefer the full move over a pointless half-split on ties (t194).
        candidateHalf = candidate.path.start.move_half
        existingHalf = existing.path.start.move_half
        if candidateHalf != existingHalf:
            return not candidateHalf
        # Tail-gather tie-break: when both options kill the enemy, prefer the
        # shorter path unless the longer one banks >=4 surviving army per
        # extra hop — don't burn a turn gathering a 2-tile for +1 surplus
        # (t334), but keep a longer route that gathers a real stack.
        bothKill = (
            candidate.intercepting_army_remaining <= 0
            and existing.intercepting_army_remaining <= 0
        )
        if bothKill and candidate.path.length != existing.path.length:
            if candidate.path.length < existing.path.length:
                extraHops = existing.path.length - candidate.path.length
                extraArmy = (
                    candidate.intercepting_army_remaining
                    - existing.intercepting_army_remaining
                )
                if extraArmy < 4 * extraHops:
                    return True
            else:
                extraHops = candidate.path.length - existing.path.length
                extraArmy = (
                    existing.intercepting_army_remaining
                    - candidate.intercepting_army_remaining
                )
                if extraArmy < 4 * extraHops:
                    return False
        if candidate.intercepting_army_remaining != existing.intercepting_army_remaining:
            return candidate.intercepting_army_remaining < existing.intercepting_army_remaining
        if candidate.path.length != existing.path.length:
            return candidate.path.length < existing.path.length
        targetMap = self.map.distance_mapper.get_tile_dist_matrix(interception.target_tile)
        candidateDist = targetMap.raw[candidate.path.tail.tile.tile_index]
        existingDist = targetMap.raw[existing.path.tail.tile.tile_index]
        return candidateDist < existingDist

    def filter_interception_best_points(
            self,
            interception: ArmyInterception,
            maxDepth: int,
            positionsByTurn: typing.List[typing.Tuple[float, float] | None] | None = None,
    ) -> None:
        """Compatibility no-op: the unified engine does not use choke filtering."""
        return None

    def _build_average_enemy_position_by_turn(
        self,
        interception: ArmyInterception,
        maxDepth: int,
    ) -> list[tuple[float, float] | None]:
        """Compatibility helper retained for callers/tests."""
        return [None] * max(1, maxDepth)

    def get_intercept_blocking_tiles_for_split_hinting(
            self,
            tile: Tile,
            threatsByTile: typing.Dict[Tile, typing.List[ThreatObj]],
            negativeTiles: typing.Set[Tile] | None = None,
    ) -> typing.Dict[Tile, ThreatBlockInfo]:
        """Returns a map from tile to the amount of army that should be left on them."""
        blockingTiles = {}
        if negativeTiles:
            for chokeTile in negativeTiles:
                blockInfo = blockingTiles.get(chokeTile, None)
                if blockInfo is None:
                    blockInfo = ThreatBlockInfo(chokeTile, chokeTile.army)
                    blockingTiles[chokeTile] = blockInfo
                    for mv in chokeTile.movable:
                        blockInfo.add_blocked_destination(mv)
        for otherTile, otherThreats in threatsByTile.items():
            for threat in otherThreats:
                realThreatVal = threat.path.calculate_value(threat.threatPlayer, self.map.team_ids_by_player_index, doNotSaveToPath=True)
                gen = self.map.generals[self.map.player_index]
                towardsUs = self.map.get_distance_between(gen, threat.path.start.tile) - self.map.get_distance_between(gen, threat.path.tail.tile) > 0
                # Pure econ threats moving away from our general never reach the
                # blocking logic — skip them before paying for ANY distance work
                # (this is what made the legacy ArmyAnalyzer build 48ms on t708).
                if not towardsUs:
                    continue
                canDie = realThreatVal > threat.turns // 2 and threat.threatType == ThreatType.Kill
                armyAnalysis = threat.armyAnalysis
                hasFullAnalysis = (
                    armyAnalysis is not None
                    and armyAnalysis.shortestPathWay is not None
                    and armyAnalysis.shortestPathWay.tiles
                )
                # Lazily resolved on the first qualifying choke tile so threats
                # with none pay nothing: reuse a prebuilt ArmyAnalyzer's maps, or
                # compute the raw distance maps directly for pure-Econ threats
                # that deliberately skip the legacy analyzer.
                bMapRaw = None
                shortestPathTiles = armyAnalysis.shortestPathWay.tiles if hasFullAnalysis else None
                cheapA = None
                cheapShortDist = -1
                for chokeTile in threat.path.tileList:
                    if not self.map.is_tile_friendly(chokeTile):
                        continue
                    if chokeTile.army < otherTile.army // 3:
                        continue

                    blockAmount = realThreatVal + chokeTile.army
                    if blockAmount < 0:
                        break
                    blockInfo = blockingTiles.get(chokeTile, None)
                    if blockInfo is None:
                        blockInfo = ThreatBlockInfo(chokeTile, blockAmount)
                        blockingTiles[chokeTile] = blockInfo
                    blockInfo.add_threat(threat)

                    if bMapRaw is None:
                        if hasFullAnalysis:
                            bMapRaw = armyAnalysis.bMap.raw
                        else:
                            bMapRaw = self.map.distance_mapper.get_tile_dist_matrix(threat.path.start.tile).raw
                            if not canDie:
                                # Recover shortest-pathway membership cheaply:
                                # aMap+bMap==shortDist over the path's shortest
                                # segment tail, matching ArmyAnalyzer's tileA.
                                i = 0
                                node = threat.path.start
                                prev = None
                                while node is not None and bMapRaw[node.tile.tile_index] == i:
                                    i += 1
                                    prev = node
                                    node = node.next
                                if prev is not None:
                                    shortTail = prev.tile
                                    cheapA = self.map.distance_mapper.get_tile_dist_matrix(shortTail).raw
                                    cheapShortDist = bMapRaw[shortTail.tile_index]
                    for moveable in chokeTile.movable:
                        wouldMoveAwayFromThreat = bMapRaw[moveable.tile_index] > bMapRaw[chokeTile.tile_index]
                        if not wouldMoveAwayFromThreat:
                            continue
                        if canDie:
                            blockInfo.add_blocked_destination(moveable)
                            continue
                        if moveable in threat.path.tileSet:
                            continue
                        if hasFullAnalysis:
                            onShortest = moveable in shortestPathTiles
                        else:
                            onShortest = (cheapA is not None
                                          and cheapA[moveable.tile_index] + bMapRaw[moveable.tile_index] == cheapShortDist)
                        if not onShortest:
                            blockInfo.add_blocked_destination(moveable)

                    if blockInfo.amount_needed_to_block < blockAmount:
                        blockInfo.amount_needed_to_block = blockAmount

                if threat.threatType == ThreatType.Kill:
                    # Cover blocking needs the analyzer's interceptDistances and
                    # shortest pathway; ensure it lazily — Kill threats are rare
                    # and BotDefense normally pre-builds them (Econ threats,
                    # the only armyAnalysis-less ones, never reach this branch).
                    if armyAnalysis is None:
                        self.ensure_threat_army_analysis(threat)
                        armyAnalysis = threat.armyAnalysis
                    if bMapRaw is None:
                        bMapRaw = armyAnalysis.bMap.raw
                    for coverTile in armyAnalysis.shortestPathWay.tiles:
                        if not self.map.is_tile_friendly(coverTile):
                            continue
                        if coverTile in threat.path.tileSet:
                            continue
                        if coverTile.army < otherTile.army // 3:
                            continue
                        coverIntDist = armyAnalysis.interceptDistances.raw[coverTile.tile_index]
                        if coverIntDist is None or coverIntDist > 3:
                            continue
                        coverAmount = max(0, realThreatVal)
                        if coverAmount < MIN_BLOCK_RESERVE_ARMY:
                            continue
                        coverBlock = blockingTiles.get(coverTile, None)
                        if coverBlock is None:
                            coverBlock = ThreatBlockInfo(coverTile, coverAmount)
                            blockingTiles[coverTile] = coverBlock
                        coverBlock.add_threat(threat)
                        if coverBlock.amount_needed_to_block < coverAmount:
                            coverBlock.amount_needed_to_block = coverAmount
                        coverCanDie = realThreatVal > threat.turns // 2
                        for moveable in coverTile.movable:
                            wouldMoveAwayFromThreat = bMapRaw[moveable.tile_index] > bMapRaw[coverTile.tile_index]
                            if wouldMoveAwayFromThreat and (
                                coverCanDie
                                or (
                                    moveable not in threat.path.tileSet
                                    and moveable not in armyAnalysis.shortestPathWay.tiles
                                )
                            ):
                                coverBlock.add_blocked_destination(moveable)

        return blockingTiles
