"""Shared proof-playback helpers for FlowExpansion routing tests.

Tests/test_FlowExpansionGatherCapturePlanConverter.py and
Tests/test_FlowExpansion.py replay planner-derived edge lists on an all-AFK
GameSimulatorHost against a fresh authoritative map, then assert exact
(owner, army) outcomes - including counterfactual replays of routes the
planner rejected, to prove the rejection reason.
"""

import typing

from Models import Move
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


def _queue_and_run(
        test: TestBase,
        host: GameSimulatorHost,
        truth: MapBase,
        player: int,
        moves: typing.Sequence[Move],
        opponent_moves: str | None,
        opponent_player: int | None,
) -> None:
    """Queue scripted moves on an all-AFK host and run one turn per move."""
    if opponent_moves is not None:
        if opponent_player is None:
            opponent_player = 1 - player
        host.queue_player_moves_str(opponent_player, opponent_moves)
    move_pairs = [(m.source, m.dest) for m in moves]
    # proof: this host executes only scripted moves, never bot-selected moves.
    for move in moves:
        host.queue_player_move(player, move)
    host.set_move_assertions(move_pairs, player=player)
    test.assertIsNone(host.run_sim(run_real_time=False, turns=len(moves)))
    # sim.moves_history[t][player] is the Move actually submitted on turn t;
    # verify each scripted move kept its exact half flag through submission.
    history = host.sim.moves_history
    test.assertGreaterEqual(len(history), len(moves))
    for turn, expected_move in enumerate(moves):
        actual = history[turn][player]
        test.assertIsNotNone(actual, f'proof turn {turn}: no move submitted')
        test.assertEqual(expected_move.source.tile_index, actual.source.tile_index)
        test.assertEqual(expected_move.dest.tile_index, actual.dest.tile_index)
        test.assertEqual(
            expected_move.move_half, actual.move_half,
            f'proof turn {turn}: {expected_move} submitted with wrong half flag')


def assert_proof_outcome(
        test: TestBase,
        host: GameSimulatorHost,
        player: int,
        expected: typing.Mapping[ProofCoord, tuple[int, int]],
) -> None:
    """Assert exact (owner, army) outcomes plus a living player general."""
    actual = host.sim.sim_map
    general = actual.generals[player]
    test.assertTrue(general.isGeneral, f'p{player} general was captured during proof replay')
    test.assertEqual(player, general.player, f'p{player} general owner changed during proof replay')
    for coord, state in expected.items():
        t = actual.At(*coord)
        test.assertEqual(
            state, (t.player, t.army),
            f'proof replay {coord}: expected {state}, got {(t.player, t.army)}')


def replay_flow_moves(
        test: TestBase,
        truth: MapBase,
        player: int,
        moves: typing.Sequence[Move],
        expected: typing.Mapping[ProofCoord, tuple[int, int]],
        opponent_moves: str | None = None,
        opponent_player: int | None = None,
) -> None:
    """Replay explicit Move objects (including half flags) and assert outcomes.

    Unlike replay_flow_proof this takes pre-built Moves so tests can script
    fork schedules (half main departure + full side departure) exactly; the
    sim itself resolves sent-army, capture, ownership, and turn-bonus math.
    """
    host = GameSimulatorHost(truth, afkPlayers=list(range(len(truth.players))))
    _queue_and_run(test, host, truth, player, moves, opponent_moves, opponent_player)
    assert_proof_outcome(test, host, player, expected)


def replay_flow_proof(
        test: TestBase,
        truth: MapBase,
        player: int,
        edges: typing.Sequence[ProofEdge],
        expected: typing.Mapping[ProofCoord, tuple[int, int]],
        opponent_moves: str | None = None,
        opponent_player: int | None = None,
) -> None:
    """Replay the planned edges without a bot and assert exact ground-truth outcomes.

    Each edge is queued as one submitted move (one sim turn) on an all-AFK host,
    so the sim itself resolves ownership, sent-army, capture, and turn-bonus
    arithmetic. `expected` maps coords to (player, army) after the last turn.
    """
    host = GameSimulatorHost(truth, afkPlayers=list(range(len(truth.players))))
    moves = [Move(src, dst) for src, dst in
             [(truth.At(*src), truth.At(*dst)) for src, dst in edges]]
    _queue_and_run(test, host, truth, player, moves, opponent_moves, opponent_player)
    assert_proof_outcome(test, host, player, expected)

ProofCoord = tuple[int, int]
ProofEdge = tuple[ProofCoord, ProofCoord]


def coord_pairs(coords: typing.Sequence[ProofCoord]) -> list[ProofEdge]:
    """Pairwise edges from an ordered coordinate sequence."""
    return list(zip(coords, coords[1:]))


def tile_coord(tile: Tile) -> ProofCoord:
    """(x, y) coordinate of a tile."""
    return (tile.x, tile.y)


def plan_edges(plan) -> list[ProofEdge]:
    """Submitted move list of a plan as proof edges; half moves unsupported."""
    edges: list[ProofEdge] = []
    for move in plan.get_move_list():
        assert not move.move_half, f'proof playback does not support half moves: {move}'
        edges.append(((move.source.x, move.source.y), (move.dest.x, move.dest.y)))
    return edges


def split_edges(split) -> list[ProofEdge]:
    """Order a FlowExpansionBorderSplit for playback: gather edges leaf-to-root
    (deepest donors first, stable order), then the root->target capture chain."""
    parent: dict[ProofCoord, ProofCoord] = {
        (s.x, s.y): (p.x, p.y) for s, p in split.gather_edges}

    def depth(coord: ProofCoord) -> int:
        d = 0
        while coord in parent:
            coord = parent[coord]
            d += 1
        return d

    gather = [((s.x, s.y), (p.x, p.y)) for s, p in split.gather_edges]
    gather.sort(key=lambda edge: -depth(edge[0]))
    chain = [(split.root.x, split.root.y)] + [(t.x, t.y) for t in split.target]
    return gather + coord_pairs(chain)
