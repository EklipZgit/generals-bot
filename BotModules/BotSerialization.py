from __future__ import annotations
from BehaviorAlgorithms.ExpansionPlanPersistence import deserialize_persisted_options, restore_segmented_option
from BehaviorAlgorithms.LaunchPlanOption import CommittedFogLaunch, CommittedGatherBranch, FogLaunchContact, FogLaunchDeadline

import typing

import logbook
from BotModules.BotCentralDefense import BotCentralDefense
from BotModules.BotProbeHunt import load_probe_hunt_from_resume_data
from BotModules.BotStateQueries import BotStateQueries
from Directives import Timings
from EarlyExpandUtils import deserialize_city_expansion_plan
from FfaGeneralPlacement import GeneralLandEvidence
from History import History
from Interfaces import MapMatrixInterface
from MapMatrix import MapMatrix, MapMatrixSet
from Models.Move import Move
from Sim.TextMapLoader import TextMapLoader
from StrategyModels import ExpansionPotential
from base.client.map import Tile, new_value_grid, PLAYER_CHAR_BY_INDEX


if typing.TYPE_CHECKING:
    from ArmyTracker import ArmyTracker
    from bot_ek0x45 import EklipZBot

class BotSerialization:
    @staticmethod
    def load_resume_data(bot: EklipZBot, resume_data: typing.Dict[str, str], skip_island_restore: bool = False):
        if f'bot_target_player' in resume_data:  # ={self.player}')
            bot.targetPlayer = int(resume_data[f'bot_target_player'])
            if bot.targetPlayer >= 0:
                bot.targetPlayerObj = bot._map.players[bot.targetPlayer]
            bot.opponent_tracker.targetPlayer = bot.targetPlayer
        if f'targetPlayerExpectedGeneralLocation' in resume_data:  # ={self.targetPlayerExpectedGeneralLocation.x},{self.targetPlayerExpectedGeneralLocation.y}')
            bot.targetPlayerExpectedGeneralLocation = BotStateQueries.parse_tile_str(bot, resume_data[f'targetPlayerExpectedGeneralLocation'])
        if f'bot_locked_launch_point' in resume_data:
            bot.locked_launch_point = BotStateQueries.parse_tile_str(bot, resume_data[f'bot_locked_launch_point'])
        if f'bot_is_all_in_losing' in resume_data:  # ={self.is_all_in_losing}')
            bot.is_all_in_losing = BotStateQueries.parse_bool(bot, resume_data[f'bot_is_all_in_losing'])
        if f'bot_all_in_losing_counter' in resume_data:  # ={self.all_in_losing_counter}')
            bot.all_in_losing_counter = int(resume_data[f'bot_all_in_losing_counter'])
        if f'bot_stealth_cannot_kill_counter' in resume_data:
            bot.stealth_all_in_cannot_kill_counter = int(resume_data[f'bot_stealth_cannot_kill_counter'])

        # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_gather_kill_commitment_txtmap_round_trip -
        # older fixtures omit these fields; defaults preserve the uncommitted state.
        if f'bot_gather_kill_target' in resume_data:
            bot.committed_gather_kill_target = BotStateQueries.parse_tile_str(bot, resume_data[f'bot_gather_kill_target'])
        else:
            bot.committed_gather_kill_target = None
        if f'bot_gather_kill_player' in resume_data:
            bot.committed_gather_kill_player = int(resume_data[f'bot_gather_kill_player'])
        else:
            bot.committed_gather_kill_player = -1
        if f'bot_gather_kill_arrival_turn' in resume_data:
            bot.committed_gather_kill_arrival_turn = int(resume_data[f'bot_gather_kill_arrival_turn'])
        else:
            bot.committed_gather_kill_arrival_turn = -1

        # Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_quick_kill_wrp_hunt_after_enemy_takes_city:
        # restore the undefendable-hunt hysteresis dumped by BotRendering (defaults cover older fixtures).
        if f'bot_stealth_hunt_last_evaluation_turn' in resume_data:
            bot.stealth_hunt_last_evaluation_turn = int(resume_data[f'bot_stealth_hunt_last_evaluation_turn'])
        if f'bot_stealth_hunt_last_evaluated_army' in resume_data:
            bot.stealth_hunt_last_evaluated_army = int(resume_data[f'bot_stealth_hunt_last_evaluated_army'])
        if f'bot_stealth_hunt_last_evaluated_enemy_defense' in resume_data:
            bot.stealth_hunt_last_evaluated_enemy_defense = int(resume_data[f'bot_stealth_hunt_last_evaluated_enemy_defense'])

        # ECONOMY_README.md 'Efficiency cutoff': restore last round's gather-efficiency
        # floor so resumed games judge conduit efficiency with the same bar. The rolling
        # per-turn evidence is loaded as well; without it, legacy scalar-only resumes keep
        # that scalar frozen instead of recomputing from one rehydrated compatibility move.
        if bot.flow_analyzer is not None:
            if f'bot_flow_gather_efficiency_cutoff' in resume_data:
                bot.flow_analyzer.efficiency_cutoff = float(resume_data[f'bot_flow_gather_efficiency_cutoff'])
            bot.flow_analyzer.load_efficiency_window_state(resume_data, bot._map.turn)

        if f'bot_is_all_in_army_advantage' in resume_data:  # ={self.is_all_in_army_advantage}')
            bot.is_all_in_army_advantage = BotStateQueries.parse_bool(bot, resume_data[f'bot_is_all_in_army_advantage'])
        if f'bot_is_winning_gather_cyclic' in resume_data:  # ={self.is_all_in_army_advantage}')
            bot.is_winning_gather_cyclic = BotStateQueries.parse_bool(bot, resume_data[f'bot_is_winning_gather_cyclic'])
        if f'bot_all_in_army_advantage_counter' in resume_data:  # ={self.all_in_army_advantage_counter}')
            bot.all_in_army_advantage_counter = int(resume_data[f'bot_all_in_army_advantage_counter'])
        if f'bot_all_in_army_advantage_cycle' in resume_data:  # ={self.all_in_army_advantage_cycle}')
            bot.all_in_army_advantage_cycle = int(resume_data[f'bot_all_in_army_advantage_cycle'])
        # Tests/test_AllIn.py::AllInTests.test_should_stop_allinning_and_city_after_failed_attack:
        # Preserve resume-only all-in/city and failed-attack state so continuation tests mirror the live failed attack branch.
        if f'bot_all_in_city_behind' in resume_data:
            bot.all_in_city_behind = BotStateQueries.parse_bool(bot, resume_data[f'bot_all_in_city_behind'])
        if f'bot_defend_economy' in resume_data:
            bot.defend_economy = BotStateQueries.parse_bool(bot, resume_data[f'bot_defend_economy'])

        if f'bot_attack_failed_turn' in resume_data:
            bot.attackFailedTurn = int(resume_data[f'bot_attack_failed_turn'])
        if f'bot_count_failed_quick_attacks' in resume_data:
            bot.countFailedQuickAttacks = int(resume_data[f'bot_count_failed_quick_attacks'])
        if f'bot_count_failed_high_depth_attacks' in resume_data:
            bot.countFailedHighDepthAttacks = int(resume_data[f'bot_count_failed_high_depth_attacks'])
        if f'bot_last_target_attack_turn' in resume_data:
            bot.lastTargetAttackTurn = int(resume_data[f'bot_last_target_attack_turn'])
        deadlineData = resume_data.get('bot_fog_launch_deadline')
        bot.fog_launch_deadline = None
        if deadlineData is not None:
            player, cutoff = map(int, deadlineData.split(','))
            bot.fog_launch_deadline = FogLaunchDeadline(player, cutoff)

        if f'bot_force_far_gathers' in resume_data:
            bot.force_far_gathers = BotStateQueries.parse_bool(bot, resume_data[f'bot_force_far_gathers'])
        if f'bot_force_far_gathers_turns' in resume_data:
            bot.force_far_gathers_turns = int(resume_data[f'bot_force_far_gathers_turns'])
        if f'bot_force_far_gathers_sleep_turns' in resume_data:
            bot.force_far_gathers_sleep_turns = int(resume_data[f'bot_force_far_gathers_sleep_turns'])

        if f'bot_timings_launch_timing' in resume_data:
            # self.timings = None
            # if self._map.turn % 50 != 0:
            cycleTurns = bot._map.turn + bot._map.remainingCycleTurns
            disallowEnemyGather = False
            if f'bot_timings_disallow_enemy_gather' in resume_data:
                disallowEnemyGather = BotStateQueries.parse_bool(bot, resume_data[f'bot_timings_disallow_enemy_gather'])
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army:
            # Resume timing state must preserve whether enemy/neutral gathering was allowed. Live BotTimings defaults this to False, so old saves without this field should not become more defensive by disabling enemy gathers.
            bot.timings = Timings(0, 0, 0, 0, 0, cycleTurns, disallowEnemyGather=disallowEnemyGather)
            bot.timings.launchTiming = int(resume_data[f'bot_timings_launch_timing'])
            bot.timings.splitTurns = int(resume_data[f'bot_timings_split_turns'])
            bot.timings.quickExpandTurns = int(resume_data[f'bot_timings_quick_expand_turns'])
            bot.timings.cycleTurns = int(resume_data[f'bot_timings_cycle_turns'])

        if f'bot_is_rapid_capturing_neut_cities' in resume_data:  # ={self.is_rapid_capturing_neut_cities}')
            bot.is_rapid_capturing_neut_cities = BotStateQueries.parse_bool(bot, resume_data[f'bot_is_rapid_capturing_neut_cities'])
        if f'bot_is_blocking_neutral_city_captures' in resume_data:  # ={self.is_blocking_neutral_city_captures}')
            bot.is_blocking_neutral_city_captures = BotStateQueries.parse_bool(bot, resume_data[f'bot_is_blocking_neutral_city_captures'])
        if f'bot_was_allowing_neutral_cities_last_turn' in resume_data:
            bot.was_allowing_neutral_cities_last_turn = BotStateQueries.parse_bool(bot, resume_data[f'bot_was_allowing_neutral_cities_last_turn'])
        if f'bot_city_capture_plan_tiles' in resume_data:
            # Tests/test_CityContestation.py CityContestationTests.test_should_serialize_and_deserialize_city_capture_plan_tiles:
            # Preserve the existing city capture plan across resume so CITY_SAFETY_NEGS existing-plan can use those negatives.
            bot.city_capture_plan_tiles = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'bot_city_capture_plan_tiles'])
        if f'bot_city_capture_plan_last_updated' in resume_data:
            # Tests/test_CityContestation.py CityContestationTests.test_should_serialize_and_deserialize_city_capture_plan_tiles:
            # The existing-plan branch depends on the plan timestamp being close to the resumed turn.
            bot.city_capture_plan_last_updated = int(resume_data[f'bot_city_capture_plan_last_updated'])
        if f'bot_last_targeted_neut_city' in resume_data:
            # UnitTests/test_FfaEndgame.py::FfaEndgameTests.test_last_targeted_neutral_city_txtmap_round_trip:
            # this target feeds CityAnalyzer's cross-turn relevance bonus, so a resume must keep
            # the same neutral-city commitment instead of re-breaking ties one turn later.
            bot.cityAnalyzer.last_targeted_neut_city = BotStateQueries.parse_tile_str(bot, resume_data[f'bot_last_targeted_neut_city'])
        if f'bot_finishing_exploration' in resume_data:  # ={self.finishing_exploration}')
            bot.finishing_exploration = BotStateQueries.parse_bool(bot, resume_data[f'bot_finishing_exploration'])
        if f'bot_targeting_army' in resume_data:  # ={self.targetingArmy.tile.x},{self.targetingArmy.tile.y}')
            bot.targetingArmy = bot.get_army_at(BotStateQueries.parse_tile_str(bot, resume_data[f'bot_targeting_army']))
        else:
            bot.targetingArmy = None
        if f'bot_cur_path' in resume_data:  # ={str(self.curPath)}')
            bot.curPath = TextMapLoader.parse_path(bot._map, resume_data[f'bot_cur_path'])
        else:
            bot.curPath = None
        # A segmented flow plan committed to curPath round-trips as a persisted-option
        # record (bot_cur_flow_path) plus priority/delay/turn metadata instead of the
        # legacy Path string.  Restore it as a ReinjectedPlanOption via
        # restore_segmented_option - exact moves and segment boundaries, no revalue -
        # and stamp flow_cur_path_advanced_turn with the dumped board turn so init_turn
        # does not advance an already-advanced snapshot a second time on this board.
        if f'bot_cur_flow_path' in resume_data:
            _cur_flow_records = deserialize_persisted_options(resume_data[f'bot_cur_flow_path'])
            if len(_cur_flow_records) > 0:
                bot.curPath = restore_segmented_option(
                    bot._map, _cur_flow_records[0],
                    int(resume_data.get('bot_cur_flow_path_delay', '0')))
                bot.curPathPrio = int(resume_data.get('bot_cur_flow_path_prio', '-1'))
                bot.flow_cur_path_advanced_turn = int(resume_data.get('bot_cur_flow_path_turn', '-1'))
                fogLaunchData = resume_data.get('bot_cur_fog_launch')
                if fogLaunchData is not None and bot.curPath is not None:
                    contactTurn, enemyArmy, targetPlayer, marchMoves = map(int, fogLaunchData.split(','))
                    if bot.curPath.length > marchMoves:
                        # Legacy snapshots prebaked the gather into curPath; only an active
                        # march may resume, while gathers must re-bid from current fog state.
                        bot.curPath = None
                        bot.curPathPrio = -1
                    else:
                        bot.curPath = CommittedFogLaunch(
                            [move for move in bot.curPath.get_move_list() if move is not None],
                            bot.curPath.econValue,
                            FogLaunchContact(contactTurn, enemyArmy, targetPlayer, marchMoves))
                elif resume_data.get('bot_cur_gather_branch') == 'True' and bot.curPath is not None:
                    bot.curPath = CommittedGatherBranch(tuple(move for move in bot.curPath.get_move_list() if move is not None))
        committedQuickKill = resume_data.get('bot_committed_quick_kill')
        bot.committed_quick_kill = (
            TextMapLoader.parse_path(bot._map, committedQuickKill) if committedQuickKill is not None else None)
        bot.committed_quick_kill_cutoff = (
            int(resume_data.get('bot_committed_quick_kill_cutoff', '0')) if bot.committed_quick_kill is not None else 0)
        if f'bot_last_move' in resume_data:
            bot.last_move = BotSerialization.convert_string_to_move(bot, resume_data[f'bot_last_move'])
        else:
            bot.last_move = None
        # Tests/test_AllIn.py::AllInTests.test_should_keep_active_probe_when_rear_army_becomes_larger:
        # restore the committed probe head next to last_move - the head-advance
        # check compares against the same executed move this restores.
        load_probe_hunt_from_resume_data(bot, resume_data)
        # UnitTests/test_GatherLeafMoveTracking.py::test_last_leaf_gather_move_survives_txtmap_round_trip:
        # Restore the behavior-affecting gather-branch continuation but not the transient candidate list.
        # The one-shot skip prevents the first post-resume init from treating that necessarily empty
        # transient list as evidence that a non-gather move displaced the continuation.
        if f'bot_last_leaf_gather_move' in resume_data:
            bot.last_leaf_gather_move = BotSerialization.convert_string_to_move(bot, resume_data[f'bot_last_leaf_gather_move'])
        else:
            bot.last_leaf_gather_move = None
        bot.last_leaf_moves.clear()
        bot.skip_leaf_gather_move_update_for_resume = True

        # Tests/test_Gather.py::GatherTests.test_should_not_late_gather_through_drained_1s:
        # restore the round-frozen leaf snapshot. Absent on legacy fixtures: stays None
        # and the first post-resume scan snapshots that turn instead (frozen from there).
        if 'bot_round_capture_leaf_moves' in resume_data:
            leafData = resume_data['bot_round_capture_leaf_moves']
            bot.round_capture_leaf_moves = [
                BotSerialization.convert_string_to_move(bot, moveStr)
                for moveStr in leafData.split(';') if moveStr
            ]
            bot.round_capture_leaf_moves_round = int(resume_data.get('bot_round_capture_leaf_moves_round', '-1'))
        else:
            bot.round_capture_leaf_moves = None
            bot.round_capture_leaf_moves_round = -1

        # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests - restore the accumulation cursor
        # with the per-player combat losses so a pre-turn-50 resume cannot double-count the same update.
        if 'First25AnnihilatedArmyLastTurn' in resume_data:
            bot.armyTracker.first25_annihilated_army_last_turn = int(resume_data['First25AnnihilatedArmyLastTurn'])

        for player in bot._map.players:
            char = PLAYER_CHAR_BY_INDEX[player.index]
            if f'{char}Emergences' in resume_data:
                bot.armyTracker.emergenceLocationMap[player.index] = BotSerialization.convert_string_to_float_map_matrix(bot, resume_data[f'{char}Emergences'])
            elif f'targetPlayerExpectedGeneralLocation' in resume_data and player.index == bot.targetPlayer and len(bot._map.players[bot.targetPlayer].tiles) > 0:
                # only do the old behavior when explicit emergences arent available.
                bot.armyTracker.emergenceLocationMap[bot.targetPlayer][bot.targetPlayerExpectedGeneralLocation] = 5
            if f'{char}ValidGeneralPos' in resume_data:
                bot.armyTracker.valid_general_positions_by_player[player.index] = BotSerialization.convert_string_to_bool_map_matrix_set(bot, resume_data[f'{char}ValidGeneralPos'])
            # Soft-elimination state round-trips with the candidate set; absent
            # on legacy fixtures (empty set / re-enabled, matching rehydrate).
            if f'{char}SoftGenElim' in resume_data:
                bot.armyTracker.soft_eliminated_general_tiles_by_player[player.index] = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'{char}SoftGenElim'])
            if resume_data.get(f'{char}SoftGenElimDisabled', '0') == '1':
                bot.armyTracker.general_soft_elimination_disabled.add(player.index)
            if f'{char}TilesEverOwned' in resume_data:
                bot.armyTracker.tiles_ever_owned_by_player[player.index] = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'{char}TilesEverOwned'])
            if f'{char}InitialExpansionTileCount' in resume_data:
                bot.armyTracker.initial_expansion_tile_counts[player.index] = int(resume_data[f'{char}InitialExpansionTileCount'])
            if f'{char}InitialExpansionTileCountTurn' in resume_data:
                bot.armyTracker.initial_expansion_tile_count_turns[player.index] = int(resume_data[f'{char}InitialExpansionTileCountTurn'])
            if f'{char}First25AnnihilatedArmy' in resume_data:
                bot.armyTracker.first25_annihilated_army_by_player[player.index] = int(resume_data[f'{char}First25AnnihilatedArmy'])
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
            # the large-first-emergence flood is a one-time evidence-construction
            # event. Restore its marker so post-resume emergence re-limiting does
            # not layer the small-radius frontier flood back over that evidence.
            if resume_data.get(f'{char}LargeFirstEmergenceWeighted', '0') == '1':
                bot.armyTracker.large_first_emergence_weighted_players.add(player.index)
            if f'{char}LargeFirstEmergenceWeightedTurn' in resume_data:
                weightedTurn = int(resume_data[f'{char}LargeFirstEmergenceWeightedTurn'])
                if weightedTurn > 0:
                    bot.armyTracker.large_first_emergence_weighted_turns[player.index] = weightedTurn
            if f'{char}UneliminatedEmergences' in resume_data:
                bot.armyTracker.uneliminated_emergence_events[player.index] = BotSerialization.convert_string_to_tile_int_dict(bot, resume_data[f'{char}UneliminatedEmergences'])
            if f'{char}UneliminatedEmergenceCityPerfectInfo' in resume_data:
                bot.armyTracker.uneliminated_emergence_event_city_perfect_info[player.index] = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'{char}UneliminatedEmergenceCityPerfectInfo'])
            else:
                bot.armyTracker.uneliminated_emergence_event_city_perfect_info[player.index] = {t for t in bot.armyTracker.uneliminated_emergence_events[player.index].keys()}
            if f'{char}UnrecapturedEmergences' in resume_data:
                bot.armyTracker.unrecaptured_emergence_events[player.index] = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'{char}UnrecapturedEmergences'])
            else:
                pUnelim = bot.armyTracker.uneliminated_emergence_events[player.index]
                pUnrecaptured = bot.armyTracker.unrecaptured_emergence_events[player.index]
                for t in bot._map.get_all_tiles():
                    if t in pUnelim:
                        pUnrecaptured.add(t)
            # Joint FFA general-placement land evidence; absent on legacy fixtures
            # (empty dict -> discovered-tile bootstrap on first refresh).
            # Tests: UnitTests/test_FfaGeneralPlacement.py
            if f'{char}GeneralLandEvidence' in resume_data:
                bot.armyTracker.ffa_general_land_evidence[player.index] = BotSerialization.convert_string_to_general_land_evidence(bot, resume_data[f'{char}GeneralLandEvidence'])

            fairnessKey = f'{char}SpawnFairness'
            fairnessWeights: MapMatrixInterface[float] | None = None
            if fairnessKey in resume_data:
                fairnessWeights = BotSerialization.convert_string_to_float_map_matrix(
                    bot,
                    resume_data[fairnessKey])
            BotSerialization.load_spawn_fairness_weights(
                bot.armyTracker,
                player.index,
                fairnessWeights,
                resume_data)

        # Retained ex-general exclusion anchors for joint FFA placement; absent on
        # legacy fixtures (empty set -> rediscovered organically).
        if 'FFAExGeneralBlockers' in resume_data:
            bot.armyTracker.ffa_general_placement.ex_general_blockers = BotSerialization.convert_string_to_tile_set(bot, resume_data['FFAExGeneralBlockers'])

        # Persisted joint FFA predicted-general positions; absent on legacy
        # fixtures (positions stay [] -> first refresh places randomly as
        # before). Restored slots become sticky no-info priors, but only after
        # the first refresh revalidates them against current evidence and known
        # generals, so invalidate() must force that recompute.
        # Tests: UnitTests/test_FfaGeneralPlacement.py,
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_roundtrip_ffa_predicted_general_positions
        if 'FFAPredictedGeneralPositions' in resume_data:
            bot.armyTracker.ffa_general_placement.positions = BotSerialization.convert_string_to_general_positions(
                bot, resume_data['FFAPredictedGeneralPositions'])
            bot.armyTracker.ffa_general_placement.invalidate()

        if f'TempFogTiles' in resume_data:
            tiles = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'TempFogTiles'])
            for tile in tiles:
                tile.isTempFogPrediction = True
            if len(tiles) > 0:
                for player in bot._map.players:
                    if not bot._map.is_player_on_team_with(bot._map.player_index, player.index):
                        bot.armyTracker.should_recalc_fog_land_by_player[player.index] = False

        # Tests/test_ArmyTracker.py ArmyTrackerTests.test_should_not_create_phantom_visible_army:
        # The TempFogTiles block above disables the enemy fog-land rebuild on resume. If the
        # serialized predicted enemy general location was not covered by those temp fog tiles it
        # stays a neutral (player == -1) tile. Flow expansion then anchors the enemy-general island
        # on a non-target-team (neutral) tile, producing a degenerate / INFEASIBLE min-cost-flow
        # graph (and, when that neutral tile has no island, a NoneType crash). Force the fog-land
        # builder to re-run for the target player so the predicted general tile gets attributed to
        # the enemy before expansion runs.
        # Also handle the case where the predicted general tile is incorrectly owned by the friendly
        # team (not just neutral), which also produces an INFEASIBLE graph by anchoring on a friendly
        # island instead of an enemy island.
        # The fog-land builder is skipped on is_pre_resume_init_turn, so we need to ensure it runs
        # on the current turn by setting the flag and also setting is_pre_resume_init_turn=False.
        if (
                bot.targetPlayer >= 0
                and bot.targetPlayerExpectedGeneralLocation is not None
                and (
                        bot.targetPlayerExpectedGeneralLocation.player == -1
                        or bot._map.is_player_on_team_with(bot._map.player_index, bot.targetPlayerExpectedGeneralLocation.player)
                )
        ):
            bot.armyTracker.should_recalc_fog_land_by_player[bot.targetPlayer] = True

        if f'DiscoveredNeutral' in resume_data:
            tiles = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'DiscoveredNeutral'])
            for tile in tiles:
                tile.discoveredAsNeutral = True
        if f'DefensiveSpanningTree' in resume_data:
            bot.defensive_spanning_tree = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'DefensiveSpanningTree'])
        # missing key (old txtmaps) -> empty list, i.e. no carried plans, matching a fresh game
        bot.persisted_expansion_options = deserialize_persisted_options(resume_data.get('PersistedExpOpts', ''))
        if f'FriendlyCitySpanningTree' in resume_data:
            bot.friendly_city_spanning_tree = BotSerialization.convert_string_to_tile_set(bot, resume_data[f'FriendlyCitySpanningTree'])

        if 'is_custom_map' in resume_data:
            bot._map.is_custom_map = bool(resume_data['is_custom_map'])
        if 'walled_city_base_value' in resume_data:
            bot._map.walled_city_base_value = int(resume_data['walled_city_base_value'])
            bot._map.is_walled_city_game = True

        if 'PATHABLE_CITY_THRESHOLD' in resume_data:
            Tile.PATHABLE_CITY_THRESHOLD = int(resume_data['PATHABLE_CITY_THRESHOLD'])
            Tile.recalc_all_derived(bot._map.tiles_by_index)
            bot._map.distance_mapper.recalculate()
            bot._map.update_reachable()
        else:
            Tile.PATHABLE_CITY_THRESHOLD = 5  # old replays, no cities were ever pathable.
            Tile.recalc_all_derived(bot._map.tiles_by_index)

        if bot.targetPlayerExpectedGeneralLocation:
            BotCentralDefense.rebuild_intergeneral_analysis_for_central_defense(bot)

        # Rebuild islands from serialized data if available (overrides the recalculate_tile_islands done in init).
        # LiveGameAnalysis/ScanRecentGamesForGeneralPrediction.py passes skip_island_restore=True: some
        # live-dump island_ids matrices contain tiles with no leaf-island entry, which crashes
        # rebuild_islands_from_ids, and the analyzer's general-prediction metrics don't consume
        # tile islands anyway — the fresh recalculate_tile_islands from init is sufficient.
        if 'island_ids' in resume_data and not skip_island_restore:
            island_id_matrix = BotSerialization.convert_string_to_island_id_matrix(bot, resume_data['island_ids'])
            Tile.recalc_all_derived(bot._map.tiles_by_index)
            bot.tileIslandBuilder.rebuild_islands_from_ids(island_id_matrix)

        bot.win_condition_analyzer.load_city_contestation_history_from_map_data(resume_data)
        bot.win_condition_analyzer.load_projected_loss_all_in_state_from_map_data(resume_data)
        bot.win_condition_analyzer.load_recapture_lines_from_map_data(resume_data)
        # UnitTests/test_WinConditionArmyUseExpectation.py::WinConditionArmyUseExpectationTests.test_legacy_txtmap_backfills_true_before_turn_150:
        # explicit serialized state wins; absent early-test fixtures backfill the small-board expectation.
        bot.win_condition_analyzer.load_expect_to_use_all_army_this_round_from_map_data(resume_data)
        logbook.info(
            f'BOT_SERIALIZATION_PRE_OT_LOAD turn={bot._map.turn} '
            f'targetPlayer={bot.targetPlayer} '
            f'teamIdsByPlayer={bot._map.team_ids_by_player_index} '
            f'otCurrentStatsKeys={[k for k in sorted(resume_data.keys()) if k.startswith("ot_") and "_stats_" in k and "_c_" not in k]}'
        )
        bot.opponent_tracker.load_from_map_data(resume_data)
        teamStatsNoneByTeam = {team: bot.opponent_tracker.current_team_cycle_stats[team] is None for team in bot.opponent_tracker._team_indexes}
        logbook.info(
            f'BOT_SERIALIZATION_POST_OT_LOAD turn={bot._map.turn} '
            f'targetPlayer={bot.targetPlayer} '
            f'teamStatsNoneByTeam={teamStatsNoneByTeam}'
        )
        BotSerialization.load_army_tracker_seen_tiles(bot, resume_data)
        if bot.targetPlayer >= 0:
            bot._lastTargetPlayerCityCount = bot.opponent_tracker.get_current_team_scores_by_player(bot.targetPlayer).cityCount

        bot.last_init_turn = bot._map.turn - 1

        # Tests/test_Expansion.py::ExpansionTests.test_should_value_all_city_capture_plan_segments:
        # never discard an uncommitted city/F25 plan on continuation load; older fixtures without
        # the key still resume with no plan and naturally cold-recalculate one.
        bot.city_expand_plan = deserialize_city_expansion_plan(
            bot._map, resume_data.get('bot_city_expand_plan', ''))
        bot.expansion_plan = ExpansionPotential(0, 0, 0, None, [], 0.0, bot._map.turn)
        bot.enemy_expansion_plan = None

        loadedArmies = TextMapLoader.load_armies(bot._map, resume_data)
        if len(loadedArmies) == 0:
            for army in bot.armyTracker.armies.values():
                army.last_moved_turn = bot._map.turn - 3

            if bot.targetingArmy:
                bot.targetingArmy.last_moved_turn = bot._map.turn - 1

            for army in bot.armyTracker.armies.values():
                if army.tile.discovered:
                    army.last_moved_turn = bot._map.turn - 1
                else:
                    army.last_moved_turn = bot._map.turn - 5

        else:
            bot.armyTracker.armies = loadedArmies

        # UnitTests/test_BotSerialization.py::BotSerializationTests.test_last_moved_tiles_survive_txtmap_resume:
        # Apply this after load_armies because legacy army loading uses army.last_moved_turn as a
        # fallback tile timestamp; the serialized tile value is authoritative movement-completion state.
        TextMapLoader.load_last_moved_tiles(bot._map, resume_data)

        bot.history = History()

        # Rehydrate the scoped prior-turn move BotRendering dumped next to segmented
        # persisted flow options (bot_flow_prior_move=<turn>:<moves>).  Only the entry
        # whose turn equals this board's turn-1 is restored into the fresh History, so
        # a stale or mismatched key cannot inject an unrelated move; next turn's
        # reinjection and the init_turn cache advance then classify the real submitted
        # move.  The resumed bot_last_move is deliberately NOT copied into history:
        # the production dump is taken after submission on the same board turn, before
        # that turn's move has executed, so it is not a completed prior-turn move.
        prior_move_raw = resume_data.get('bot_flow_prior_move')
        if prior_move_raw:
            prior_turn_raw, _, prior_moves_raw = prior_move_raw.partition(':')
            if prior_turn_raw.isdigit() and int(prior_turn_raw) == bot._map.turn - 1:
                bot.history.move_history[int(prior_turn_raw)] = [
                    BotSerialization.convert_string_to_move(bot, mv)
                    for mv in prior_moves_raw.split(';') if mv]

        # force a rebuild
        bot.cityAnalyzer.reset_reachability()
        bot.last_central_defense_signature = None
        bot.is_pre_resume_init_turn = False

        return

    @staticmethod
    def convert_int_tile_2d_array_to_string(bot: EklipZBot, rows: typing.List[typing.List[int]]) -> str:
        return ','.join([str(rows[tile.x][tile.y]) for tile in bot._map.get_all_tiles()])

    @staticmethod
    def convert_float_tile_2d_array_to_string(bot: EklipZBot, rows: typing.List[typing.List[float]]) -> str:
        return ','.join([f'{rows[tile.x][tile.y]:.2f}' for tile in bot._map.get_all_tiles()])

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_serialization_round_trip_and_missing_matrix_rebuild - restore saved weights directly and rebuild legacy resumes that lack the matrix.
    @staticmethod
    def load_spawn_fairness_weights(
            armyTracker: ArmyTracker,
            player: int,
            weights: MapMatrixInterface[float] | None,
            resume_data: typing.Dict[str, str]) -> None:
        """Load saved weights, rebuild marked resumes, or disable legacy resumes."""
        eligible = armyTracker._is_spawn_fairness_active()
        enemyPlayer = 1 - armyTracker.map.player_index

        if weights is not None:
            if not eligible:
                armyTracker.disable_spawn_fairness_for_legacy_resume(
                    restore_eliminated_positions=False)
                return
            armyTracker.spawn_fairness_active = True
            armyTracker.spawn_fairness_weights_by_player[player] = weights
            if player == enemyPlayer:
                armyTracker.spawn_fairness_initialized = True
                armyTracker._reset_spawn_fairness_eliminated_tiles(enemyPlayer)
                armyTracker.eliminate_negative_spawn_fairness_positions()
            return

        hasResumeData = bool(resume_data) or armyTracker.map.resume_data_is_txtmap
        if not hasResumeData:
            if eligible:
                armyTracker.spawn_fairness_active = True
                if (player == enemyPlayer
                        and not armyTracker.spawn_fairness_initialized):
                    armyTracker.initialize_spawn_fairness_weights()
            return

        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_island_ids_resume_recomputes_and_reapplies_eliminations - the bot began writing island_ids on 2026-05-06, after the server's 2025-11-22 fair-spawn overhaul; only that marker makes an older resume safe to recompute.
        if 'island_ids' in resume_data:
            if eligible:
                armyTracker.spawn_fairness_active = True
                if player == enemyPlayer:
                    # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend
                    # - a serialized bValidGeneralPos already encodes every
                    # elimination live play applied, so the recomputed weights
                    # must not re-eliminate on top of it: the recompute reads
                    # the resume-turn map (revealed cities and fog-guessed
                    # obstacles as walls), which diverges from the spawn-time
                    # weights live play used and silently strips candidate
                    # positions the live game still considered valid.
                    validPositionsKey = f'{PLAYER_CHAR_BY_INDEX[player]}ValidGeneralPos'
                    armyTracker.initialize_spawn_fairness_weights(
                        apply_eliminations=not bool(
                            resume_data.get(validPositionsKey)))
            return

        if player != enemyPlayer:
            return
        validPositionsKey = f'{PLAYER_CHAR_BY_INDEX[player]}ValidGeneralPos'
        armyTracker.disable_spawn_fairness_for_legacy_resume(
            restore_eliminated_positions=validPositionsKey not in resume_data)

    @staticmethod
    def convert_int_map_matrix_to_string(bot: EklipZBot, mapMatrix: MapMatrixInterface[int]) -> str:
        # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
        # matrix raw is already tile_index-ordered exactly like get_all_tiles; avoid re-inflating
        # and re-indexing every Tile object for each of the many per-player resume matrices.
        return ','.join([str(value) for value in mapMatrix.raw])

    @staticmethod
    def convert_float_map_matrix_to_string(bot: EklipZBot, mapMatrix: MapMatrixInterface[float]) -> str:
        return ','.join([f'{value:.2f}' for value in mapMatrix.raw])

    @staticmethod
    def convert_bool_map_matrix_to_string(bot: EklipZBot, mapMatrix: MapMatrixInterface[bool] | MapMatrixSet) -> str:
        return ''.join(["1" if value else "0" for value in mapMatrix.raw])

    @staticmethod
    def convert_army_tracker_seen_tiles_to_string(bot: EklipZBot) -> str:
        data = []
        for player in bot._map.players:
            playerChar = PLAYER_CHAR_BY_INDEX[player.index]
            seenTiles = bot.armyTracker.seen_tiles_by_player[player.index]
            data.append(f'seen_tiles_{playerChar}={BotSerialization.convert_bool_map_matrix_to_string(bot, seenTiles)}')
        return '\n'.join(data)

    @staticmethod
    def load_army_tracker_seen_tiles(bot: EklipZBot, resume_data: typing.Dict[str, str]):
        for player in bot._map.players:
            key = f'seen_tiles_{PLAYER_CHAR_BY_INDEX[player.index]}'
            if key in resume_data:
                bot.armyTracker.seen_tiles_by_player[player.index] = BotSerialization.convert_string_to_bool_map_matrix(bot, resume_data[key])

    @staticmethod
    def convert_tile_set_to_string(bot: EklipZBot, tiles: typing.Set[Tile] | None) -> str:
        """
        Serialize a tile set to a per-tile '0'/'1' bitmap string (tile_index order).

        @param bot: The bot whose _map defines the tile ordering.
        @param tiles: The tile set to serialize, or None (serializes as the empty/all-zero bitmap).
        @return: A string of '0'/'1' characters, one per tile in bot._map.get_all_tiles().
        """
        # UnitTests/test_fix_serialization_none.py SerializationNoneTests.test_should_serialize_none_tile_set_as_empty_bitmap:
        # The txtmap dump (BotRendering.dump_turn_data_to_string) serializes bot.defensive_spanning_tree and
        # bot.friendly_city_spanning_tree through here. bot_ek0x45.py intentionally resets both attributes to None
        # after the bot captures a friendly city so they get rebuilt by the next spanning-tree recompute pass; when
        # the per-turn dump scope runs before that recompute (the analyze sections are skipped on some turns), this
        # function received None and crashed with TypeError, trashing the field in the txtmap. The txtmap dump is a
        # debug/resume facility and must never crash, so a None set is serialized as the empty (all-zero) bitmap,
        # which deserializes back to an empty set via convert_string_to_tile_set.
        if tiles is None:
            tiles = set()
        # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
        # Tile equality/hash are tile_index identity, so this preserves the bitmap exactly while
        # hashing each member once instead of hashing every Tile object once per map cell.
        tile_indexes = {tile.tile_index for tile in tiles}
        return ''.join(["1" if tile_index in tile_indexes else "0" for tile_index in range(len(bot._map.tiles_by_index))])

    @staticmethod
    def convert_tile_int_dict_to_string(bot: EklipZBot, tiles: typing.Dict[Tile, int]) -> str:
        values_by_index = {tile.tile_index: value for tile, value in tiles.items()}
        return ','.join([str(values_by_index.get(tile_index, '')) for tile_index in range(len(bot._map.tiles_by_index))])

    @staticmethod
    def convert_general_land_evidence_to_string(bot: EklipZBot, evidence: typing.Dict[Tile, GeneralLandEvidence]) -> str:
        """
        Serialize per-player FFA general-placement land evidence as sorted
        'tileIndex:firstSeenTurn:playerTileCount:transferredFlag' entries joined by
        ','. The frozen playerTileCount preserves the 1/max(1,tileCount) weight
        across resume; transferredFlag preserves witnessed-transfer zero weight.
        Tests: UnitTests/test_FfaGeneralPlacement.py
        """
        entries = sorted(
            (tile.tile_index, ev.first_seen_turn, ev.player_tile_count, 1 if ev.transferred else 0)
            for tile, ev in evidence.items())
        return ','.join(f'{tileIndex}:{firstSeen}:{tileCount}:{transferred}' for tileIndex, firstSeen, tileCount, transferred in entries)

    @staticmethod
    def convert_string_to_general_land_evidence(bot: EklipZBot, data: str) -> typing.Dict[Tile, GeneralLandEvidence]:
        """
        Inverse of convert_general_land_evidence_to_string. Missing/empty data
        (legacy fixtures) yields an empty dict so first refresh bootstraps from
        actually-discovered enemy tiles only.
        """
        evidence: typing.Dict[Tile, GeneralLandEvidence] = {}
        if data == '':
            return evidence
        for entry in data.split(','):
            tileIndexRaw, firstSeenRaw, tileCountRaw, transferredRaw = entry.split(':')
            tile = BotSerialization.get_tile_by_tile_index(bot, int(tileIndexRaw))
            evidence[tile] = GeneralLandEvidence(
                tile=tile,
                first_seen_turn=int(firstSeenRaw),
                player_tile_count=int(tileCountRaw),
                transferred=transferredRaw == '1')
        return evidence

    @staticmethod
    def convert_general_positions_to_string(bot: EklipZBot) -> str:
        """
        Serialize joint FFA predicted-general positions as one row-major
        tile_index per map player (player.index order), '-1' for no position.
        positions == [] (placement never refreshed) still emits one '-1' slot
        per player so the vector always has exactly len(players) slots.
        Tests: UnitTests/test_FfaGeneralPlacement.py
        """
        positions = bot.armyTracker.ffa_general_placement.positions
        playerCount = len(bot._map.players)
        slots: typing.List[str] = []
        for playerIndex in range(playerCount):
            tile = positions[playerIndex] if playerIndex < len(positions) else None
            slots.append(str(tile.tile_index) if tile is not None else '-1')
        return ','.join(slots)

    @staticmethod
    def convert_string_to_general_positions(bot: EklipZBot, data: str) -> typing.List[Tile | None]:
        """
        Inverse of convert_general_positions_to_string. Requires exactly
        len(map.players) comma-separated slots, each '-1' or a valid row-major
        tile_index; raises ValueError on malformed slot counts, non-integer
        slots, values below -1, or out-of-range indices. Resolved tiles always
        come from the resumed bot's own map, never the source bot's objects.
        Tests: UnitTests/test_FfaGeneralPlacement.py
        """
        playerCount = len(bot._map.players)
        maxTileIndex = bot._map.cols * bot._map.rows - 1
        slots = data.split(',')
        if len(slots) != playerCount:
            raise ValueError(
                f'FFAPredictedGeneralPositions expects {playerCount} slots, got {len(slots)}')
        positions: typing.List[Tile | None] = []
        for slot in slots:
            if slot == '-1':
                positions.append(None)
                continue
            signless = slot[1:] if slot.startswith('-') else slot
            if not signless.isdecimal():
                raise ValueError(
                    f'FFAPredictedGeneralPositions slot {slot!r} is not an integer')
            tileIndex = int(slot)
            if tileIndex < 0 or tileIndex > maxTileIndex:
                raise ValueError(
                    f'FFAPredictedGeneralPositions slot {slot!r} outside valid range [0, {maxTileIndex}]')
            positions.append(BotSerialization.get_tile_by_tile_index(bot, tileIndex))
        return positions

    @staticmethod
    def convert_move_to_string(move: Move) -> str:
        return f'{move.source.x},{move.source.y}>{move.dest.x},{move.dest.y}>{move.move_half}'

    @staticmethod
    def convert_string_to_int_tile_2d_array(bot: EklipZBot, data: str) -> typing.List[typing.List[int]]:
        arr = new_value_grid(bot._map, -1)

        values = data.split(',')
        i = 0
        prev = None
        for v in values:
            tile = BotSerialization.get_tile_by_tile_index(bot, i)
            arr[tile.x][tile.y] = int(v)

            prev = tile
            i += 1

        return arr

    @staticmethod
    def convert_string_to_float_tile_2d_array(bot: EklipZBot, data: str) -> typing.List[typing.List[float]]:
        arr = new_value_grid(bot._map, 0.0)

        values = data.split(',')
        i = 0
        for v in values:
            tile = BotSerialization.get_tile_by_tile_index(bot, i)
            if v != '':
                arr[tile.x][tile.y] = float(v)
            i += 1

        return arr

    @staticmethod
    def convert_string_to_bool_map_matrix(bot: EklipZBot, data: str) -> MapMatrixInterface[bool]:
        matrix = MapMatrix(bot._map, False)
        i = 0
        for v in data:
            if v == "1":
                tile = BotSerialization.get_tile_by_tile_index(bot, i)
                matrix[tile] = True
            i += 1

        return matrix

    @staticmethod
    def convert_string_to_bool_map_matrix_set(bot: EklipZBot, data: str) -> MapMatrixSet:
        matrix = MapMatrixSet(bot._map)
        i = 0
        for v in data:
            if v == "1":
                tile = BotSerialization.get_tile_by_tile_index(bot, i)
                matrix.add(tile)
            i += 1

        return matrix

    @staticmethod
    def convert_string_to_int_map_matrix(bot: EklipZBot, data: str) -> MapMatrixInterface[int]:
        matrix = MapMatrix(bot._map, -1)
        values = data.split(',')
        i = 0
        for v in values:
            tile = BotSerialization.get_tile_by_tile_index(bot, i)
            matrix[tile] = int(v)
            i += 1

        return matrix

    @staticmethod
    def convert_string_to_float_map_matrix(bot: EklipZBot, data: str) -> MapMatrixInterface[float]:
        matrix = MapMatrix(bot._map, -1.0)
        values = data.split(',')
        i = 0
        for v in values:
            tile = BotSerialization.get_tile_by_tile_index(bot, i)
            matrix[tile] = float(v)
            i += 1

        return matrix

    @staticmethod
    def convert_string_to_tile_set(bot: EklipZBot, data: str) -> typing.Set[Tile]:
        outputSet = set()
        i = 0
        for v in data:
            if v == "1":
                tile = BotSerialization.get_tile_by_tile_index(bot, i)
                outputSet.add(tile)
            i += 1

        return outputSet

    @staticmethod
    def convert_string_to_tile_int_dict(bot: EklipZBot, data: str) -> typing.Dict[Tile, int]:
        outputSet = {}
        i = 0
        for v in data.split(','):
            if v != "N" and v != '':
                tile = BotSerialization.get_tile_by_tile_index(bot, i)
                outputSet[tile] = int(v)
            i += 1

        return outputSet

    @staticmethod
    def convert_string_to_move(bot: EklipZBot, data: str) -> Move:
        sourceRaw, destRaw, moveHalfRaw = data.split('>')
        sourceXRaw, sourceYRaw = sourceRaw.split(',')
        destXRaw, destYRaw = destRaw.split(',')
        source = bot._map.GetTile(int(sourceXRaw), int(sourceYRaw))
        dest = bot._map.GetTile(int(destXRaw), int(destYRaw))
        return Move(source, dest, moveHalfRaw.lower() == 'true')

    @staticmethod
    def get_tile_by_tile_index(bot: EklipZBot, tileIndex: int) -> Tile:
        x, y = BotSerialization.convert_tile_server_index_to_friendly_x_y(bot, tileIndex)
        return bot._map.GetTile(x, y)

    @staticmethod
    def convert_tile_server_index_to_friendly_x_y(bot: EklipZBot, tileIndex: int) -> typing.Tuple[int, int]:
        y = tileIndex // bot._map.cols
        x = tileIndex % bot._map.cols
        return x, y

    @staticmethod
    def convert_island_builder_to_string(bot: EklipZBot, island_builder) -> str:
        """
        Serialize island unique_ids per tile as a flat list in tile_index order.
        Format: island_ids=id0,id1,id2,... (index = tile_index)
        None values are stored as empty string '' like other serialization methods.
        This format can be directly loaded into a MapMatrix[int | None].raw field.
        """
        tile_ids = []
        for tile in bot._map.tiles_by_index:
            island = island_builder.tile_island_lookup.raw[tile.tile_index]
            tile_ids.append(str(island.unique_id) if island is not None else '')
        return f'island_ids={",".join(tile_ids)}'

    @staticmethod
    def convert_string_to_island_id_matrix(bot: EklipZBot, data: str) -> MapMatrixInterface[int | None]:
        """
        Parse island_ids string and return a MapMatrix of island unique_ids.
        Returns None for tiles with no island (empty string).
        The format is a flat comma-separated list in tile_index order.
        """
        matrix = MapMatrix(bot._map, None)
        values = data.split(',')
        for tile_idx, id_str in enumerate(values):
            if id_str == '':
                matrix.raw[tile_idx] = None
            else:
                matrix.raw[tile_idx] = int(id_str)
        return matrix
