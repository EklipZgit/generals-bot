"""
    @ Travis Drake (EklipZ) eklipz.io - tdrake0x45 at gmail)
    April 2017
    Generals.io Automated Client - https://github.com/harrischristiansen/generals-bot
    EklipZ bot - Tries to play generals lol
"""
import random

import logbook
import typing
from collections import deque
from dataclasses import dataclass
from enum import Enum

from Army import Army
from Interfaces import MapMatrixInterface
from MapMatrix import MapMatrixSet, MapMatrix
from base.Colors import *

from ArmyTracker import ArmyTracker
from BoardAnalyzer import BoardAnalyzer
from DangerAnalyzer import DangerAnalyzer
from Models import GatherTreeNode
from Directives import Timings
from Path import Path
from StrategyModels import CycleStatsData
from base.client.map import Tile, MapBase


class TargetStyle(Enum):
    RED = 1
    GREEN = 2
    BLUE = 3
    GOLD = 4
    PURPLE = 5
    TEAL = 6
    ORANGE = 7
    WHITE = 8
    YELLOW = 9
    GRAY = 10
    PINK = 11


@dataclass(slots=True)
class BorderGradient:
    """
    Render data describing a gradient line drawn along the shared border between two adjacent tiles.
    colorA is drawn along sourceTile's edge, colorB along destTile's edge, and the 1px margin between them
    is drawn with the average of the two colors. If colorB is None, only colorA is drawn on sourceTile's
    edge and destTile's edge and the 1px margin are left untouched. See ViewInfo.add_border_gradient.
    """
    sourceX: int
    sourceY: int
    destX: int
    destY: int
    colorA: typing.Tuple[int, int, int]
    colorB: typing.Tuple[int, int, int] | None


@dataclass(slots=True)
class PlayerGeneralPredictionTarget:
    """
    Render data for one living player's predicted (still-undiscovered) general
    location from the joint FFA placement. GeneralsViewer.draw_targets draws it as
    a large ring in that player's own color; known generals, dead players, and our
    own general never get an entry. Kept separate from TargetStyle because the ring
    color is per-player rather than one of the fixed target styles.
    """
    tile: Tile
    player: int
    radius_reduction: int = -12


@dataclass(slots=True, frozen=True)
class OffenseAnalysisOverlay:
    """Collective ownership and the army seeds from one offensive search."""

    team_by_tile: MapMatrixInterface[int]
    contested_tiles: frozenset[Tile]
    friendly_team: int
    friendly_player: int
    target_player: int
    friendly_sources: tuple[Tile, ...]
    enemy_sources: tuple[Tile, ...]


class PathColorer(object):
    def __init__(self, path, r, g, b, alpha=255, alphaDecreaseRate=10, alphaMinimum=100):
        self.path = path
        self.color = (r, g, b)
        self.alpha = alpha
        self.alphaDecreaseRate = alphaDecreaseRate
        self.alphaMinimum = alphaMinimum


class ViewInfo(object):
    def __init__(self, countHist, map: MapBase):
        # list of true/false matrixes and the color to color the border
        self._divisions: typing.List[typing.Tuple[typing.Container, typing.Tuple[int, int, int], int, int]] = []
        self._zones: typing.List[typing.Tuple[typing.Container, typing.Tuple[int, int, int], int]] = []
        self.map: MapBase = map
        # Draws the red target circles

        # self.ekBot.dump_turn_data_to_string()
        self.board_analysis: BoardAnalyzer | None = None
        self.targetingArmy: Army | None = None
        self.armyTracker: ArmyTracker | None = None
        self.dangerAnalyzer: DangerAnalyzer | None = None
        self.currentPath: Path | None = None
        self.gatherNodes: typing.List[GatherTreeNode] | None = None
        self.redGatherNodes: typing.List[GatherTreeNode] | None = None
        self.offense_analysis: OffenseAnalysisOverlay | None = None
        self.render_intergeneral_analysis_chokes: bool = False
        self.perfEvents: typing.List[str] = []
        self.allIn: bool = False
        self.timings: Timings | None = None
        self.allInCounter: int = 0
        self.givingUpCounter: int = 0
        self.targetPlayer: int = -1
        self.team_cycle_stats: typing.List[CycleStatsData] = []
        self.team_last_cycle_stats: typing.List[CycleStatsData] = []
        self.player_fog_tile_counts: typing.Dict[int, typing.Dict[int, int]] = {}
        self.player_fog_risks: typing.List[int] = []
        self.generalApproximations: typing.List[typing.Tuple[float, float, int, Tile | None]] = []
        """
        List of general location approximation data as averaged by enemy tiles bordering undiscovered and euclid averaged.
        Tuple is (xAvg, yAvg, countUsed, generalTileIfKnown)
        Used for player targeting (we do the expensive approximation only for the target player?)
        This is aids.
        """
        self.playerTargetScores: typing.List[int] = []

        self.targetedTiles: typing.List[typing.Tuple[Tile, TargetStyle | typing.Tuple[int, int, int], int]] = []
        # Per-player predicted-general rings drawn by GeneralsViewer.draw_targets
        # from the joint FFA placement (BotRendering.populate_predicted_general_targets).
        self.predicted_general_targets: typing.List[PlayerGeneralPredictionTarget] = []
        # self.redTargetedTileHistory: typing.List[typing.List[typing.Tuple[Tile, TargetStyle]]] = []
        # for i in range(countHist):
        #     self.redTargetedTileHistory.append([])

        # per-tile int that darkens the red 'evaluated' X drawn on evaluated tiles.
        self.evaluatedGrid: typing.List[typing.List[int]] = []
        self.infoText = "(replace with whatever text here)"
        self.cols = map.cols
        self.rows = map.rows
        self.paths: typing.Deque[PathColorer] = deque()
        self.topRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.topLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.midRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomMidRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomMidLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.midLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.lastMoveDuration = 0.0
        self.addlTimingsLineText: str = ""
        self.infoLines: typing.List[str] = []
        self.arrows: typing.List[typing.Tuple[float, float, float, float, str, typing.Tuple[int, int, int], int, bool, int | None]] = []
        """(from, to, label, color, alpha, isBidirectional, labelAlpha)"""
        self.border_gradients: typing.List[BorderGradient] = []
        """Two-color gradient lines drawn along the shared border between two adjacent tiles. See add_border_gradient."""
        self.tile_boxes: typing.List[typing.Tuple[Tile, typing.Tuple[int, int, int], int]] = []
        self.statsLines: typing.List[str] = []

    @staticmethod
    def get_color_from_target_style(targetStyle: TargetStyle | typing.Tuple[int, int, int]) -> typing.Tuple[int, int, int]:
        if isinstance(targetStyle, tuple):
            return targetStyle
        if targetStyle == TargetStyle.RED:
            return RED
        if targetStyle == TargetStyle.BLUE:
            return 50, 50, 255
        if targetStyle == TargetStyle.GOLD:
            return 185, 145, 0
        if targetStyle == TargetStyle.GREEN:
            return P_GREEN
        if targetStyle == TargetStyle.PURPLE:
            return P_PURPLE
        if targetStyle == TargetStyle.TEAL:
            return P_TEAL
        if targetStyle == TargetStyle.YELLOW:
            return P_YELLOW
        if targetStyle == TargetStyle.GRAY:
            return GRAY
        if targetStyle == TargetStyle.WHITE:
            return 200, 200, 200
        if targetStyle == TargetStyle.ORANGE:
            return ORANGE
        if targetStyle == TargetStyle.PINK:
            return P_PINK
        return GRAY

    def clear_for_next_turn(self):
        self.addlTimingsLineText = ""
        self.infoLines = []
        self.statsLines = []
        self._divisions = []
        self._zones = []
        self.board_analysis: BoardAnalyzer | None = None
        self.targetingArmy: Army | None = None
        self.armyTracker: ArmyTracker | None = None
        self.dangerAnalyzer: DangerAnalyzer | None = None
        self.currentPath: Path | None = None
        self.gatherNodes: typing.List[GatherTreeNode] | None = None
        self.perfEvents = []
        self.paths = deque()
        self.redGatherNodes: typing.List[GatherTreeNode] | None = None
        self.offense_analysis: OffenseAnalysisOverlay | None = None
        self.allIn: bool = False
        self.timings: Timings | None = None
        self.allInCounter: int = 0
        self.targetPlayer: int = -1
        self.topRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.topLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.midRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomMidRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomRightGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.bottomMidLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.midLeftGridText: MapMatrixInterface[str | None] = MapMatrix(self.map, None)
        self.arrows = []
        self.border_gradients = []
        self.tile_boxes = []
        # countHist = len(self.redTargetedTileHistory)
        # for i in range(countHist):
        #     if (i == countHist - 2):
        #         break
        #     self.redTargetedTileHistory[countHist - i - 1] = self.redTargetedTileHistory[countHist - i - 2]
        # self.redTargetedTileHistory[0] = self.targetedTiles
        self.targetedTiles = []
        self.predicted_general_targets = []

        self.evaluatedGrid = [[0 for y in range(self.rows)] for x in range(self.cols)]

    def add_targeted_tile(self, tile: Tile, targetStyle: TargetStyle | typing.Tuple[int, int, int] = TargetStyle.RED, radiusReduction: int = 6):
        self.targetedTiles.append((tile, targetStyle, radiusReduction))

    def add_tile_box(self, tile: Tile, color: typing.Tuple[int, int, int], width: int = 2):
        self.tile_boxes.append((tile, color, width))

    def add_targeted_tiles_with_legend(self, tiles: typing.Iterable[Tile], legend, targetStyle: TargetStyle = TargetStyle.RED, radiusReduction: int = 6):
        self.add_info_line(f"{str(targetStyle).split('.')[1]}={legend}")
        for tile in tiles:
            self.targetedTiles.append((tile, targetStyle, radiusReduction))


    def add_info_line(self, additionalInfo: str):
        logbook.info(additionalInfo)
        self.infoLines.append(additionalInfo)
    splitReg = r'\r?\n'
    def add_info_multiline(self, additionalInfo: str):
        logbook.info(additionalInfo)
        self.infoLines.extend(additionalInfo.splitlines())

    def add_info_line_no_log(self, additionalInfo: str):
        self.infoLines.append(additionalInfo)

    def add_info_multiline_no_log(self, additionalInfo: str):
        self.infoLines.extend(additionalInfo.splitlines())

    def add_info_line_opt_log(self, additionalInfo: str, noLog: bool):
        self.infoLines.append(additionalInfo)
        if not noLog:
            logbook.info(additionalInfo)

    def add_info_multiline_opt_log(self, additionalInfo: str, noLog: bool):
        self.infoLines.extend(additionalInfo.splitlines())
        if not noLog:
            logbook.info(additionalInfo)

    def add_stats_line(self, statsLine: str):
        logbook.info(statsLine)
        self.statsLines.append(statsLine)

    def add_stats_multiline(self, statsLines: str):
        logbook.info(statsLines)
        self.statsLines.extend(statsLines.splitlines())

    def add_map_division(self, divisionMatrix: typing.Container[Tile] | MapMatrixSet, color: typing.Tuple[int, int, int], alpha: int = 128, thickness: int = 2):
        self._divisions.append((divisionMatrix, color, alpha, thickness))

    def add_map_zone(self, zoneMatrix: typing.Container[Tile] | MapMatrixSet, color: typing.Tuple[int, int, int], alpha: int = 15):
        """Note this doesn't do pure alpha...?"""
        self._zones.append((zoneMatrix, color, alpha))

    def color_path(self, pathColorer: PathColorer, renderOnBottom: bool = False):
        """
        Last path added = last path drawn, so later paths cover up earlier paths.
        If renderOnBottom = True, this path will be added to the bottom of the stack instead of the top.

        @param renderOnBottom: If renderOnBottom = True, this path will be added to the bottom of the stack instead of the top.
        """
        if not renderOnBottom:
            self.paths.append(pathColorer)
        else:
            self.paths.appendleft(pathColorer)

    def draw_diagonal_arrow_between_xy(
            self,
            fromX: float,
            fromY: float,
            toX: float,
            toY: float,
            label: str,
            color: typing.Tuple[int, int, int] | TargetStyle | int | None = None,
            alpha: int = 255,
            bidir: bool = False,
            colorFloor: int = 90,
            labelAlpha: int | None = None
    ):
        """
        color can be a tuple of ints, a targetstyle, or an int seed to use for the random color
        @param fromX:
        @param fromY:
        @param toX:
        @param toY
        @param label:
        @param color:
        @param alpha:
        @param bidir:
        @param colorFloor:
        @return:
        """
        colorRem = 256 - colorFloor
        hashBase = 0
        if color is None:
            if label:
                hashBase = hash(label)
            else:
                hashBase = random.randint(-1000000, 1000000)
        elif isinstance(color, TargetStyle):
            color = self.get_color_from_target_style(color)
        elif isinstance(color, int):
            hashBase = color
            color = None

        if color is None:
            r = abs((hashBase << 1) ^ 213415235)
            g = abs((hashBase >> 1) ^ 31532143)
            b = abs(hashBase ^ 814235423)

            color = colorFloor + r % colorRem, colorFloor + g % colorRem, colorFloor + b % colorRem

        self.arrows.append((fromX, fromY, toX, toY, label, color, alpha, bidir, labelAlpha))

    def draw_diagonal_arrow_between(
            self,
            fromTile: Tile,
            toTile: Tile,
            label: str,
            color: typing.Tuple[int, int, int] | TargetStyle | int | None = None,
            alpha: int = 255,
            bidir: bool = False,
            colorFloor: int = 90,
            labelAlpha: int | None = None
    ):
        """
        color can be a tuple of ints, a targetstyle, or an int seed to use for the random color
        @param fromTile:
        @param toTile:
        @param label:
        @param color:
        @param alpha:
        @param bidir:
        @param colorFloor:
        @return:
        """

        self.draw_diagonal_arrow_between_xy(fromTile.x, fromTile.y, toTile.x, toTile.y, label, color, alpha, bidir, colorFloor, labelAlpha)

    def add_border_gradient(
            self,
            tileA: Tile,
            tileB: Tile,
            colorA: typing.Tuple[int, int, int] | TargetStyle,
            colorB: typing.Tuple[int, int, int] | TargetStyle | None
    ):
        """
        Queue a border gradient line drawn along the shared border between two adjacent tiles.

        colorA is drawn as a 2px full-cell-spanning line along tileA's edge with tileB. If colorB is provided,
        it is drawn the same way along tileB's edge with tileA and the 1px black margin directly between the
        two tiles is drawn with the average of the two colors. If colorB is None, only colorA is drawn on
        tileA's side of the border and neither tileB's edge nor the 1px margin are altered. TargetStyle inputs
        are converted to RGB before storing.

        @param tileA: The first (source) tile whose shared border edge is colored with colorA.
        @param tileB: The second (dest) tile whose shared border edge is colored with colorB. Must be adjacent to tileA.
        @param colorA: The color (RGB tuple or TargetStyle) drawn along tileA's edge.
        @param colorB: The color (RGB tuple or TargetStyle) drawn along tileB's edge, or None to only draw colorA.
        @return:
        """
        if isinstance(colorA, TargetStyle):
            colorA = self.get_color_from_target_style(colorA)
        if isinstance(colorB, TargetStyle):
            colorB = self.get_color_from_target_style(colorB)

        self.border_gradients.append(BorderGradient(tileA.x, tileA.y, tileB.x, tileB.y, colorA, colorB))

    def add_info_multi_line(self, inputStr: str, lineLenChars: int = 80, childLineIndent: int = 2):
        subsLineStart = ''
        if childLineIndent > 1:
            subsLineStart = ' ' * (childLineIndent - 1)

        splitsByLine = inputStr.split('\n')
        for line in splitsByLine:
            splitBySpace = line.strip().split(' ')

            curPointInLine = 0
            curWords = []
            for word in splitBySpace:
                if curPointInLine + len(word) > lineLenChars:
                    self.add_info_line(' '.join(curWords))
                    curPointInLine = childLineIndent
                    curWords.clear()
                    curWords.append(subsLineStart)

                curWords.append(word)
                curPointInLine += len(word) + 1

            if len(curWords) > 1:
                self.add_info_line(' '.join(curWords))




