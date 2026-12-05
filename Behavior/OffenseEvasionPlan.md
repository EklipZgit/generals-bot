# Offensive Evasion: Implementation Plan

Status: first live implementation, including the turn-188 1v1 regression.
This is the live-integration plan, not a replacement for the original
[data aggregation plan](OffenseAnalyzerDataAggregationPlan.md).

## 1. Reproduce the opportunity

Use `Tests/test_OffenseAnalyzer.py::test_should_abuse_loop_for_offense_evasion`
and replay `kdtPWfeUM`, turn 188. The friendly attack stack starts at `(5,11)`,
the known enemy blocker is at `(4,12)`, and the bot believes the enemy general
is at `(2,14)` or `(4,16)`. Use those two hypotheses for analysis; the replay's
true general location is available only to the simulator and outcome assertions.
`(2,16)` is the far corner of the blocker search box, not a third general target.

The proposed default first move is `(5,11)->(6,11)`. Preserve the user's
`(frProof, enPath)` pairs and their existing budgets/outcome assertions:

| Enemy response | Movement budget | Expected proof outcome |
| --- | ---: | --- |
| Waits, chases, then uses other stacks to defend | 12 | Survive through round end with tile differential >12; no kill required |
| Goes right and splits | 12 | Loop away, survive, tile differential >5 |
| Goes up and continues toward our general | 10 | Dive and kill, survive, tile differential >5 |
| Goes up, then turns to defend | 12 | Keep taking land while evading, survive, tile differential >12 |

Keep the split-high and split-low friendly proof variants commented for now.
Keep the scripted proofs separate. The bot-driven regression requires cases
1, 3, and 4 with only the opponent's moves queued; case 2 can use a friendly
split and is not a v1 acceptance case. Assert the common opening with
`set_move_assertions` and assert outcomes after the bot adapts. The proof
line is a target, not a requirement to anticipate unrevealed moves. No
hardcoded replay moves or randomized play in the planner.

## 2. Turn a quick-kill candidate into explicit analyzer inputs

Use the QK candidate in `BotCombatOps.check_for_king_kills_and_races`, after
route and race evaluation but **before** constructing/returning its move or
setting `committed_quick_kill`. Keep candidate data distinct from an executable
kill move. A path rejected by evasion must not be reissued as the same dive
through the later QK fallthrough or mislabeled as an executable race backup.
Do not override existing emergency own-general defense, commitment, or
target restrictions.

- Pass playable friendly attack stacks, the evaluated enemy/team, all
  relevant general hypotheses, the QK path(s) and projected post-capture army,
  and whether a credible kill threat exists in this position. Use typed,
  slotted per-turn inputs; do not use `bot.targetPlayer` in place of the enemy
  for whom QK was evaluated.
- Start from the QK source and form the axis-aligned box that contains that
  source and all QK target hypotheses. Include blockers at Manhattan distance
  <=2 from the box (sum of x/y distances outside the box, inclusive).
  For the replay the box is `(2,11)` through `(5,16)`.
- Take each qualifying enemy stack outside that QK route's `tileSet` whose
  army available to block is at least the army expected to remain after
  the kill (`movable_blocker_army >= projected_remainder`). Equality blocks:
  zero survivors does not capture a general. Do not subtract an on-route defender
  twice. `Path.value` is documented as endpoint army; validate that the value
  used by this QK still means post-capture army, especially if a watchman
  reveal route replaced the concrete attack route. Do not use the risk cutoff
  or watchman route score as the remainder. The replay's expected check is
  roughly 19 remaining versus the known stack at `(4,12)`.
- Do not cap the input at the existing exploratory top three or require a
  fresh enemy movement. Seed all qualifying, currently known blockers
  independently, including stacks left by an enemy split. Do not sum
  hypothetical merges or generate friendly split moves in v1.
- When not racing, any otherwise eligible QK establishes a kill threat; no
  new odds threshold or comparison of the two stacks' distances to our
  general. When racing, use the existing QK race evaluator, including its
  conservative general-location coverage, time to death, and turn priority.
  Reuse its cutoff (`min(0.99, 0.95 * econRatio * econRatio)` for a lethal
  general race), not a new fixed 90% or nearest-spawn ETA. Do not admit a
  losing race or suppress unrelated lethal defense. Give the original QK
  route a chance to pass the same evaluator if the fog-reveal sweep fails:
  a sweep can save army by taking a detour that loses the race on turns.

## 3. Partition safe tiles and generate valued routes

Reuse the collective search in `Behavior/OffenseAnalyzer.py` with explicit
multi-source input on both sides. Keep one distance-first heap and correct
army affordability, recording same-tile and adjacent contact. Export one
`friendly_abusable` mask for this feature; contested, enemy-first, unreachable,
and unknown-to-the-analysis tiles are all ineligible. Keep predicted generals
as goals, not omniscient enemy-army seeds. A source is an origin, not a hop;
validate every move destination, including a final QK capture. A route from a
slower friendly must not inherit safety that only a different friendly source
could achieve at an earlier turn.

Do not replace this with two unrelated flood fills or prune at the first
strictly earlier opposing arrival: that mislabels `(8,14)` in the shifted
replay. Expanding only while within one move of the opposing wave passed the
current unit suite, but is a separate optimization; check cost asymmetry and
exhausted first-arrival stacks before making that the live rule.

Replace the exploratory boundary-ending path generation for this consumer
with one bounded run of
`SearchUtils.breadth_first_dynamic_max_per_tile_per_distance`. Reuse the
pre-Flow expansion integration in `ExpandUtils.py` for path mechanics and
the `ArmyTracker` dynamic-path searches for reference, not the single global
visited variant that discards alternatives in a tile. Start only from the
admitted friendly stacks. Advance away from each source only on shortest
legal movement layers in safe space (distance-first heap order **and** a
shortest-layer constraint); refuse obstacles, unsafe destinations, and
defense-blocked moves during generation. Preserve useful competing states
for the same tile/turn, including different remaining army and route value.
Return best feasible routes at useful lengths per source within the turn
budget, not just a single longest route or a path entering the boundary.

Use existing expansion capture economics for `base_econ` (target enemy land
is a swing, neutral land is a gain, friendly transit is not itself a capture).
When there is a credible kill threat **on the current turn**, calculate:

```text
proximity_bonus = min(5, max(0, intergeneral_distance / 2 - distance_to_enemy_targets))
route_score = base_econ + proximity_bonus
heap_key = (steps, -route_score, -base_econ, distance_to_enemy_targets, stable_tiebreak)
```

Value completed routes at each length using the same preference, so a modest
capture tradeoff can be worth keeping pressure on the target. The plan is a
forecast, not a commitment to spend the army on every predicted capture.
The opponent has to respond to the threat **now**; if they move the wrong way,
replan and take the safe dive. Do not prune or devalue a route because its
hypothetical later endpoint could no longer kill. Without a current threat,
remove both the bonus and the target-distance tiebreak and rank on pure econ
after steps. Keep the proximity preference separate from measured captures
and accept threatened tiles as inputs so a later city threat can use different
weighting. V1's live admission is through QK; no persisted threat just to open
an independent pure-econ mode after QK disappears.

## 4. Decide the QK and admit evasion into normal selection

1. **Certified dive:** If an independently viable QK route to at least one
   supported general hypothesis has every move destination in
   `friendly_abusable`, take the safe QK through the existing QK priority.
   Only certify and commit the actual safe route, not a speculative sweep
   suffix. Check viable alternatives rather than assuming the unrestricted
   best path is the only candidate; constrain route generation to the mask
   if needed and use the same QK army/race checks. Re-evaluate on the next
   observation.
2. **Blocked dive:** If no candidate is certified, withhold that QK before
   selection; try other eligible candidates normally. Submit safe evasion
   routes as valued `TilePlanInterface` options in `BotExpansionOps`'s
   `addlOptions` and `FlowExpansion`'s existing external-option knapsack.
   Double the full route's capture econ when there is a kill threat on the
   current turn. This approximates the opponent's lost capture opportunity
   while they respond to our forcing moves; later spending in a hypothetical
   route does not reduce it. Keep raw capture econ separately, use the
   proximity bonus for route preference, and do not multiply again on rebuild.
   Group alternative lengths from the same source so they cannot double-book
   its stack, while still allowing compatible work from another source.
   Respect the existing turn budget, conflicts, and defense reservations.
3. **Intercept exclusion:** Skip ordinary `ArmyInterception` for the paired
   offensive source and blockers while a credible kill threat remains and
   the race gate allows evasion. Pass the exclusion into candidate generation,
   not a blanket ban on intercepts against that player or on defending our
   general. A reservation against the same blocker must not pin the forcing
   stack before the solve; a packed evasion replaces the response to that
   stack's general dive. Other friendly armies and unrelated threats keep
   their normal defense behavior.
4. **Execution:** At the existing interception packed-option check, check for
   a packed evasion first. Use the same scheduling and immediate execution
   path as a packed interception; if both are packed and ready, evasion
   plays first. Do not add an earlier move-selection slot or promote an
   evasion the knapsack did not pack. Keep existing emergency defense and
   unrelated commitments. If no useful safe option is available, fall
   through to normal selection. Recompute from visible information each
   turn with stable ties; any cross-turn intent must round-trip via txtmap.

Use `bot.viewInfo.add_info_line` at the real decision point. The requested
blocked-dive message (stable blocker order, `|` separator) is:

```text
skipping QK because {blocker_tiles} can int. Found {best_value:.1f}v/{best_turns}t ({best_value / best_turns:.2f}vt) OA
```

Use an explicit `no legal OA option` verdict when there is no positive-work
option; no artificial `0t` ratio. Log selection/commitment changes at the
existing decision seam, not per candidate.

## 5. Validation and rollout

- Add focused units for blocker cutoff, exact equality, inside/on/outside
  the two-tile box (including corners), on-path exclusion, wrong team, and
  multi-source frontiers on **both** sides. Test overlapping threats, an
  independent second blocker that changes the safe corridor, two compatible
  friendly sources, and preservation of the existing replay tile assertions.
- Unit-test route admission and shortest layers, multiple lengths, remaining
  army feasibility, capped bias and pure-econ mode. Show that the entire
  route gets 2x capture econ when the current threat is live even if its
  hypothetical endpoint would not threaten a kill. Cover a safe QK to one
  of two hypotheses, no safe QK, and empty evasion output.
- Prove the renamed continuation subtests, then run the bot-driven versions.
  Verify that packed evasion plays in the interception slot, takes priority
  when both are packed, and does not suppress unrelated or lethal defense.
  Use targeted QK, general-trade/defense, and expansion tests rather than
  the full continuation suite.
- Live QK currently submits one concrete friendly source per candidate; the
  analyzer also accepts multiple sources. Grouping multiple simultaneous QK
  candidates, initiating friendly splits, and city threats are follow-ups.
