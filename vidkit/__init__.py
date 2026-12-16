"""vidkit: a small Cairo + ffmpeg toolkit for timed, scripted explainer videos.

A video is a list of shots; each shot draws itself at time t and can emit
sound events (clicks). The renderer turns shots into a video, a click track and
a timeline, and the studio records narration per shot and re-times the video
to fit it."""
