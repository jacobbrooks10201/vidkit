# Video essays: notes for Claude

- Layout and workflow: see README.md. Run commands from `~/essays`. Projects live in
  `projects/<name>/` and are self-contained (sources, voice, midi, audio, build inside them).
- The visual language of these videos (Ghost City style): a black field, one thin-framed
  panel at center, footage and screenshots always inside that frame (never full-bleed), small
  grey captions under it, italic serif for quotations, and one muted accent per section. Reuse
  the conventions in `projects/es6_rxn/src/{style,footage,cards}.py` and
  `projects/rosen/src/footage.py` before inventing layouts.
- The app is `python3 -m vidkit` (port 8765). Each tool's server module exposes a `Handler`
  that `vidkit/app/server.py` mounts under a prefix. Pages must use relative URLs and take the
  project from `?dir=`.
- Full renders are slow (about 25 minutes for 8 minutes of footage-heavy video). Check layouts
  with `--stills` or a few explicit shot ids first.
- MIDI cleaning: follow `.claude/skills/clean-midi/SKILL.md` (`/clean-midi`). Its golden rule
  (total and per-section lengths fixed, never add notes) overrides everything else.
  - Pipeline time = file time minus `trim` (0 for video-aligned takes with a sidecar .json).
    Don't subtract it again.
  - `<work>/plan.json` is where the musical decisions live. Always include a `why`.
  - After changing pipeline code: re-run
    `python3 vidkit/midiclean/pipeline/propose.py vidkit/midiclean/fixtures/clean/improv_2026-10-02_ai_test`,
    check that review.md shows 0 merges and 0 swaps, and that `render.py --defaults` prints
    the expected length (262.595 s) and boundaries.
