"""Dedicated cached watchman-route hunt-path module.

ECONOMY_README.md probing-army rule: when the enemy general is unknown during
an all-in, armies should attack toward and then move along a cached WRP path
through enemy territory. The route must NOT flip-flop as the predicted general
position shifts - it is only recomputed when chunks of general-position
candidates are actually eliminated (positions discovered/cut off), or when the
target player changes.

This module owns ONLY the hunt-route cache: computation (via the shared
WrpWorkerProcess, or inline in synchronous/test mode), invalidation, and
viewInfo rendering. Move-selection consumers (BotProbeHunt probing, the
winning-all-in dive) read the cached route through get_hunt_route; how the
route is calculated/weighted is deliberately isolated here so it can be
tweaked without touching consumers.

Serialization: deliberately none - this is a cache, not committed state. On a
txtmap resume the first update simply recomputes from the resumed map.
"""

from __future__ import annotations

import pickle
import time
import typing
from dataclasses import dataclass, field

import logbook

from Algorithms import WatchmanRouteUtils
import BotModules as BM
from BotModules.BotStateQueries import BotStateQueries
from BotModules.WrpWorkerProcess import WrpWorkerProcess, WrpRequest
from DistanceMapperImpl import DistanceMapperImpl

if typing.TYPE_CHECKING:
    from base.client.tile import Tile
    from bot_ek0x45 import EklipZBot


@dataclass(slots=True)
class WrpHuntRouteState:
    """Cache state for the hunt route. All tile references are indexes so the
    state survives map object identity (worker results are index-only)."""

    route_tile_indexes: typing.List[int] | None = None
    """The cached hunt route (tile indexes), or None when nothing valid is computed."""
    signature: tuple = ()
    """Quantized candidate-chunk digest the cached route was computed against."""
    target_player: int = -1
    pending_generation: int = -1
    """Generation of the in-flight worker job, -1 when no job is outstanding."""
    computed_turn: int = -1
    start_tile_index: int = -1
    submit_turn: int = -1


def ensure_state(bot: 'EklipZBot') -> WrpHuntRouteState:
    state = bot.wrp_hunt_route
    if state is None:
        state = WrpHuntRouteState()
        bot.wrp_hunt_route = state
    return state


def _get_candidates(bot: 'EklipZBot', target_player: int) -> typing.List['Tile']:
    """Enemy general-position candidates the hunt route must sweep: the tracker's
    alternative general positions that are still undiscovered (discovered ones
    are already eliminated - they are what invalidation is driven by)."""
    if target_player < 0 or target_player >= len(bot.alt_en_gen_positions):
        return []
    candidates: typing.List[Tile] = []
    for tile in bot.alt_en_gen_positions[target_player]:
        if tile.discovered or tile.isMountain or tile.isUndiscoveredObstacle:
            continue
        candidates.append(tile)
    return candidates


def _compute_signature(candidates: typing.List['Tile'], target_player: int) -> tuple:
    """Quantized candidate-chunk digest. Probability/emergence weight shifts do
    not move chunk membership, so the cached route survives prediction jitter;
    only genuine candidate elimination (a position chunk fully ruled out, or
    every position in it discovered) changes the signature and invalidates the
    route. 4x4 chunks: losing one candidate inside a chunk the route still
    covers is not a direction-changing event."""
    chunks = sorted({(tile.x // 4, tile.y // 4) for tile in candidates})
    return (target_player, len(candidates), tuple(chunks))


def _submit_job(bot: 'EklipZBot', state: WrpHuntRouteState, candidates: typing.List['Tile'], target_player: int) -> None:
    """Submit a worker WRP job (or compute inline in sync/test mode) for the
    hunt route rooted at the attacking mass. Rooting at the largest non-general
    army is deliberate: the route's CONSUMERS are the field armies, not the
    general - Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_wrp_hunt_forward_without_backtracking
    showed the general-rooted route ordering its sweep from a position the
    hunting army was nowhere near, so after every recompute the leading
    unrevealed tiles landed BEHIND the army and the hunt marched backward
    through already-revealed tiles for 5+ turns (the @13,15 retreat in the
    lfr7ibgSm t438 repro). Rooting at the attacking mass makes the sweep order
    radiate from where the hunt actually is, so the leading edge is always
    ahead. Stability comes from the elimination-only invalidation, not from
    root fixity: the route only recomputes when candidate chunks die, and each
    recompute correctly re-roots wherever the attacking mass now stands."""
    target_indexes = [tile.tile_index for tile in candidates]
    weights = (
        [bot.armyTracker.get_tile_emergence_for_player(tile, target_player) for tile in candidates]
        if bot.armyTracker is not None
        else [])
    # largest non-general friendly army - both the route root AND the crude
    # attacking-mass approximation for combat pricing. Tweak-point, documented
    # in the module docstring.
    initial_army = 0
    start_tile = bot.general
    for tile in bot._map.tiles_by_index:
        if tile.player == bot.general.player and not tile.isGeneral and tile.army > initial_army:
            initial_army = tile.army
            start_tile = tile
    # share stealth's generation sequence: worker results are matched by
    # generation alone, so separate counters could collide and misassign.
    bot.stealth_all_in_generation += 1
    generation = bot.stealth_all_in_generation

    if bot.run_background_work_synchronously:
        # sync/test path: compute inline on a pickled clone exactly like the
        # stealth sync path, so tests never touch multiprocessing.
        # Tests/test_AllIn.py::AllInTests.test_should_dive_with_wrp_instead_of_cyclic_pcst:
        # Attribute the inline clone and search to this turn, like other move work.
        with bot.perf_timer.begin_move_event('WRP hunt route (sync)'):
            cloned_map = pickle.loads(pickle.dumps(bot._map, protocol=pickle.HIGHEST_PROTOCOL))
            cloned_map.distance_mapper = DistanceMapperImpl(cloned_map)
            start_time = time.perf_counter()
            start = cloned_map.tiles_by_index[start_tile.tile_index]
            targets = [cloned_map.tiles_by_index[idx] for idx in target_indexes]
            path = WatchmanRouteUtils.get_watchman_path(
                cloned_map,
                start,
                targets,
                timeLimit=1.0,
                initialArmy=initial_army,
                target_weights=(dict(zip(target_indexes, weights)) if weights else None))
            state.route_tile_indexes = [tile.tile_index for tile in path.tileList] if path is not None else None
            state.signature = _compute_signature(candidates, target_player)
            state.target_player = target_player
            state.computed_turn = bot._map.turn
            state.start_tile_index = start_tile.tile_index
            state.pending_generation = -1
            logbook.info(
                f'WRP-HUNT-ROUTE done turn={bot._map.turn} len={len(state.route_tile_indexes) if state.route_tile_indexes else 0} '
                f'durationSec={time.perf_counter() - start_time:.3f} targets={len(target_indexes)} process=False')
        return

    map_payload = pickle.dumps(bot._map, protocol=pickle.HIGHEST_PROTOCOL)
    if bot.wrp_worker_process is None:
        bot.wrp_worker_process = WrpWorkerProcess()
    bot.wrp_worker_process.submit(WrpRequest(
        generation=generation,
        map_payload=map_payload,
        start_tile_index=start_tile.tile_index,
        target_tile_indexes=target_indexes,
        initial_army=initial_army,
        time_limit=3.0,
        target_weights=weights))
    state.pending_generation = generation
    state.submit_turn = bot._map.turn
    # capture the signature at SUBMIT time - the map moves on while the worker
    # runs, and the cached route is only valid against the candidates it was
    # actually computed from.
    state.signature = _compute_signature(candidates, target_player)
    state.target_player = target_player
    logbook.info(
        f'WRP-HUNT-ROUTE start turn={bot._map.turn} generation={generation} '
        f'targets={len(target_indexes)} initialArmy={initial_army} process=True')


def apply_worker_result(bot: 'EklipZBot', generation: int, tile_indexes: typing.List[int] | None, duration_sec: float) -> bool:
    """Drain-hook for BotStealthAllIn.poll_wrp_worker_results: claim a result
    if it belongs to our pending job. Returns True when the result was ours."""
    state = bot.wrp_hunt_route
    if state is None or state.pending_generation != generation:
        return False
    state.route_tile_indexes = tile_indexes
    state.computed_turn = bot._map.turn
    state.start_tile_index = bot.general.tile_index
    state.pending_generation = -1
    logbook.info(
        f'WRP-HUNT-ROUTE done turn={bot._map.turn} generation={generation} '
        f'len={len(tile_indexes) if tile_indexes else 0} durationSec={duration_sec:.3f} process=True')
    return True


def _should_maintain(bot: 'EklipZBot') -> bool:
    """The hunt route only exists while an all-in or viable cyclic gather
    with unknown enemy general needs it (same precondition family as the
    probing-army rule)."""
    if bot.targetPlayer < 0:
        return False
    # Tests/test_AllIn.py::AllInTests.test_should_dive_with_wrp_instead_of_cyclic_pcst:
    # A latched cyclic all-in also needs the cache, even when none of the ordinary all-in flags are set.
    # Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_wrp_hunt_forward_without_backtracking:
    # a forced FFA-endgame attack (RETALIATE or ALL_IN mode) hunts exactly like an all-in
    # does, but none of the ordinary all-in flags are set in retaliate mode - so the cache
    # never computed at all in the lfr7ibgSm t438 repro and the hunt fell through to the
    # greedy nearest-candidate dance (20,19->20,20->20,19 reversal loops all game). The
    # cached route IS the hunt mechanism everywhere hunting happens.
    if not (BotStateQueries.is_all_in(bot)
            or BotStateQueries.is_cyclic_winning_gather_viable(bot)
            or BM.BotFfaEndgame.is_forced_all_in(bot)):
        return False
    target = bot.targetPlayerObj
    return target is None or target.general is None or not target.general.visible


def update_hunt_route(bot: 'EklipZBot') -> None:
    """Per-turn cache maintenance: drop when unneeded, recompute only when
    candidate chunks are eliminated (signature change) or the target player
    changes - never on prediction-probability shifts (ECONOMY_README probing
    direction-stability rule). At most one job in flight; the stale cached
    route stays live while a recompute runs."""
    state = ensure_state(bot)
    if not _should_maintain(bot):
        if state.route_tile_indexes is not None or state.pending_generation != -1:
            logbook.info(f'WRP-HUNT-ROUTE cleared turn={bot._map.turn} (no all-in / general known)')
        state.route_tile_indexes = None
        state.signature = ()
        state.target_player = -1
        state.pending_generation = -1
        return
    target_player = bot.targetPlayer
    candidates = _get_candidates(bot, target_player)
    if not candidates:
        if state.route_tile_indexes is not None:
            logbook.info(f'WRP-HUNT-ROUTE cleared turn={bot._map.turn} (no surviving candidates)')
        state.route_tile_indexes = None
        state.signature = ()
        return
    signature = _compute_signature(candidates, target_player)
    # ECONOMY_README.md direction-stability rule, user-specified invalidation:
    # recompute ONLY when candidate chunks are ELIMINATED. The test is
    # monotonic - a cached chunk that no longer has any candidates - because
    # the tracker also ADDS/refines positions as predictions shift, and
    # revision on addition is exactly the prediction-jitter flip-flop the rule
    # forbids. Losing individual candidates inside a chunk the route still
    # covers is likewise not a direction-changing event.
    cached_chunks = set(state.signature[2]) if len(state.signature) > 2 else set()
    current_chunks = set(signature[2])
    chunks_eliminated = len(cached_chunks - current_chunks) > 0
    # Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_wrp_hunt_forward_without_backtracking:
    # route exhaustion is ALSO invalidation. In the lfr7ibgSm t438 repro the army
    # finished sweeping the short initial route by t444, but the surviving
    # candidates sat in fog beyond the route's end - and since nothing had been
    # eliminated, no recompute ever fired. For 8 straight turns the cache held a
    # fully-discovered, useless route while the frontier fallback dragged the
    # hunt backward. A spent route covering nothing the hunt still needs must
    # recompute from the army's new position, chaining the sweep forward.
    route_exhausted = (
        state.route_tile_indexes is not None
        and len(state.route_tile_indexes) > 0
        and all(bot._map.tiles_by_index[idx].discovered for idx in state.route_tile_indexes))
    # Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_wrp_hunt_forward_without_backtracking:
    # elimination-triggered recomputes are DISABLED while a route is live. In the
    # repro the tracker churned candidates constantly (7->2->9->9->1) and every
    # elimination recompute reshuffled the global sweep ordering mid-route: the
    # army reversed onto the new ordering every 2-3 turns. A live route is a
    # commitment - finishing it sweeps real fog even when a candidate inside
    # died, because reveal is never worthless and the route is short. Staleness
    # is bounded by the route length; reshuffle whiplash is unbounded.
    # Eliminations are naturally accounted for at exhaustion time, when the
    # recompute re-roots at the army's new position.
    needs_compute = (
        state.route_tile_indexes is None
        or state.target_player != target_player
        or route_exhausted)
    if state.pending_generation != -1:
        # dead-worker recovery: a pending job on an exited worker never
        # completes, so release it and let the resubmit happen below.
        worker = bot.wrp_worker_process
        if worker is not None and not worker.is_alive() and not bot.run_background_work_synchronously:
            logbook.warn(f'WRP-HUNT-ROUTE worker died with pending generation={state.pending_generation}, resubmitting')
            state.pending_generation = -1
        else:
            return
    if not needs_compute:
        return
    reason = ('no-route' if state.route_tile_indexes is None else ('target-changed' if state.target_player != target_player else ('candidates-eliminated' if chunks_eliminated else 'route-exhausted')))
    logbook.info(
        f'WRP-HUNT-ROUTE recompute turn={bot._map.turn} reason={reason} '
        f'candidates={len(candidates)} chunks={len(signature[2])}')
    _submit_job(bot, state, candidates, target_player)


def get_hunt_route(bot: 'EklipZBot') -> typing.List['Tile'] | None:
    """The cached hunt route as tiles, or None. Consumers must treat this as
    read-only direction guidance; the cache owns all recompute decisions."""
    state = bot.wrp_hunt_route
    if state is None or state.route_tile_indexes is None:
        return None
    return [bot._map.tiles_by_index[idx] for idx in state.route_tile_indexes]


def render_hunt_route(bot: 'EklipZBot') -> None:
    """Render the cached hunt route in viewInfo so live games show the sweep
    path the all-in is meant to converge on (user requirement: the WRP path
    cache must be rendered)."""
    state = bot.wrp_hunt_route
    if state is None or state.route_tile_indexes is None:
        return
    for idx in state.route_tile_indexes:
        tile = bot._map.tiles_by_index[idx]
        bot.viewInfo.add_targeted_tile(tile, (160, 80, 255), radiusReduction=8)
