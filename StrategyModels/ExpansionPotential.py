from __future__ import annotations

import typing

from Interfaces import TilePlanInterface
from base.client.tile import Tile

if typing.TYPE_CHECKING:
    from Behavior.ArmyInterceptor import InterceptionOptionInfo


class ExpansionPotential(object):
    def __init__(
            self,
            turnsUsed: int,
            enTilesCaptured: int,
            neutTilesCaptured: int,
            selectedOption: TilePlanInterface | None,
            allOptions: typing.List[TilePlanInterface],
            cumulativeEconVal: float,
            turn: int,
            enCityTilesCaptured: int = 0,
            neutCityTilesCaptured: int = 0,
            enemyCaptureValueEquivalents: int | None = None,
    ):
        self.turns_used: int = turnsUsed
        self.en_tiles_captured: int = enTilesCaptured
        self.neut_tiles_captured: int = neutTilesCaptured
        # UnitTests/test_ExpandUtilsCaptureCounts.py::ExpandUtilsCaptureCountsTests.test_value_override_does_not_invent_enemy_tile_captures:
        # city captures are included in en/neut tiles captured and broken out here for accurate reporting.
        self.en_city_tiles_captured: int = enCityTilesCaptured
        self.neut_city_tiles_captured: int = neutCityTilesCaptured
        self.enemy_capture_value_equivalents: int = enTilesCaptured if enemyCaptureValueEquivalents is None else enemyCaptureValueEquivalents
        self.selected_option: TilePlanInterface = selectedOption
        self.all_paths: typing.List[TilePlanInterface] = allOptions
        self.plan_tiles: typing.Set[Tile] = set()
        self.preferred_tiles: typing.Set[Tile] = set()
        self.blocking_tiles: typing.Set[Tile] = set()
        self.intercept_waiting: typing.List[InterceptionOptionInfo] = []
        """Tiles who are part of the required plan, but which have a required delay on them."""

        self.includes_intercept: bool = False
        for selectedOption in allOptions:
            self.plan_tiles.update(selectedOption.tileSet)

        self.cumulative_econ_value: float = cumulativeEconVal
        self.calculated_turn = turn
        # Same-turn ephemeral launch schedule captured at plan build time so
        # try_find_expansion_move can detect timings that were recalculated
        # AFTER this plan was built (quick-expansion rebuilds timings post-build).
        # Not serialized: it only has meaning for the turn the plan was built on.
        self.launch_start_turn: int | None = None
