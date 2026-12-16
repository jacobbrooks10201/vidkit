"""Finding projects and their files (shared by the vidkit app's tools).

A project is a folder under ~/essays/projects/ with a src/scenes.py. Inside it:

    sources/video, sources/images    footage and stills the shots use
    voice/                           narration takes and studio state
    midi/raw/                        takes from the MIDI recorder (.mid + .json sidecar)
    midi/clean/<take>/               the MIDI cleaner's work for one take (+ exports)
    audio/                           other sounds for the edit
    build/                           renders; build/export/ holds final exports
    edit.json                        the editor's timeline
"""
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS = os.path.join(REPO, 'projects')
RENDERS = ('final_mix.mp4', 'with_clicks.mp4', 'video_silent.mp4')
VIDEO_EXT = ('.mp4', '.mov', '.mkv', '.webm', '.m4v')
AUDIO_EXT = ('.wav', '.mp3', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.aif', '.aiff')


def is_project(d):
    return os.path.isfile(os.path.join(d, 'src', 'scenes.py'))


def list_projects(root=PROJECTS):
    """[{name, dir}] for every project folder."""
    if not os.path.isdir(root):
        return []
    return [{'name': n, 'dir': os.path.join(root, n)} for n in sorted(os.listdir(root))
            if not n.startswith(('.', '_')) and is_project(os.path.join(root, n))]


def project_dir(path):
    """A project folder from a query value, checked to be a real project under PROJECTS."""
    p = os.path.abspath(path or '')
    if not (inside(p, PROJECTS) and is_project(p)):
        raise ValueError(f'not a project: {path}')
    return p


def project_of(path):
    """Any file inside a project -> that project's folder."""
    d = os.path.dirname(os.path.abspath(path))
    while d != os.path.dirname(d):
        if is_project(d):
            return d
        d = os.path.dirname(d)
    return os.path.dirname(os.path.abspath(path))


def list_renders(root=PROJECTS, only=None):
    """[{project, file, path, mtime}] for every render under root/<project>/build/
    (only: a project folder, to list just that one's)."""
    out = []
    dirs = [only] if only else [p['dir'] for p in list_projects(root)]
    for d in dirs:
        b = os.path.join(d, 'build')
        for r in RENDERS:
            p = os.path.join(b, r)
            if os.path.isfile(p):
                out.append({'project': os.path.basename(d), 'file': r, 'path': p, 'mtime': os.path.getmtime(p)})
    return out


def files_under(proj, subdirs, exts):
    """Relative paths of files with one of exts under the given project subfolders (recursive)."""
    out = []
    for sd in subdirs:
        base = os.path.join(proj, sd)
        if not os.path.isdir(base):
            continue
        for dp, dns, fns in os.walk(base):
            dns[:] = sorted(d for d in dns if not d.startswith('.') and d not in ('shots', 'stills', 'clip'))
            for f in sorted(fns):
                if f.lower().endswith(exts) and '.part' not in f:
                    out.append(os.path.relpath(os.path.join(dp, f), proj))
    return out


def inside(path, root):
    """True if path is root or somewhere under it."""
    path, root = os.path.abspath(path), os.path.abspath(root)
    return path == root or path.startswith(root + os.sep)
