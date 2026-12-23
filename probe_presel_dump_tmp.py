"""Dump V2 preselection groups/candidates on the bigger_end_of_round_option
fixture's first intercept turn (t368), with an ASCII map for visual check."""
import sys
import io
from contextlib import redirect_stdout, redirect_stderr

sys.path.insert(0, r'C:\src\generals-bot\Tests')
sys.path.insert(0, r'C:\src\generals-bot')

import logbook
logbook.Logger('root').disabled = True

import Behavior.ArmyInterceptionPreselection as PS  # noqa: E402
import Behavior.ArmyInterceptorV2 as V2MOD  # noqa: E402
from Tests.test_ArmyInterception import ArmyInterceptionTests  # noqa: E402
from Sim.GameSimulator import GameSimulatorHost  # noqa: E402

MAP_FILE = 'GameContinuationEntries/should_intercept_threat_with_bigger_end_of_round_option___8rl7QQlMn---0--368.txtmap'
TRUE_MAP_FILE = 'GameContinuationEntries/should_intercept_threat_with_bigger_end_of_round_option___8rl7QQlMn---0--368.truemap.txtmap'
EN_MOVES = ('10,15->10,14->11,14->11,13->11,12->11,11->11,10->12,10->13,10->13,9->13,8->13,7->13,6->13,5->14,5'
            '  9,20->9,19->9,18->10,18  6,16->6,15->7,15->8,15->9,15->10,15  10,18->10,17->10,16')


def threat_label(context):
    try:
        parts = []
        for th in context.interception.threats:
            p = th.path
            parts.append(f'{p.start.tile.x},{p.start.tile.y}->{p.end.tile.x},{p.end.tile.y}')
        return ' | '.join(parts)
    except Exception:
        return '?'


def render_map(sim_map, general, enemyGeneral, marks=None):
    marks = marks or {}
    x0, x1, y0, y1 = 8, 19, 3, 16
    fr_team = general.player
    en_team = enemyGeneral.player
    lines = ['    ' + ''.join(str(x % 10) for x in range(x0, x1 + 1))]
    for y in range(y0, y1 + 1):
        row = f'{y:2d}  '
        for x in range(x0, x1 + 1):
            t = sim_map.GetTile(x, y)
            ch = ' '
            if t is not None:
                if getattr(t, 'isMountain', False):
                    ch = 'M'
                elif getattr(t, 'isGeneral', False):
                    pl = getattr(t, 'player', -1)
                    ch = 'F' if pl == fr_team else ('E' if pl == en_team else 'g')
                else:
                    pl = getattr(t, 'player', -1)
                    army = getattr(t, 'army', 0) or 0
                    if pl == fr_team:
                        ch = 'F' if army == 0 else (str(army) if army < 10 else '+')
                    elif pl == en_team:
                        ch = 'E' if army == 0 else (str(army) if army < 10 else '+')
                    else:
                        ch = '.' if army == 0 else (str(army) if army < 10 else '+')
            if (x, y) in marks:
                ch = marks[(x, y)]
            row += ch
        lines.append(row)
    return '\n'.join(lines)


def dump_call(idx, rec, sim_map, general, enemyGeneral):
    ctx = rec['context']
    fr = rec['friendly_reach']
    groups = rec.get('groups') or []
    selected = rec.get('selected') or set()
    print(f'\n{"=" * 78}\nCALL {idx} turn={rec["turn"]} threat={threat_label(ctx)}')
    print(f'candidates={len(rec["candidates"])} groups={len(groups)} selected={len(selected)}')

    marks = {}
    try:
        for th in ctx.interception.threats:
            for t in th.path.tileList:
                marks[(t.x, t.y)] = 'T'
    except Exception:
        pass
    sel_chokes = set()
    for g in groups:
        ct = g.winner.choke_tile
        if id(g) in selected:
            sel_chokes.add((ct.x, ct.y))
        else:
            marks.setdefault((ct.x, ct.y), 'c')
    for xy in sel_chokes:
        marks[xy] = 'S'
    # never overwrite generals
    for y in range(3, 17):
        for x in range(8, 20):
            tt = sim_map.GetTile(x, y)
            if tt is not None and getattr(tt, 'isGeneral', False):
                marks.pop((x, y), None)
    print('--- map (T=threat path, S=SELECTED choke, c=dropped choke, F/E=teams, digit=army, +=army>=10, M=mount) ---')
    print(render_map(sim_map, general, enemyGeneral, marks))

    srcs = fr.candidate_sources
    tiles_by_index = ctx.tiles_by_index
    print('\n--- GROUPS ---')
    for g in groups:
        w = g.winner
        st = w.wave_state
        src = srcs[w.source_index] if w.source_index < len(srcs) else None
        src_xy = f'{src.x},{src.y}' if src is not None else '?'
        verdict = 'SELECTED' if id(g) in selected else 'dropped'
        route_xy = '>'.join(f'{tiles_by_index[ti].x},{tiles_by_index[ti].y}' for ti in g.route)
        print(f'  #{g.v1_order:2d} {verdict:8s} choke={w.choke_tile.x},{w.choke_tile.y} d={w.depth} '
              f'src={src_xy} army={w.friendly_army} key={w.group_key} '
              f'estVT={g.estimated_value_per_turn:.2f} estBlk={g.estimated_blocked:.1f} estT={g.estimated_turns} '
              f'netArmy={st.net_army if st else "?"} capPts={st.cap_points if st else "?"}')
        print(f'        route: {route_xy}')
        if g.alternatives:
            alts = [f'{a.choke_tile.x},{a.choke_tile.y}/d{a.depth}/s{a.source_index}' for a in g.alternatives]
            print(f'        alts : {", ".join(alts)}')

    table = rec.get('result_table') or {}
    print('\n--- emitted native rows (cur_dist: val blk rem bci wci rc reqDelay army) ---')
    for d in sorted(table):
        e = table[d]
        print(f'  d={d}: val={e.this_value:.2f} blk={e.damage_blocked:.1f} rem={e.enemy_army_left_after_intercept} '
              f'bci={e.best_case_intercept_moves} wci={e.worst_case_intercept_moves} '
              f'rc={e.recapture_turns} reqDelay={e.required_delay} army={e.friendly_army_reaching_intercept}')


def main():
    t = ArmyInterceptionTests('test_should_intercept_threat_with_bigger_end_of_round_option')
    t.use_v2_interception = True
    map_, general, enemyGeneral = t.load_map_and_generals(TRUE_MAP_FILE, 368, fill_out_tiles=True)
    rawMap, _ = t.load_map_and_general(MAP_FILE, respect_undiscovered=True, turn=368)
    map_.GetTile(13, 5).army = 15
    rawMap.GetTile(13, 5).army = 15
    map_.GetTile(10, 15).army = 35
    rawMap.GetTile(10, 15).army = 35

    t.enable_search_time_limits_and_disable_debug_asserts()
    simHost = GameSimulatorHost(map_, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
    simHost.queue_player_moves_str(1, EN_MOVES)
    bot = t.get_debug_render_bot(simHost, general.player)

    captured = []
    current = [None]

    orig_eval = PS.evaluate_preselected
    orig_build = PS.build_preselection_groups
    orig_select = PS.select_preselection_groups

    def eval_wrap(interceptor, context, friendly_reach, candidates):
        rec = {'context': context, 'friendly_reach': friendly_reach,
               'candidates': list(candidates), 'turn': simHost.sim.turn,
               'groups': None, 'selected': None, 'result_table': None}
        captured.append(rec)
        current[0] = rec
        try:
            res = orig_eval(interceptor, context, friendly_reach, candidates)
            rec['result_table'] = res.table
            return res
        finally:
            current[0] = None

    def build_wrap(interceptor, context, candidates):
        groups = orig_build(interceptor, context, candidates)
        if current[0] is not None:
            current[0]['groups'] = groups
        return groups

    def select_wrap(groups):
        selected = orig_select(groups)
        if current[0] is not None:
            current[0]['selected'] = {id(g) for g in selected}
        return selected

    PS.build_preselection_groups = build_wrap
    PS.select_preselection_groups = select_wrap
    # evaluate_preselected is imported by-name into ArmyInterceptorV2's
    # namespace, so the dispatch site must be patched there.
    V2MOD.evaluate_preselected = eval_wrap

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        simHost.run_sim(run_real_time=False, turn_time=0.25, turns=2)

    print(f'captured {len(captured)} evaluate_preselected calls')
    sim_map = simHost.sim.sim_map
    for i, rec in enumerate(captured):
        if rec.get('groups') is None:
            continue
        dump_call(i, rec, sim_map, general, enemyGeneral)


if __name__ == '__main__':
    main()
