# New video — script

Narration is plain text. A line starting with a shot id in brackets is that
shot's visual cue; the narration underneath is what you read for it. Sections
start with '## '. The studio reads this file for its teleprompter, and
`src/scenes.py` uses it to estimate shot lengths before anything is recorded.

---

## 1 · Opening

[S1a — A title fades in.]

This is the first thing you say. Replace it with your own script.

[S1b — A dot travels across the screen, ticking as it goes.]

Each shot can emit sound events, like clicks, at exact moments. They are mixed
into their own track, separate from your narration.
