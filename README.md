# Video essays

Code-drawn video essays, and **vidkit**, the toolkit that makes them. Each video is a
project folder: Python that draws its shots with Cairo, a script of the narration, and
the media it uses. One browser app covers the whole workflow after the code:
narration, score recording, score cleanup, and the final edit.

```
~/essays/
├── vidkit/              the engine and the app (nothing video-specific)
│   ├── core.py          Shot base class, easing, text and frame helpers
│   ├── render.py        shots → video, click track, clip-audio stems, narration mix
│   ├── audio.py         narration mastering (noise removal, tone, loudness)
│   ├── app/             the app: one server, a project picker and four tabs
│   ├── studio/          tab 1, Voice
│   ├── midirec/         tab 2, Record MIDI
│   ├── midiclean/       tab 3, Clean MIDI (pipeline + piano-roll editor, from midi-cleaner)
│   ├── edit/            tab 4, Edit & Mix
│   └── projects.py, httpbase.py, voicestate.py, clicks.py, smf.py
├── projects/
│   ├── hex/             Hex: The Perfect Game
│   ├── rosen/           Eric Rosen is the Ideal Man
│   └── es6_rxn/         Gimme Back My Youth (the Sentinel reveal)
├── _template/           a minimal two-shot project to copy
├── .claude/skills/clean-midi/   the AI review that Clean MIDI runs
└── ideas.md
```

## Requirements

- Python 3.10+ with `pycairo`, `numpy`, `scipy` (`pip install -r requirements.txt`)
- `ffmpeg` and `ffprobe`; `aseqdump` (alsa-utils) for recording MIDI
- Optional: the `claude` CLI, for Clean MIDI's *Clean with Claude* and *Ask Claude* buttons
- Optional, for the best narration noise removal: **DeepFilterNet** in `.venv-deepfilter/`
  (found automatically; otherwise mastering uses RNNoise):
  ```sh
  uv venv -p 3.11 .venv-deepfilter
  VIRTUAL_ENV=.venv-deepfilter uv pip install "torch==2.0.1" "torchaudio==2.0.2" --index-url https://download.pytorch.org/whl/cpu
  VIRTUAL_ENV=.venv-deepfilter uv pip install deepfilternet "numpy<2"
  ```

Run everything from `~/essays`.

## The workflow

```sh
python3 -m vidkit.render projects/<name>          # 0. render the video from its code
python3 -m vidkit                                 # 1–4. the app: http://localhost:8765
```

Pick the project at the top of the app, then work left to right through the tabs. Each tab
opens fresh with the chosen project; the address (`#project/tab`) says what's open.

1. **Voice:** record narration shot by shot against the teleprompter (`SCRIPT.md`, editable in
   place). Each shot has a **level** for its narration and, if the shot plays the sound of its
   own footage (a trailer, game audio), a **clip** level with mute. *Remix audio* rebuilds the
   sound in seconds after level changes. *Re-render to fit takes* re-times the shots to your
   takes, re-renders only what changed, and mixes `build/final_mix.mp4`. The project's
   *Mastering…* settings clean and level every take; *Tune to my voice* learns a rumble filter
   and EQ from your takes (re-learn after changing mic, placement or room). Takes are recorded
   losslessly (raw 48 kHz samples, no codec).
2. **Record MIDI:** play the render and record your keyboard to it. Takes are saved to
   `midi/raw/<project>_<date-time>.mid`, with MIDI 0:00 exactly at video 0:00.
3. **Clean MIDI:** for each take, *Analyze* (automatic) or *Clean with Claude* (Claude Code runs
   the clean-midi skill: it decides sections and edits and doubts its own output). Then
   *Open editor* to review every edit in the piano roll, leave notes for Claude, and export.
   *Export MIDI* writes `<take>.clean.mid`, and *Export WAV* renders the take with the chosen
   instrument into the take's folder, where Edit & Mix finds it.
4. **Edit & Mix:** the final cut. The picture track starts as the latest render: split it at
   the playhead (**S**), trim segment edges, drag segments to reorder, delete them, or insert
   other videos from the project. Each segment's own sound comes with it at its own level.
   Audio lanes take the score WAV, narration stems, or anything you upload, each with level,
   fades and trims. *Export* writes `build/export/<name>_<date-time>.mp4`. An untouched render
   is copied bit for bit, while a cut is re-encoded (x264, CRF 16). Audio is AAC 384 kbps,
   optionally loudness-normalised (two-pass, −14 LUFS by default). Undo and redo work
   throughout, and the timeline saves itself to `edit.json`.

## A project

```
projects/<name>/
├── SCRIPT.md            sections (## …), then per shot a cue line [S1a — …] and its narration
├── src/scenes.py        build() returns the shots in order
├── sources/video/       footage the shots use     sources/images/  stills, screenshots
├── voice/               takes, mastered copies, state.json (levels, trims, gaps)
├── midi/raw/            recorder takes (.mid + .json)
├── midi/clean/<take>/   cleaner work for a take, plus its .clean.mid and WAV exports
├── audio/               other sounds for the edit (uploads land here)
├── edit.json            the Edit & Mix timeline
├── timings.json         shot lengths from recorded takes (written by the Voice tab)
└── build/               renders: shots/, video_silent.mp4, with_clicks.mp4, clip/,
                         narration.wav, clip_audio.wav, final_mix.mp4, export/
```

Start a new one by copying `_template/` to `projects/<name>/`. A shot is a `vidkit.core.Shot`
(or an `FnShot` wrapping a draw function) with an id, a length and `draw(ctx, t)`. Optional:

| In a shot | Purpose |
|---|---|
| `self.click(t, gain, pitch)` | a sound event on the click track |
| `clip_audio = [(t, clip, clip_t, clip_secs[, gain_db[, speed]])]` | play the sound of source footage under the shot (clip path relative to the project); Voice sets its level per shot |
| `sig` | anything JSON-serialisable; `--changed` re-renders the shot when it changes |

| In `scenes.py` | Purpose |
|---|---|
| `VOICE_GAP`, `VOICE_GAP_DEFAULTS` | default pause after a take, overall and per shot |
| `voice_timing_extras(sid, take, gap)` | extra `timings.json` keys derived from a take |
| `CLICK_STYLE` | which sound from `vidkit/clicks.py` to use |

Read `timings.json` in your `durations()` as the template does, and skip it while
`VIDKIT_SCRIPT_ONLY` is set.

## Rendering

```sh
python3 -m vidkit.render projects/<name>             # every shot, then assemble and mix
python3 -m vidkit.render projects/<name> S5c S6d     # just these shots
python3 -m vidkit.render projects/<name> --changed   # shots whose timing or sig changed
python3 -m vidkit.render projects/<name> --stills    # two stills per shot (fast layout check)
python3 -m vidkit.render projects/<name> --mix       # audio only: clip stems, narration, final mix
python3 -m vidkit.audio projects/<name> [--all]      # master narration takes from the command line
```

Rendering runs one process per CPU core, and `--changed` only redoes what moved.

## Projects

- **[hex](projects/hex/README.md):** *Hex: The Perfect Game*. Script, sources and
  attributions live in its folder; its old repo README is in `notes/old_repo_README.md`.
- **[rosen](projects/rosen/README.md):** *Eric Rosen is the Ideal Man* (in progress).
- **[es6_rxn](projects/es6_rxn/README.md):** *Gimme Back My Youth*, on the reactions to
  the Elder Scrolls VI: *Sentinel* name reveal (draft).
