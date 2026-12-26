# Economic axioms of generals.io (for this bot)

This document captures the fundamental gather-vs-expand economics that the bot's
move planning is (or should be) based on. `Behavior/FlowAnalyzer.py` implements
the "must-gather-together" analysis built on these rules. Keep this file updated
as the model of the game's economy evolves.

## Mechanics recap

- Moving army out of a tile leaves exactly 1 army behind on the source tile.
- A tile with 1 army moves 0 army - gathering or traversing a 1 is a **completely
  wasted move** (the move spends a turn but transports nothing).
- Every owned tile produces +1 army once per round (50 turns). Cities and the
  general produce faster (per 2 turns / per turn respectively).
- Capturing needs strictly more army than the defender; the leftover stays.
- Econ = tiles owned per round boundary. Army = the fuel that buys captures.
  Moves = the currency everything is priced in.

### Terminology: what a "turn" is

Throughout this document and the codebase, **one turn = one movement
opportunity** (a single move). Production ticks (cities +1, and land +1 at the
round boundary) fire every 2 turns, so a round is 50 turns = 25 production
ticks. The main game's UI counts those production ticks as its "turns" instead,
so 1 game-UI turn = 2 of our turns. When discussing positions with the user,
"turns" may mean either movement turns or city-bonus turns depending on what
the user has in mind (in-game UI/replay turn counters count city-bonus ticks;
the bot's sims, txtmap turn numbers, and logs count movement turns) - ask for
clarification when unsure, because the difference is a factor of two in every
race calculation.

## Econ value per turn

Spending the rest of the round capturing enemy tiles is the baseline: about
**2.2 econ value per turn (v/t)**. Count all moves in the plan, including the
moves to reach enemy land. These bands are approximate and can overlap.

| Econ v/t | Value | Typical plan |
| --- | --- | --- |
| >2.5 | Extreme | A few moves with a huge impact: an intercept that blocks heavy damage or prevents a city capture, or contesting an enemy city we expect to hold for many turns. Usually take these greedily, then knapsack the rest. |
| 1.7-2.5 | Very high | Capture lines or recapture lines: roughly 20% of moves to reach enemy land, then the rest capturing it. |
| 1.4-1.8 | High | Naive launches that spend much of the route crossing our own land. The main purpose of a launch is to set up intercepts on enemy captures and prevent heavy forcing damage, not just to reach enemy land. |
| 1.1-1.4 | Above average | Important neutral captures or leaf moves. |
| 0.9-1.1 | Normal | Filler while waiting for an intercept or delaying enemy captures near their general when we expect an intercept. |
| 0.6-0.9 | Low | Usually an earlier mistake, e.g. gathering 2s that should have expanded at 1.0 v/t. |
| <0.6 | Terrible | Almost never worth playing; usually means we put ourselves in a terrible position. |

The exception for low or terrible v/t is round 2 or 3 after spending all the
army on our land: inefficiently rallying the last general army may be the only
option left.

### Move-planning glossary

- **Capture line:** a route that spends most of its moves capturing enemy land.
- **Recapture line:** a route to take back land the enemy captured.
  `RecaptureLine` tracks connected enemy-believed tiles closer to our general
  than theirs, away from the predicted enemy attack path.
- **Launch:** sending out army to intercept enemy captures and limit forcing damage.
- **Guaranteed-kill window:** the temporary position after the enemy spends
  their main/general army (usually visible through the scoreboard and a city
  gain) where a concrete maximum-army route can reach their narrow general-position
  candidates before production and gathering rebuild the defense.
- **Leaf move:** use the local code meaning. In expansion, `bot.leafMoves` and
  `captureLeafMoves` are frontier candidates; in gather, leaf ordering chooses
  which move to play from an already-built gather forest.

### Core fog risk is an econ adjustment

An expansion bid entering enemy-side core fog doesn't win a bonus just for
meeting the forecast army, or become illegal for falling short. Compare army
left after the bid's priced captures with the enemy estimate at contact. Charge
up to 1 econ per missing army, capped by the turns the enemy has to recapture
our 1s. Charge the worst shortfall once for the round's fight; later arrivals
can't fund earlier contact. After a funded fight, each 3 spare army buys up
to one additional 2-econ enemy capture if a reachable, unclaimed tile and a
move remain in the same knapsack. A fog intercept that already prices its
contact and follow-ups doesn't get priced again by the core sink.

### Recapture lines are cleanup, not a large-army magnet

A recapture-line tile is still fundamentally an enemy-tile capture: the normal
enemy capture value already prices the zero-sum round-end swing (we gain the
tile, they lose it). Any additional recapture-line weighting is only a small
certainty premium because the line is off the enemy's predicted rally corridor.
It must never scale large enough to make each tiny tile look like an
extreme-value intercept.

Ownership certainty is a tiebreak, not a separate priority tier. A tile visible
as enemy, or last directly observed as enemy and now in fog, is reliable
enemy-capture evidence; an undiscovered temp-fog enemy prediction is only an
inference. Capture scoring may give observed enemy land a small certainty
premium over temp-fog predictions, but econ v/t and executable contiguity
remain primary.

That distinction matters for army assignment. A large forward army that can
spend the rest of the round moving through contiguous enemy land must do so:
every move both captures and sinks the army deeper toward hostile production.
Short recapture salients behind that frontier are cleanup work for the general,
new production, or small local armies that can finish them before the round
boundary. Sending the main forward column into such a salient strands it in a
dead end and then spends further moves escaping through low-value friendly or
neutral tiles - the same army-utilization loss as idling part of the stack.
Recapture lines remain valuable when no better contiguous enemy capture line
can use those moves, but their low risk does not make them infinitely valuable.

The same contiguity constraint applies to abstract post-intercept recapture
extensions. Once the intercept path is captured, each projected follow-up
recapture still costs a move and enough lead army to take the next enemy tile;
a dead-end salient cannot feed one recapture per turn merely because the
intercepting stack is large. Projected capacity must be bounded by the
contiguous target-team ground reachable from the intercept tail, excluding
captures already explicitly priced on the intercept path. Otherwise the
abstract extension becomes a fantasy capture line and can steal the forward
army from a real deep capture line. When the intercept tail is still inside
friendly land, however, part of that recapture budget can instead represent
tiles the inbound enemy is about to capture before the collision; an
ownership-only contiguity bound must not zero those future recaptures.

Interception value is the damage a plan removes from the enemy's best
remaining play, not the damage it could block if they willingly fight.
A branch worth at least half the best enemy v/t can invalidate a catch
until the bot can show a timed response to it. Different continuations
can count once the enemy direction is visible and there is still time to
respond. Compare the credit that remains with captures we must give up to
spend the same turns; arriving after the damage is done earns no credit
for preventing it.

Projected launch follow-up captures obey the same army-capacity rule. They are
captures by the moving lead army, not free map-wide income: after the concrete
route, each capture must leave one army behind and defeat the next defender.
A launch that arrives with little or no surviving lead army cannot project the
rest of the round as enemy captures. Without that constraint, the backwards
assignment looks artificially good: the small general appears to project deep
captures while the large forward army wastes its real moves on short cleanup.
(Live example: `Nlre3Gi9F` turn 132 - the 32 on (11,11) belonged on the deep
westward enemy line, while the short (9,12)-(9,11)-(8,11) salient was general
cleanup.)
A round launch is a gather and a concrete march to a predicted intercept.
Different departures may reach different contacts; compare the army delivered
by each schedule against fog risk at its own contact, and reserve the winning
schedule's turns and stacks before filling the round with captures. Once a
funded gather starts, capture slack may shrink but may not regenerate just
because the fog ETA moved later on the next solve. Unfunded staging is a
fallback; it does not reserve turns or army against a ready city bid that
passed the same round-plan feasibility checks.

## Gather vs expand efficiency ladder

When deciding whether a friendly tile should be **gathered** (moved onto a
friendly tile toward where the army is needed) or **expanded** (moved onto a
neutral/enemy tile for econ), the tile's army size determines the right answer.
The comparison unit is "econ points per move":

- Expanding onto a neutral: 1 move, +1 tile = **1 econ per move**.
- Gathering a tile of size N: 1 move, relocates N-1 army one step toward the
  front. No econ directly, but the consolidated army buys captures later.
- Gather-then-capture-enemy-1: 2 moves total (1 gather + 1 capture). Capturing
  an enemy tile is worth ~2 econ (we gain a tile, they lose one).

| Tile size | Correct use | Why |
|-----------|-------------|-----|
| 4+ | **Gather.** Almost never expand onto neutral land. | Move-positive gather-vs-capture: the army it carries into enemy trails of 1s out-produces the 1-econ expansion. Gathering it and then capturing with it beats expanding it. |
| 3 | **Break-even.** Gather or expand both fine. | Gather(1 move) + capture an enemy 1 (1 move) = 2 econ for 2 moves - the same as expanding the 3 onto two neutrals (2 econ for 2 moves). |
| 2 | **Prefer expand** onto neutrals. | Gather(1 move) + a follow-up capture (1 move) yields at most ~2 econ over 2 moves, and often only 1 (neutral capture), i.e. ~2x worse than spending those moves expanding - expansion also grows the frontier for future rounds. Gathering 2s is move-negative vs expansion. |
| 1 | **Never gather/traverse.** | Moves 0 army; the move is entirely wasted. Having to pass through a 1 to reach gatherable army is pure loss. |

Corollary: an army trail of 1s and 2s between a large tile and the front makes
that large tile expensive to collect - every conduit 1 wastes a move, every
conduit 2 is ~2x move-negative vs what it could have done expanding.

## Orphaning tiles

A large friendly tile is **orphaned** when it has no ungathered
"efficient-enough" line back to an army sink (an attack route into enemy land,
the enemy general, or a contested city). Orphaned army can't be collected
without traversing sub-efficiency conduit tiles (1s and 2s) later - i.e. its
value is stranded.

Two ways we orphan a tile:

1. **Consuming its only route without spending the tile.** We gather every tile
   on the tile's only path back to the front (or expand those conduit tiles
   elsewhere) in the same round we leave the large tile ungathered. It now sits
   behind a trail of 1s - e.g. a 5 in a mountain dead-end whose only exit tile
   we emptied into the general this turn can't be re-collected until it grows
   big enough to justify walking the 1s, at a much worse rate than gathering it
   in the same batch. (Real example: `Human.exe-1v1-2026-11-18_10-05-42---8rl7QQlMn`
   turn 321 - the 5 on (14,3) dead-ends through (14,4), which got gathered into
   the general without taking the 5 first.)

2. **Designating a tile for expansion, then failing to expand it.** Leaving a
   larger tile on a neutral border "to expand later in the round", then letting
   something else happen so it stays put (e.g. back-border 2s/3s we meant to
   expand, that end the round unexpanded and ungathered, now sitting as bigger
   tiles separated from the general by trails of 1s/2s).

Tiles that border enemy tiles are exempt from this analysis - a line onto enemy
tiles is itself an attack line, which is a valid army sink.

**Opportunistic mid-gather expansion must be a leaf move:** expansion moves
played opportunistically while the cycle is in gather mode must capture a
frontier tile immediately. A friendly-to-friendly setup hop from a multi-turn
expansion plan is only legal when the bot has actually committed to executing
that plan. Otherwise the hop spends attack/gather fuel without producing econ,
and the gather phase will often pull the same stack backwards next turn -
exactly the orphaning/tempo-loss pattern from
`Human.exe-1v1-2026-12-21_15-56-49---Nlre3Gi9F` turns 66-68, where
`10,12->11,12` and `11,11->11,12` were expansion-plan setup hops and
`11,12->11,11` reversed the second one for the needToKill gather.

**Must-gather-together rule:** if tile T's *only* efficient route to an army
sink flows through tile X, then gathering X forces gathering T first - X's
minimum required gather set includes T's whole required subtree. Conversely, if
T has a second route that will still be efficient *next round* (its conduit will
be >= the efficiency cutoff after +1 growth), then T is *not* forced: it can be
safely gathered next round via that alternate route instead.

## Efficiency cutoff

"Efficient conduit" is defined relative to what we actually gathered last round:
the average size of tile we collected last round is the lower bound of
efficiency this round. It drifts upward through a game as the board fills in.
Persisted in txtmaps as `bot_flow_gather_efficiency_cutoff` so continuation
tests restore the same bar. Default floor is 3 when no history is available
(gathering through tiles that will be < 3 next round is treated as inefficient).

## Forward tiles are attack assets, not gather fuel

Tiles in front of our general should not be treated as ordinary neutral-city
gather fuel. Gathering them backwards spends tiles that should instead remain
available for expansion, contested-city pressure, or an attack line. That
positional loss is small near our general's enemy-distance contour and grows
steadily toward the enemy general. Neutral-city capture gathers must therefore
prefer backward and flank-safe tiles even when forward tiles offer slightly
more immediate army; forward tiles remain usable when economically necessary,
but only after paying their positional opportunity cost.

## Playing safely when winning

### Econ accounting: the contested-city swing

A city is worth ~25 econ to whoever holds it (its production across a round).
Because possession is zero-sum, a **contested city is a 50-econ swing**: if we
hold one of their cities, losing it costs us 25 econ of production *and* hands
them 25 econ at the same time. Consequences:

- Being "ahead by 2 cities" purely because we're sitting on one of *their*
  cities is a fragile lead - one recapture erases it entirely. Temporarily
  contested cities must not count toward the +25-economy all-in threshold
  below; only production we would keep if they retook everything contested
  counts as real lead.
- Conversely, holding their city long-term is the single most punishing
  economic position in the game: every production tick uncontested we gain
  army *and* they fail to gain the same amount (the double-dip that turned 20
  quiet turns - 10 production ticks - into a 20-army swing in the example
  below).

### The idle-large-army axiom

A large army that the opponent can see (or has recently seen) **must not sit
still**. "Large" here means: *the army you would need in order to defend
yourself if they attacked with everything they have.* Once an army that size is
visible, the opponent knows exactly what is not defending us, and every turn it
idles they gain information and options for free.

This collapses to a binary rule. A large visible army MUST be either:

1. **Serving as general defense** - and only at the basic minimum-safety level
   justified by incoming flank potential and the defensive tiles near the
   general. Defense *beyond* that minimum is not a valid use; excess army
   parked near the general is idle army.
2. **Actively rallying toward the enemy general** (directly or via a contested
   city near it).

There is no third state. Any large visible army doing neither is a leak.

### Dodging while capturing enemy land

A raiding stack does not need a kill threat to be worth keeping alive. If a
larger enemy stack catches it, the enemy stops our captures and can spend its
remaining army retaking the strip. Prefer captures that buy room from the
pursuer. If the only useful route leaves the pursuer one move behind, keep
moving only while the stack still has an affordable exit.

Use the same stack eligibility for offensive micro and probe hunting: include
already-large stacks and keep evaluating a stack we just moved in enemy land
while it can still capture. Nearby enemy blockers must be at least half its
size and larger than a plausible ungathered tile for that player. A depleted
probe does not get an extra move just because it has a committed waypoint; it
still needs enough army to reach useful fog.

Offensive micro is an enemy-side tool: a stack closer to our general than to
theirs does not get micro analysis unless every pathable neighbor is enemy
land (a fully engaged stack is a raid regardless of side). When our stack is
strictly larger than every non-kill blocker it is NOT excluded from
FlowExpansion - the micro options and flow options compete directly in the
knapsack. Only kill-threat screens and stacks facing an equal-or-larger
blocker stay reserved out of flow.

### Forward armies must attack - but only while winning

"Forward" means: not simultaneously covering **both** the riskiest flank-path
fog exit **and** the main enemy attack line. An army doing both defensive jobs
is positionally justified; an army doing neither (or only one) is forward, and
while we are winning it should be getting thrown at the enemy - contesting an
un-contested city near their general or attacking their general directly.

The "while winning" qualifier is critical. In even games, repeatedly diving
their general is very bad: dives burn army in inefficient far-away trades
while the opponent gets to answer with efficient trades right next to their
general and cities, and dive-gathers assembled inefficiently leave backwards
army ungathered (see orphaning above). Both effects let an even opponent catch
up. Winning is what makes the trade asymmetry acceptable - we can afford
inefficient trades because their production can't replace what they lose.

### Defense slack is real slack

If the current defense gather can be completed before the threat arrives, the
difference is real scheduling slack: defense must remain delayed so expansion,
attack routes, and city recapture can keep using those moves. In particular, a
large tile is not "required" for immediate defense merely because the most
efficient pruned gather happens to use it. Before forcing that tile to move
now, the defense evaluation must be able to show that the remaining gather
tiles cannot meet the threat inside the deadline without it. Reversing a
forward/attacking army for a defense that a nearer adequate gather can still
complete with slack is the same move-loss as any other inefficient retreat.

An economy-defense gather targets the connected defensive structure around
our general and the cities it protects. Keep the general in that structure
when limiting its city targets so its garrison is not treated as a source.

### The +25 real-economy threshold

When ahead by at least 25 **real** economy (per the swing accounting above -
contested-city production does not count), the default correct play is to
throw everything at their general as fast as possible, from as many different
angles as possible:

- Prefer attack angles that grant vision on dangerous incoming flank paths -
  the attack doubles as flank scouting. But never at the cost of wasteful
  movement: re-traversing 1s and 2s when 3s and 4s exist on other attack lines
  is the same move-loss as any other inefficient traversal.
- In practice this is repeatedly using the WinConditionAnalyzer's best attack
  line toward their general.
- Attacks should be **short** and consume **backwards army** as much as
  possible: the correct pattern is e.g. spending ~8 turns gathering backwards
  army toward a side flank route through one of our cities, then rallying that
  consolidated army at their general through whatever fog land is in the way -
  not drip-feeding forward tiles into long shallow pushes.

This mandate **ceases the moment they have any large army visible**. A visible
large enemy army means the all-in is mutual or answered - switch back to normal
expansion / city contest / dive-only-when-vulnerable judgment.

### Enemy city captures can open a guaranteed-kill window

When the enemy spends their main/general army taking a neutral city, the
correct default is immediate punishment, not waiting for normal launch timing.
The scoreboard army drop and city gain are visible even when the city itself is
hidden. If their general-position candidates are narrow and our maximum
reachable army can win the race before general/city production and defensive
gathering rebuild the position, the attack must start immediately. Staging
nearby army onto the attack corridor before the general arrives is part of the
launch, not a separate economy decision.

This is not a blanket rule to dive every enemy city capture. The trigger is the
combination of:

1. a large enemy standing-army drop consistent with paying a neutral-city cost;
2. few remaining enemy defensive masses;
3. a narrow enemy-general candidate set; and
4. a concrete maximum-army route that arrives before the defense rebuilds.

Normal `launchTiming` governs economic launches. It must not delay a validated
guaranteed-kill window, because every delayed turn is direct general/city
production for the defender.

### All-in discipline while winning

The +25 mandate is easy to execute badly. The failure modes are all variations
of spending the wrong army or stripping the wrong defense:

- **Invisibility is not an excuse to idle.** The idle-army axiom is stated in
  terms of visibility because visibility is what makes idling *dangerous*
  (flank liability). But once we are committed to an all-in, idling is
  *wasteful* regardless of visibility: a large army the enemy can't see, sitting
  out of position, is army the all-in isn't using. An out-of-position large
  stack must be rallied straight through enemy land - ideally onto whatever
  chunk of the WRP route it can hit - because the march doubles as scouting:
  it gains vision, corrects wrong general-position guesses, and either finds
  the kill or forces the enemy to answer it. (kJ8A40DYd t350: the invisible 96
  at (11,19) sat while the bot attacked a wrong corner guess that scouting
  would have corrected.)
- **A tile lead must be spent as tiles.** Being ahead on tiles rather than
  cities means our production is diffuse - the all-in only works if the
  backwards 4s/5s/6s are continuously collected into it. Leaving backwards
  tiles sitting for long periods while attacking is the same leak as idling a
  large army, just distributed: the all-in stalls for fuel while the enemy
  catches up on production. Backwards chunks should either be pulled toward
  the general to thicken defense (freeing a small exploring split) or rallied
  onto an attack/exploration line directly - never parked.
- **Never strip the general-defense floor.** The all-in may not repeatedly
  gather from the general's neighborhood instead of backwards land. The floor
  is the army needed vs the visible/worst-case inbound threat for the rest of
  the round; it may be assembled by gathering IN (or by splits off the
  attacking mass), but once it exists, attack-gathering through it is
  defense-by-retreat in slow motion. An attack path whose source is the
  general tile itself is almost always a bug in disguise.
- **Aim the all-in at their cities, not just the general guess.** When the
  general position is uncertain, cities are the targets that exist for sure:
  each capture is the 50-econ swing, shortens their production, and scouts.
  Attacking a guessed corner of fog while bypassing known enemy cities is
  spending the all-in on information we could have gotten for free en route.

### The probing-army rule (all all-ins, not just winning ones)

When the enemy general's location is unknown and we are committed to an
all-in, the correct sequencing is **probe first, gather second**:

- Any large army sitting in or near enemy land is a probe that must be used.
  The trigger is not a fixed fraction of the all-in total - it scales with
  size: **the larger the army, the further from enemy territory it may sit
  and still be obliged to pull in and probe.** The WinConditionAnalyzer's
  potential-attack-plan approximation is the reference for what the all-in
  gather would use; a sitting army comparable to a significant chunk of that
  is a red flag if unused. Excluded: armies genuinely holding a contested
  city where even a half-split would leave the hold too weak.
- **Once a sitting army is picked to attack with, it must be fully utilized
  exploring enemy fog - hunting the general along the WRP route - before any
  further all-in gathering/resupply across the map continues.** One tile
  moves per turn: while the probe can still reach enemy fog, the probe IS
  the move. The rest of the army (including the general neighborhood) does
  nothing but hold position against counterattack. Re-evaluate only when no
  army that can reach enemy fog remains in play.
- Repeatedly recalculating the all-in gather and consolidating ever-larger
  armies instead of attacking with what is already near the opponent is the
  core failure this rule exists to prevent: it hands the enemy time to plan
  a flank all-in, and the over-consolidated stack is positionally exploitable
  - many small attacks keep them on the back foot; one giant blob does not.
- A probe hunts the general. It never captures cities, including on the way
  through. In a winning all-in, an executable city-contestation plan takes
  priority only while WinConditionAnalyzer lists ContestEnemyCity; otherwise
  the probe keeps hunting. Losing all-ins do not reopen city planning.
- Probe direction stability: attack toward and along the cached WRP path.
  The attack does NOT flip-flop as the predicted general position shifts -
  only the elimination of general-position candidates (dead ends of their
  land, neutrals cutting off previously possible positions) justifies
  turning around.
- **Must-kill all-ins (is_all_in_losing): the probe never holds cities and
  never captures neutral obstacles** (`tile.isObstacle` - costly neutrals,
  i.e. real cities with meaningful defense). Neutral non-obstacle tiles are
  fine, obviously - they are how the probe paths through fog. When we are
  all-in and MUST kill, cracking neutral defenses is worthless at any price
  (the 641 in ix2m9mPc9 t490 bled 41 onto neutral city (24,8) en route to an
  enemy city while already losing the army count) - route around them.

### Recognition keys: the contested-city all-in read

Worked example: we're ahead by 2 cities because we're holding one of their
cities about 2/3 of the way to their general (twice as far from us as from
them); land is even. Per the swing math we are winning *only* because of that
hold. Now suppose 100 army has sat on that city for 20 turns (10 production
ticks) and they haven't recontested: we're ~20 army ahead (the double-dip
swing: +10 produced for us, -10 never produced for them) - a commanding lead.
And precisely because of that, the position is dangerous. The keys the bot
must recognize:

1. **The hold has outlasted the recapture window.** They've had 20 turns to
   retake a city 1/3 of the map from their general and didn't. Combined with
   our lead, their only remaining winning option is to all-in us. Fog risk in
   this position is large (~100) - the missing army exists somewhere.
2. **They have a threat flank toward our general** - and even if they didn't,
   pulling the 100 back to defend is itself a loss of everything the position
   was worth, so defense-by-retreat is not the plan.
3. **The race math decides whether we're in danger.** Compare the worst-case
   turns to *find* their general from the 100's tile (the WRP worst-case route
   - `Algorithms/WatchmanRouteUtils.py` - which should already be pre-cached
   from that tile) against the turns it takes them to reach our general after
   emerging from our worst-case flank fog exit. If their route is shorter, we
   are in danger and must act. If ours is shorter, the flank threat is hollow -
   any all-in they launch loses the race to our counter-dive, so we can ignore
   it.
4. **We don't need the full 100 to keep holding** even if they do attack the
   city - so splitting some of it off to hunt costs nothing defensively.
5. **The unsplit alternative is the perpendicular threat posture**: keep the
   full army on the city but move perpendicular toward their general, so any
   army they divert to recapture exposes the dive. (NOT yet implemented - this
   is the horizon of the threat-generation work in
   `Behavior/OffenseAnalyzer.py`, see below.)
6. **Sitting fully still is strictly dominated.** They're either all-inning
   (the 100 is out of position), or about to recapture at a huge deficit (the
   100 didn't need to be that big), or about to recapture with >100 (the 100
   dies regardless). No world where sitting is right.
7. **Split once, not repeatedly.** The correct execution here is roughly: send
   ~50 hunting for the general, keep ~50 on the city - while respecting a
   minimum garrison (~25 in this position) below which we do NOT re-split
   again. Repeatedly halving the garrison to feed an ever-larger hunt silently
   converts a held city into a lost one.

### Off-city large armies: trade threats or flank liabilities

Everything above applies even harder when the large visible army is *not*
sitting on a city. A city at least pays production while it idles; open ground
pays nothing.

- The threat-generation work in `Behavior/OffenseAnalyzer.py`
  (`OffensiveThreatOptionInfo` - in progress) exists exactly for this: planning
  movement that captures while running away from their army, maintaining a real
  threat on their probable general position while avoiding interception. When
  complete it is the correct engine for "what should the visible 100 be doing".
- **The flank-liability equation:** if a visible 100 sits in their land while
  their shortest flank path to our general is shorter than our worst-case WRP
  route to their general from the 100, they can and will flank us and kill us -
  because we showed them our army is out of position. A visible stationary
  large army in enemy land is an engraved invitation.
- Therefore **whittling their general position down with hunting** is
  strategically essential even when no individual hunt kills: every reduction
  of the possible-general area shortens future WRP routes, converting future
  visible large armies from flank liabilities into real trade threats. Only
  once a flank attempt is a guaranteed lost race for them is it acceptable to
  leave a visible large army sitting in their land.
- The same liability math applies to large armies sitting **in our own land**
  when visible to the enemy - or even when merely out of position relative to
  the flank threat. Visibility plus positional irrelevance is the liability,
  not the territory.
- **One tracked stack cannot race and defend at the same time.** When pricing
  a quick-kill race, subtract recently tracked fog stacks from the unlocated
  home-defense budget and test their concrete interception reach separately.
  Moving out of sight does not create an extra army guarding the general.

## Flow analysis model (FlowAnalyzer)

`Behavior/FlowAnalyzer.py` builds a crawlable flow graph each turn:

- **Sinks:** BFS roots. Target player's land when not all-in; target player's
  general when all-in; target general + cities when winning on economy and
  contesting enemy cities. Enemy land tiles are terminal `flow_to`s.
- **`FlowAnalysisTileData`** per tile: `depth_reached`, `flow_from` (deeper
  entries feeding this tile), `flow_to` (where this tile may flow next),
  `min/max_extra_gather_moves_needed`, `min/max_extra_gather_army`,
  `min/max_extra_capture_points` (2 for target-team captures, 1 for
  neutral/non-target captures).
- **Border pass:** our 2s and 3s bordering neutrals get expansion `flow_to`s
  (a 3 may chain a second neutral if the first neutral leads to one); any of
  our tiles bordering a *non-contiguous* target-enemy island gets it as a
  capture `flow_to` (+2 points), skipped when the source's forced gather would
  overkill the island's contiguous army beyond a leeway threshold.
- **Backpropagation (deepest first):** each entry's min = own contribution +
  all `flow_from`s for which this entry is the *only valid efficient flow
  target next round* (the forced set); max = own contribution + every
  `flow_from`'s max. The result is the per-tile answer to "what MUST come with
  this tile if I gather it" vs "what COULD come through it".
