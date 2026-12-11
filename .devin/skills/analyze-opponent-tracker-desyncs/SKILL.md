# Analyze opponent tracker desyncs

Use this when asked why `OpponentTracker` fog gathered/city army estimates diverged from what
actually happened in a historical game, especially signs such as impossible negative fog army,
large hidden general armies that were underestimated, or 1v1 overestimates of fog city army.

Input is a grouped live-game folder such as
`C:\GeneralsLogs\GroupedLogs\Human.exe-1v1-2026-12-08_14-51-51---hXSsFBphG`.

## Run the analyzer

From `C:\src\generals-bot`:

```powershell
.\.venv\Scripts\python.exe LiveGameAnalysis\AnalyzeOpponentTrackerDesyncs.py `
  'C:\GeneralsLogs\GroupedLogs\<folder>---<replayId>' `
  --enemy <usernameOrPlayerIndex>
```

Useful options:

- `--enemy all` is the default and emits rows for every non-teammate. Prefer an exact username
  in FFA to keep the CSV small.
- `--include-current-resim` additionally runs the replay through the current bot in
  `botInitOnly` mode and fills `resim_*` columns. Leave this off when merely scanning games for
  desync turns; enable it when checking whether current code still reproduces the historical
  bug or whether a fix changed the replay accounting.
- `--max-turns N` is a quick smoke/debug cap, not a correct full-game analysis.
- `--out-dir <path>` overrides the default output root.

Default output directory:

```text
C:\cascade-debug-output\generals-bot\opponent-tracker-desync\<folder>\
```

Files:

- `<folder>_opponent_tracker_desyncs.csv` — one row per tracked enemy per turn.
- `<folder>_opponent_tracker_desync_summary.csv` — first/max mismatch turn summary per enemy.
- `exports\<replayId>\` — cached `.gior`, turn-1 replay dump, move export, and dump stdout/stderr.

The analyzer reuses `ReplayTools/ReplayTxtmapDump.js` through the replay-prediction scanner
infrastructure. It reconstructs the whole game from turn 1 and queues every player's recorded
moves, so truth does not depend on the bot's historical choices.

## How to read the CSV

### Row timing

A row labeled turn `T` is the post-update board state at turn `T`, matching `<T>.txtmap`.
Its `move_*` / `ff_move_*` / `capture_*` columns describe the recorded move about to be executed
on the transition `T -> T+1`. Therefore:

- `cycle_ff_*` columns include that pending move;
- `cycle_ff_*_observed` columns exclude it and are the right comparison for tracker state at
  turn `T`, because the tracker has only observed moves through `T-1 -> T`.

### Truth columns

`true_*` values are exact replay-simulation truth, using the tracking bot's fog-of-war visibility:

- `true_score`, `true_tiles`, `true_standing` (`score - tiles`);
- `true_visible_*` and `true_hidden_*` raw/standing army split by visibility;
- `true_hidden_city_*` includes hidden cities and generals;
- `true_hidden_noncity_*` is the exact fog non-city land distribution;
- `true_fog_cityraw_landexcess` is hidden city raw army plus hidden non-city excess-over-one;
- `true_general_army`, `true_general_tile`, `true_general_visible` are exact general state;
- `move_source_visible` / `move_dest_visible` are visibility bits from the bot perspective.

The friendly-to-friendly movement columns are evidence for reconstructing gathered army, but they
are **not themselves cumulative gathered army**:

- `ff_move_army_both_fog`: both endpoints hidden (strictest “still in fog” definition);
- `ff_move_army_any_fog`: either endpoint hidden;
- `ff_move_army_source_fog` / `ff_move_army_dest_fog`: directional variants;
- `ff_move_army_all`: all friendly-to-friendly movement regardless of visibility.

Use the strict column first, but check the variants before concluding the enemy did not gather:
frontier gather chains often have one visible endpoint.

The final accounting semantics are attribution-based, not movement-volume-based:

- every hidden tile has one baseline army plus optional ungathered excess, gathered excess, and
  city/general-attributed army;
- `2 -> 2` gathers only `1` army. The resulting `3` is conceptually `1` baseline, `1` still-
  ungathered excess from the destination, and `1` newly gathered excess from the source;
- destination excess becomes gathered only when that destination tile itself later moves;
- moving already-gathered army must not count it again;
- army attributed to a hidden city/general remains in that virtual bucket while hidden, even if it
  physically moves through fog. The operational full-fog pool is city/general-attributed army plus
  mobilized gathered excess.

When a hidden non-city tile is revealed, reconcile it as one transaction: exact queue-sized reveals
are treated as ungathered; otherwise the largest queued tile is the inferred unmoved base and only
`revealedRaw - inferredQueuedRaw` is gathered/emergent army. For example, a revealed raw `4` built
on an unmoved queued `2` deducts `2` gathered army, not all `3` movable army.

### Historical tracker columns

`hist_*` values are the exact serialized txtmap values the live bot had at that turn:

- `hist_fog_available` = `approximate_fog_army_available_total`;
- `hist_fog_city_army` = `approximate_fog_city_army`;
- `hist_pool_total` = gathered fog pool + fog city pool;
- `hist_queue_total`, `hist_queue_length`, `hist_queue_excess` (`total - length`), and
  `hist_queue_raw` describe the serialized ungathered fog-tile histogram;
- `hist_gathered_cycle` and the move counters are cycle-scoped tracker inference.

`resim_*` is the same set produced by current code when `--include-current-resim` is enabled.

## The most important interpretation rule

Do **not** treat negative `hist_fog_available` alone as proof that accounting is impossible or
that the total is wrong. OpponentTracker conserves raw score as:

```text
visible raw army + gather-queue raw sum + fog gathered pool + fog city pool = scoreboard score
```

The gather queue contains baseline 1s on hidden land. Therefore the tracker's implied total
hidden standing army is:

```text
hist_hidden_standing_estimate
  = hist_queue_excess + hist_fog_available + hist_fog_city_army
```

The CSV emits `hist_hidden_standing_estimate_minus_true`. In a normal accounting run this is
near zero because scoreboard score/tile count plus exact visible tiles already determine total
hidden standing army. The real uncertainty is **allocation** among ungathered land, gathered
mobile army, and city/general army—not the total hidden standing sum.

Likewise, do not compare `hist_pool_total` directly against all `true_hidden_standing` at round
boundaries: ungathered post-bonus land belongs in the gather queue, not in the already-mobilized
pool. Use these columns for different questions:

1. **Is raw score conservation broken?**
   `hist_raw_validation_error` should normally be `0`.
2. **Is hidden tile count/queue structure wrong?**
   `hist_queue_length_minus_true_hidden_noncity_tiles` and
   `hist_queue_minus_true_hidden_noncity_raw` should be near `0` once queues are populated.
   The length comparison intentionally excludes hidden cities/generals because those are not
   gather-queue tiles.
3. **Is total hidden standing allocation inconsistent?**
   `hist_hidden_standing_estimate_minus_true` should be near `0`; negative composite estimates
   are genuinely suspicious.
4. **Is city/general allocation wrong?**
   `hist_city_minus_true_hidden_city_raw` and
   `hist_city_minus_true_hidden_city_standing` are signed. Positive means overestimation;
   negative means underestimation.
5. **Is the already-mobilized pool wrong?**
   `hist_pool_total` versus exact state is inherently ambiguous because replay truth does not
   label whether excess land army is “ungathered” or already gathered. Use movement columns and
   city/general location reasoning rather than treating hidden standing as a direct oracle.

## Typical investigation workflow

1. Run the analyzer for the suspect enemy.
2. Read the summary CSV. Start at:
   - `first_abs_hidden_est_mismatch_ge_3/5` for true total-sum desyncs;
   - `max_abs_city_raw_mismatch_turn` for city/general allocation failures;
   - `first_negative_hist_hidden_standing_estimate` for genuinely impossible composite totals;
   - `max_abs_queue_mismatch_turn` for queue distribution failures.
3. Inspect detail rows around that turn. Look especially for sign flips in
   `hist_city_minus_true_hidden_city_raw`, big friendly-to-friendly move amounts, and turns when
   `true_general_visible` changes from 0 to 1.
4. Check whether the tracked player was moving army **onto** or **off** the general:
   - friendly moves into a hidden general increase true city army, but tracker missing-move
     inference usually treats them as ordinary gather/mobile army;
   - friendly moves off a hidden general decrease true city army, but the tracker cannot know
     the source was the general and usually leaves too much army in the city pool.
   This produces overestimation while the stack is traveling and underestimation after the
   general is left behind to rebuild.
5. Use `LiveGameAnalysis/GameLogTool.py grep` on the live log around the exact turn with
   patterns such as:

```powershell
.\.venv\Scripts\python.exe LiveGameAnalysis\GameLogTool.py grep <folder> `
  --from <turn-1> --to <turn+2> `
  --pattern 'UNDEREST OppTrack|OppTrack NEM|oppTracker _handle_emergences|E\+:|HV\+|V-|Validating team|FogCheck' `
  --context 1 --max-per-turn 100 `
  --out C:\cascade-debug-output\generals-bot\opponent-tracker-desync\ot_turns.txt
```

6. Treat negative `map.army_emergences` carefully. A negative unexplained residual on a tile
   that already has `delta.fromTile` is collision bookkeeping, not a hidden army departure.
   ArmyTracker filters these; OpponentTracker must not consume them as `abs(value)` emergences.
   In hXSsFBphG turn 141, a `-20` collision residual was incorrectly converted into a fake
   20-army emergence and drained the hidden city pool.

## Limitations and pitfalls

- Rows are per player, while `OpponentTracker` fog/city pools are team-scoped. This is exact
  for 1v1 and FFA singleton teams; in team games, compare team aggregates manually.
- Replay coordinates are internally consistent in the simulation, but for nonzero player
  indexes they can be rotationally/mirror-shifted relative to the live bot txtmap orientation.
  Use scalar columns for accounting and verify coordinates against the exported start map.
- `capture_defense_army` is pre-move defending army, not necessarily exact post-resolution cost;
  use `true_standing_spent_or_lost` for exact scoreboard-level cost including occupation.
- `true_standing_spent_or_lost` aggregates all combat/capture losses for that turn. It is exact
  macroscopically but not attributable to one move when multiple players fight.
- The historical txtmap state cannot be changed retroactively. `hist_*` shows the live bug;
  `resim_*` shows current code. Compare both after a fix.
- Full-game exports may extend a few turns past the final live txtmap while the simulator
  finalizes the replay; filter to turns present in the live folder when comparing `hist_*`.
