---
name: clean-midi
description: Clean a recorded piano-improvisation MIDI for a soundtrack, keeping it locked to the video. Keeps or trims the lead-in (video-aligned takes keep it), splits the take into tempo/meter sections, regularizes tempo by beat-warping (never naive quantization), removes stutters, evens rolled chords, protects trills, and proposes fat-finger removals. Everything ends up as reviewable proposals in the browser editor. Use when the user gives a .mid take to clean, asks to re-review one, or says "reassess" (handle the notes they left in the editor).
---

# Clean a performance MIDI (AI-reviewed pipeline)

**Where things are (the ~/essays layout).** Run every command from `~/essays`. Takes come from the
vidkit app's recorder in `projects/<project>/midi/raw/<take>.mid` (+ `<take>.json` sidecar). A take's
workspace, written `<work>` below, is `projects/<project>/midi/clean/<take>/`. The pipeline scripts
are in `vidkit/midiclean/pipeline/`. The review editor is the app's **Clean MIDI** tab
(`python3 -m vidkit`, http://localhost:8765, then project → Clean MIDI → Open editor); there is no
separate server to start.

You are the reviewer in this pipeline. The scripts produce *evidence and candidates*; you
make the musical judgments, write them into `plan.json`, and **doubt your own output** before
handing it to the user, who validates everything in the editor.

## The golden rule (never violate)

The take was played to picture. **Total length and every section's length are fixed.**
- Section boundaries are pinned in time. Timing edits happen *inside* sections only.
- Lead-in silence: if the take is already aligned to the video (the recorder writes a sidecar
  `<take>.json` with `"time_zero": "MIDI 0:00 is video 0:00"`), **keep it**. Nothing moves and pipeline
  time equals video time. `analyze.py --trim auto` (the default) detects this. Takes without a sidecar
  are trimmed so the first note lands at 0:00, and the user aligns the video to it. If the user says how
  they want it, use `--trim yes|no`. With a kept lead-in, section 0 must start at 0.000, so make
  0 → first downbeat its own rubato section.
- Never add notes. You may only propose removals, timing moves, and nothing else.
- `render.py` and the editor both check this (length unchanged, boundaries pinned, nothing crossing
  a boundary). If anything you do breaks it, it's a bug: stop and fix it.

## Steps

```bash
python3 vidkit/midiclean/pipeline/analyze.py projects/<p>/midi/raw/<take>.mid --work projects/<p>/midi/clean
                                                  # -> <work>/analysis.json, report.md, plan.json (auto)
# read report.md, inspect the music, write <work>/plan.json
python3 vidkit/midiclean/pipeline/propose.py <work>   # -> proposals.json + review.md (diagnostics)
# read review.md critically; fix plan.json; re-run propose until it survives your doubt
python3 vidkit/midiclean/pipeline/render.py <work> --defaults   # sanity: length + boundaries print
# the user reviews in the app: python3 -m vidkit -> project -> Clean MIDI -> Open editor
```

Your eyes on the music: `python3 vidkit/midiclean/pipeline/look.py <work> notes|beats|slips|rolls ...`.
**Look at notes before deciding anything.** Every number in the report is a hint, not a verdict.
All times are on the pipeline timeline (file time minus `trim`, which is 0 for kept lead-ins).
Report and look output are already on it, so don't subtract the trim again.

## 1. Sections (tempo / meter / mode)

Start from `report.md`'s local-tempo table. Peaks related by 2x or 3x show the metric
hierarchy: 177 and 59 means three beats per bar, so 3/4. Then confirm with `look notes`: a
bass note on the downbeat, accompaniment pattern, where phrases breathe.

Each section in `plan.json`:

```json
{"start": 50.818, "bpm_hint": 172, "num": 3, "den": 4, "mode": "steady",
 "label": "Waltz A'", "note": "why you chose this",
 "anchor_every_bars": "auto", "max_shift_beats": 0.5, "keep_feel": "auto",
 "remove_beats": [], "add_beats": [], "beats": null}
```
- `start` must be a **downbeat as played** (an onset time from `look notes`). The last section
  may take `end` (defaults to the last onset; the tail after it is left untouched).
- `bpm_hint` is the beat tempo (beat = 1/den note). Make it accurate to ±10%: the tracker
  only searches ±15% around it.
- **mode** (choose deliberately):
  - `steady`: one tempo, re-pinned to the played timeline every N bars (phrases) so it can't
    drift away from the picture. `"auto"` picks the longest phrase length (whole section, then
    16/8/4/2/1 bars) whose largest beat shift stays ≤ `max_shift_beats`.
  - `ramp`: a deliberate accelerando or ritardando across the section (a linear tempo change is fitted).
  - `rubato`: **not changed at all.** The tempo map follows the playing so DAW bar lines
    still make sense. Use it for expressive passages.
- Make rubato phrases their own sections (broadening into a cadence, the bar before and through
  a big trill, free intros/outros, recitative-like melody). The rest of the section can then be steady.

### Rubato vs stutter vs feel vs drift: decide which you're looking at
| What the beat intervals show | It is | Do |
|---|---|---|
| One beat (maybe two) much longer or shorter, steady on both sides | **stutter** (hesitation, small gap error) | steady mode absorbs it across the section |
| Several consecutive beats swell/shrink smoothly, often at phrase ends or harmonic events | **rubato** | separate `rubato` section |
| The *same* beat position long/short in nearly every bar (e.g. beat 4 always +25%) | **feel / lilt** | keep it (`keep_feel` auto does this); never call it a stutter |
| Slow tempo change over many bars (177 → 160 over 40 bars) | **drift** | steady with phrase anchors, or split |
| A deliberate, steady push or pull over a few bars | **accel/rit** | `ramp` |

`review.md` gives you per-bar tempo, the feel template, a rubato score (> 1.5 suggests rubato),
stutters, and downbeat evidence. Use `look beats` to see what actually lands on each beat.

### Beat tracking mistakes are common: catch them
- A bar of tempo wildly off its neighbours (e.g. 201 among 155s) usually means a phantom or
  missing beat, not a performance event. Look at it, then use `remove_beats` / `add_beats`
  (times within 40 ms of the tracked beat) or give the section an explicit `beats` list.
- If `bars` isn't an integer in a steady section, the start isn't on a downbeat, the meter is
  wrong, or a beat was inserted or dropped. Check downbeat evidence (position 0 should be strongest).

### Long takes and picture (lessons from a 20-minute score)
- **Don't assume the music follows the video's cuts.** Segment from the music itself. A shot list is
  at most weak, secondary evidence. On the perfect-game take, onsets near cuts were exactly at chance
  (12/43 within 50 ms vs 10 ± 3 for random times), and only 3 of 22 long silences sat near a cut.
- **Before calling anything a "sync hit", test it against chance:** with ~2.5 onsets/s, a random moment
  has a ~20% chance of an onset within ±50 ms. Only pin cut-aligned notes (as `anchors`) if hits clearly
  beat randomly shifted cut times, or if the user says they played to the cuts.
- **More, smaller sections beat long ones:** split steady cues where the tempo truly changes (an
  optimal-segmentation pass over per-bar tempos, min ~3 bars, ≥ ~4% change), and promote steady
  runs of ≥ 3 bars inside rubato passages to their own steady sections.
- **When supplying explicit `beats`, never round section starts** past the beat they sit on. (propose.py
  now ignores supplied beats within 50 ms of a section edge, but keep the starts exact anyway.)
- **Cap the drift in milliseconds:** set plan-level `"max_shift_ms": 180` (or per section). At slow
  tempos half a beat is 400 ms, which is visibly off picture. Phrase anchors are adaptive: long phrases
  where the playing is steady, short ones only around problem spots.
- **Steady body + rubato tails:** cues usually settle in for a bar, run steady, then broaden into a
  pause. Regularize only the body (start and end on downbeats). The slow-in, rit tail and silence
  belong to the neighbouring rubato section.
- **Track at the felt beat** (usually the quarter), not the fastest notes. Warping at the eighth or
  sixteenth level drifts toward quantization.
- **Uniform ostinatos are a trap:** with an onset on every sixteenth, the tracker can't tell where the
  beat is and snaps to syncopated bass anticipations (pairs of short/long beats like 558/1040 ms). If a
  direct fit doesn't give a stable beat, leave it rubato and say so.
- **Repeated-note figures fool the slip detector** (fast re-strikes look like pre-strikes). If the same
  figure recurs, it's intentional.
- **`python3 vidkit/midiclean/pipeline/segment.py <work> A B BPM [--sub 2] [--phase K] [--json]`** tracks a span, picks
  the downbeat phase by bass weight, and splits it into tempo-homogeneous phrases (`--json` prints them
  as plan sections with explicit beats). Run it with `--sub 1` and `--sub 2` and compare. When the two
  disagree on the downbeat phase, look at the notes: a big chord or a new bass note marks the bar.
  Its "rubato?" verdict is only a hint. Sparse support often just means long melody notes over a clear bar.
- **Syncopated grooves:** track at the eighth (`--sub 2`) and keep every other beat. A quarter-level tracker
  lands on off-beat accents (it shows as alternating ~0.8x/1.2x "stutters").
- **Check every steady section ends on a played downbeat.** A phantom beat (a held eighth before a
  late downbeat, e.g. 395/514 ms among 670s) shifts every later bar line by a beat.

## 2. Doubt the regularization (most important)

This is why a human-like reviewer exists. **If timing changes make notes shift or bunch up a lot,
assume you're wrong.** The warp never quantizes: each tracked beat moves to its ideal grid
position and everything between two beats stretches proportionally, so ornaments, grace notes,
and swing survive. It can still be wrong if the beats are wrong. In `review.md`:
- **guard merges / swaps must be 0.** A merge (two distinct onsets collapsing together) or a
  swap (notes changing order) means a bad beat or a bad boundary. Fix the plan; don't ship it.
- **max shift** over about 0.35 beat after anchoring: is it a real stutter fix (fine) or drift or
  a tracking error (split, ramp, or rubato)?
- Many stutters in one section usually mean wrong tempo, wrong meter, a feel the template missed,
  or rubato. Real stutters are rare and isolated.
- A section where nearly every beat moves 50–150 ms isn't being "cleaned", it's being rewritten. Reconsider.

## 3. Ornaments: trills and tremolos are never edited
Detected automatically (fast two-note alternation). Every note starting inside an ornament's
span moves **rigidly** with the warp (internal timing untouched) and can't be deleted. If you
spot one the detector missed (a mordent, a turn, a measured tremolo), add it:
`"extra_protect": [{"ids": [..], "why": "..."}]`.

## 4. Rolled chords
A candidate is ≥3 strikes in one direction with chordal leaps and keys held. Strikes < 20 ms
apart count as one strike (that's ordinary chord spread, not a roll). The fix keeps the roll's
total span exactly and evens the gaps between strikes. Defaults: on when unevenness ≥ 0.2,
**off inside rubato sections** and for slow flourishes > 300 ms (those are melodic gestures).
Override with `"roll_decisions": {"<first note id>": {"action": "even"|"keep", "why": "..."}}`.

## 5. Note removals (fat-fingers, missed notes)
Candidates: **graze** (adjacent key hit with a stronger note), **prestrike** (a fumbled early hit
re-struck soon after), **wrong-note** (out of key, short, corrected by a neighbour),
**ghost** (barely touched). Look at each with `look slips`, then decide:
- Delete when it's clearly unintended: soft and short next to a strong intended note,
  out of the local key, anticipating the next chord, a lingering finger from the last chord.
- **Keep** ornaments (turns, mordents, graces that make melodic sense), soft chord tones,
  arpeggio and tremolo texture notes. When it might be intentional, keep it as a proposal
  that is *off by default* and say why.
- Look for slips the detector missed (the partner note of a fumbled pair, for example) and
  add them via `delete_extra: [{"id": N, "why": "..."}]`.
- Record every decision with a one-line *why* in `slip_decisions` (the user reads these).

## 6. Hand-off
When review.md is clean (0 merges, 0 swaps, integer bars in steady sections, each stutter and
max shift explained):
1. Tell the user it's ready in the app's Clean MIDI tab (`python3 -m vidkit`, http://localhost:8765). Don't start another server.
2. Summarize in a few lines: sections (mode/tempo/why), what was removed and kept and why, anything
   you're unsure of and want their ears on (point to edit ids/times).
3. The editor's ▶ / A buttons audition each edit cleaned vs original, and B toggles A/B globally.

## 7. After the user reviews
`<work>/review.json` holds their overrides (`accepted`: edit id → bool, `manual`: per-note
tweaks). Read it and note where they disagreed with your defaults (e.g. "keeps soft graces",
"prefers rubato on cadences"). Use that on the next take. Save durable preferences to memory.
Final MIDI: the editor's **Export MIDI** (or `python3 vidkit/midiclean/pipeline/render.py <work>`) writes
`<work>/<name>.clean.mid` with a tempo map whose bar lines follow the cleaned beats.

## 8. Reassess requests from the editor

The user can box-select a region or notes in the editor and leave a note ("this is a grace note,
keep it", "tempo drags here", "this should be rubato"). Notes are stored in
`<work>/review.json` under `requests` (`id, t0, t1, lo, hi, note_ids, text`). A request is
**open** until `<work>/ai_replies.json` has an entry for its id. They reach you from the
editor's **Ask Claude** button (headless run) or from `/clean-midi reassess [name]` in a session.

For each open request:
1. Read the note and look at the region yourself: `look.py notes t0 t1`, `look.py beats t0 t1`, the
   proposal edits touching those notes, and the section's diagnostics. The user's ears outrank the
   heuristics, so treat the note as strong evidence. Don't treat it as license to break the golden rule:
   if it asks for something impossible (adding notes, changing a section's length), say so and
   offer the nearest allowed fix.
2. Change only what the note concerns, in `plan.json`: slip/roll decisions, `delete_extra`,
   `extra_protect`, section mode/boundaries/beat fixes/anchors (a boundary may move only to another
   played downbeat, and both sides' lengths change together only if the user asked for a
   re-sectioning). Write the `why` as "per user note qXXX: ...".
   - "sounds uneven" in a **simple, steady accompaniment** (eighth arpeggio, repeated chords) usually means
     the beat warp left the notes *inside* each beat uneven. Set `"subdivide": 2` on that section to warp at
     the eighth. If the melody lags the bass, also set `"grid_below": 55` so the grid is timed from the
     low voice. Only do this where the user asks for strict timing: it's closer to quantizing.
   - **Per-note requests** ("lengthen into the next note", "align exactly", "right on the downbeat",
     "even note lengths") go in `note_fixes`. Each one becomes a reviewable "fix" edit, and its targets
     are final times resolved on top of the default edits *and the user's manual tweaks*:
     ```json
     "note_fixes": [{"id": "<request id>", "label": "short label", "why": "per user note ...",
                     "set": {"1570": {"off": {"on_of": 1571}},       // end where 1571 starts
                             "2200": {"on": {"grid": 1}},             // nearest beat (2 = eighth, 4 = 16th)
                             "4322": {"on": {"on_of": 4320}}}}]       // start with 4320; off kept relative
     ```
     Snap at a fine enough grid that pickups/anticipations don't collapse into the next chord, and
     check the final times. The guard lists pairs aligned by fixes separately, not as merges.
3. Re-run `python3 vidkit/midiclean/pipeline/propose.py <work>` and re-check review.md (0 merges, 0 swaps).
4. Write the reply into `<work>/ai_replies.json` (merge with what's there, never drop entries):
   ```json
   {"<request id>": {"reply": "one or two sentences: what you concluded and did",
                     "changes": ["del-1349 now ON: ...", "section 'Chorale' split at 170.35"],
                     "reset_overrides": ["del-1349"], "at": "<ISO time>"}}
   ```
   `reset_overrides` lists edit ids whose *old* manual toggle by the user should be cleared so
   your new default shows. Only include ids the note was about.
5. Don't edit `review.json`. It's the user's (the editor may be saving it). The editor sees the
   new proposals.json and offers a Reload that keeps the user's decisions.

When finished, report briefly. In a headless run that report goes to `<work>/job.log`.

## Starting a new take

`/clean-midi <path/to/take.mid>`: normally `projects/<p>/midi/raw/<take>.mid`. The take's name is the
file name (without .mid) and its workspace is `projects/<p>/midi/clean/<take>/` (pass that folder's
parent as `--work`). A take from elsewhere: copy it (and its .json sidecar) into a project's
`midi/raw/` first. Re-running analyze on the same name keeps an
existing `plan.json`. Delete it (or the folder) for a fully fresh start. When the review is done,
tell the user it's in the app's Clean MIDI tab (project → take → Open editor).
