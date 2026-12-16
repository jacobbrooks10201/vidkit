"""The app's Clean MIDI tab (mounted by vidkit.app at /clean/).

Takes come from the recorder in <project>/midi/raw/<take>.mid (+ .json sidecar:
MIDI 0:00 = video 0:00). Each take's cleaning work lives in
<project>/midi/clean/<take>/ (analysis, plan.json, proposals.json, review.json,
and the exports: <take>.clean.mid and any WAVs rendered in the editor).

    /                         the take list: analyze, clean with Claude, open the editor
    /editor/?dir=..&name=..   the piano-roll review editor (from midi-cleaner)

API (all take ?dir=<project>):
  GET  api/takes                 every raw take and how far along it is
  POST api/analyze?take=         run analyze.py + propose.py (automatic plan, no AI)
  POST api/claude?take=          run Claude Code headless with the clean-midi skill on the take
  GET  api/job?take=             the running/last job for a take
  GET  api/projects              analyzed takes (the editor's picker)
  GET  api/project/<name>        proposals + review state + AI replies
  GET  api/status/<name>         proposals mtime, AI replies, whether Claude is working
  POST api/review/<name>         save editor state
  POST api/export/<name>         save state, render <take>.clean.mid
  POST api/reassess/<name>       headless Claude on the editor's open notes
  POST api/savewav/<name>?file=  store a WAV rendered in the editor next to the take
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse, parse_qs, unquote

from ..httpbase import BaseHandler
from ..projects import REPO, project_dir

HERE = os.path.dirname(os.path.abspath(__file__))
EDITOR = os.path.join(HERE, 'editor')
STATIC = os.path.join(HERE, 'static')
PIPE = os.path.join(HERE, 'pipeline')
JOBS = {}      # (project, take) -> {proc, kind, started, log}
LOCK = threading.Lock()

TOOLS = ["Read", "Edit", "Write", "Glob", "Grep",
         "Bash(python3 vidkit/midiclean/pipeline/look.py:*)", "Bash(python3 vidkit/midiclean/pipeline/propose.py:*)",
         "Bash(python3 vidkit/midiclean/pipeline/analyze.py:*)", "Bash(python3 vidkit/midiclean/pipeline/render.py:*)",
         "Bash(python3 vidkit/midiclean/pipeline/segment.py:*)"]

CLEAN_PROMPT = (
    "Use the clean-midi skill (.claude/skills/clean-midi/SKILL.md) to clean the take {raw}. "
    "Its work folder is {work}. Do every step up to the hand-off, but don't start a server: "
    "the user reviews it in the vidkit app's Clean MIDI tab. Finish with the short hand-off summary.")
REASSESS_PROMPT = (
    "Use the clean-midi skill (.claude/skills/clean-midi/SKILL.md), section 'Reassess requests from the editor', "
    "for the work folder {work}. Handle every open request, then stop. Be concise in your final message.")


def raw_dir(proj):
    return os.path.join(proj, 'midi', 'raw')


def work_root(proj):
    return os.path.join(proj, 'midi', 'clean')


def safe_name(proj, name, need_work=True):
    name = unquote(name)
    if '/' in name or name.startswith('.') or not name:
        raise FileNotFoundError(name)
    if need_work and not os.path.isdir(os.path.join(work_root(proj), name)):
        raise FileNotFoundError(name)
    return name


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def job_info(proj, name):
    j = JOBS.get((proj, name))
    if not j:
        return {'running': False}
    running = j['proc'].poll() is None
    log = ''
    if os.path.exists(j['log']):
        with open(j['log'], errors='replace') as f:
            log = f.read()[-3000:]
    return {'running': running, 'kind': j['kind'], 'started': j['started'],
            'exit_code': None if running else j['proc'].returncode, 'log': log}


def list_takes(proj):
    out = []
    rd, wr = raw_dir(proj), work_root(proj)
    names = set()
    if os.path.isdir(rd):
        names |= {f[:-4] for f in os.listdir(rd) if f.endswith('.mid')}
    if os.path.isdir(wr):
        names |= {d for d in os.listdir(wr) if os.path.isdir(os.path.join(wr, d))}
    for n in sorted(names, reverse=True):
        wd = os.path.join(wr, n)
        side = load_json(os.path.join(rd, n + '.json'), None)
        out.append({
            'name': n,
            'raw': os.path.exists(os.path.join(rd, n + '.mid')),
            'aligned': bool(side and side.get('time_zero')),
            'duration': side.get('video_duration') if side else None,
            'notes': side.get('notes') if side else None,
            'recorded': side.get('recorded_at') if side else None,
            'analyzed': os.path.exists(os.path.join(wd, 'analysis.json')),
            # plan.json starts as a copy of plan.auto.json; it differs once Claude (or you) edit it
            'planned_by_ai': os.path.exists(os.path.join(wd, 'plan.json')) and
                load_json(os.path.join(wd, 'plan.json'), {}) != load_json(os.path.join(wd, 'plan.auto.json'), {}),
            'proposals': os.path.exists(os.path.join(wd, 'proposals.json')),
            'reviewed': os.path.exists(os.path.join(wd, 'review.json')),
            'clean_mid': os.path.exists(os.path.join(wd, n + '.clean.mid')),
            'wavs': sorted(f for f in os.listdir(wd) if f.endswith('.wav')) if os.path.isdir(wd) else [],
            'job': job_info(proj, n),
        })
    return out


def start_job(proj, name, kind, cmd_list, cwd):
    """Run a list of commands one after another in the background, logging to the take's job.log."""
    with LOCK:
        j = JOBS.get((proj, name))
        if j and j['proc'].poll() is None:
            return False, 'a job is already running for this take'
        wd = os.path.join(work_root(proj), name)
        os.makedirs(wd, exist_ok=True)
        logp = os.path.join(wd, 'job.log')
        script = ' && '.join(subprocess.list2cmdline(c) for c in cmd_list)
        log = open(logp, 'w')
        log.write(f'[{time.strftime("%H:%M:%S")}] {kind}\n')
        log.flush()
        proc = subprocess.Popen(['bash', '-c', script], cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL)
        JOBS[(proj, name)] = {'proc': proc, 'kind': kind, 'started': time.time(), 'log': logp}
        threading.Thread(target=lambda: (proc.wait(), log.close()), daemon=True).start()
    return True, 'started'


def analyze(proj, name):
    raw = os.path.join(raw_dir(proj), name + '.mid')
    if not os.path.exists(raw):
        raise FileNotFoundError(raw)
    wr = work_root(proj)
    return start_job(proj, name, 'analyze', [
        [sys.executable, os.path.join(PIPE, 'analyze.py'), raw, '--work', wr],
        [sys.executable, os.path.join(PIPE, 'propose.py'), os.path.join(wr, name)]], REPO)


def claude_job(proj, name, prompt):
    exe = shutil.which('claude')
    if not exe:
        return False, 'claude CLI not found on PATH; run /clean-midi in a Claude Code session in ~/essays instead'
    return start_job(proj, name, 'claude', [[exe, '-p', prompt, '--allowedTools', *TOOLS,
                                              '--permission-mode', 'acceptEdits']], REPO)


def clean_with_claude(proj, name):
    raw = os.path.relpath(os.path.join(raw_dir(proj), name + '.mid'), REPO)
    work = os.path.relpath(os.path.join(work_root(proj), name), REPO)
    return claude_job(proj, name, CLEAN_PROMPT.format(raw=raw, work=work))


def status(proj, name):
    wd = os.path.join(work_root(proj), name)
    j = job_info(proj, name)
    claude = j.get('kind') == 'claude'
    return dict(
        proposals_mtime=os.path.getmtime(os.path.join(wd, 'proposals.json')),
        replies=load_json(os.path.join(wd, 'ai_replies.json'), {}),
        running=bool(claude and j['running']),
        exit_code=j.get('exit_code') if claude else None,
        log=j.get('log', '')[-1500:] if claude else '',
        claude_available=bool(shutil.which('claude')),
    )


class Handler(BaseHandler):
    def proj(self, q):
        return project_dir(q.get('dir', [''])[0])

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ('/', '/index.html'):
                return self.send_file(os.path.join(STATIC, 'index.html'))
            if u.path.startswith('/editor/') or u.path == '/editor':
                rel = unquote(u.path[len('/editor/'):]) or 'index.html'
                full = os.path.abspath(os.path.join(EDITOR, rel))
                if not full.startswith(EDITOR + os.sep):
                    return self.send_error(403)
                return self.send_file(full)
            proj = self.proj(q)
            if u.path == '/api/takes':
                return self.send_json(list_takes(proj))
            if u.path == '/api/job':
                return self.send_json(job_info(proj, safe_name(proj, q['take'][0], False)))
            if u.path == '/api/projects':
                return self.send_json([dict(name=t['name'], mtime=0, reviewed=t['reviewed'])
                                       for t in list_takes(proj) if t['proposals']])
            if u.path.startswith('/api/project/'):
                name = safe_name(proj, u.path.split('/', 3)[3])
                P = load_json(os.path.join(work_root(proj), name, 'proposals.json'), None)
                P['review'] = load_json(os.path.join(work_root(proj), name, 'review.json'), None)
                P['status'] = status(proj, name)
                return self.send_json(P)
            if u.path.startswith('/api/status/'):
                return self.send_json(status(proj, safe_name(proj, u.path.split('/', 3)[3])))
            self.send_error(404)
        except FileNotFoundError:
            self.send_json({'error': 'not found'}, 404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            proj = self.proj(q)
            parts = u.path.split('/')
            if u.path in ('/api/analyze', '/api/claude'):
                name = safe_name(proj, q['take'][0], False)
                ok, msg = analyze(proj, name) if u.path == '/api/analyze' else clean_with_claude(proj, name)
                return self.send_json({'ok': ok, 'message': msg}, 200 if ok else 409)
            if len(parts) != 4 or parts[1] != 'api' or parts[2] not in ('review', 'export', 'reassess', 'savewav'):
                return self.send_json({'error': 'bad path'}, 404)
            name = safe_name(proj, parts[3])
            wd = os.path.join(work_root(proj), name)
            if parts[2] == 'savewav':
                fn = os.path.basename(q.get('file', [name + '.wav'])[0])
                if not fn.endswith('.wav'):
                    raise ValueError('not a .wav name')
                left = int(self.headers.get('Content-Length') or 0)
                with open(os.path.join(wd, fn + '.part'), 'wb') as f:
                    while left > 0:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            break
                        f.write(chunk)
                        left -= len(chunk)
                os.replace(os.path.join(wd, fn + '.part'), os.path.join(wd, fn))
                return self.send_json({'ok': True, 'path': os.path.relpath(os.path.join(wd, fn), proj)})
            state = json.loads(self.body() or b'{}')
            if state:
                with open(os.path.join(wd, 'review.json'), 'w') as f:
                    json.dump(state, f, indent=1)
            if parts[2] == 'review':
                return self.send_json({'ok': True})
            if parts[2] == 'reassess':
                ok, msg = claude_job(proj, name, REASSESS_PROMPT.format(work=os.path.relpath(wd, REPO)))
                return self.send_json({'ok': ok, 'message': msg}, 200 if ok else 409)
            r = subprocess.run([sys.executable, os.path.join(PIPE, 'render.py'), wd], capture_output=True, text=True)
            if r.returncode:
                return self.send_json({'error': r.stderr[-2000:]}, 500)
            return self.send_json({'ok': True, 'path': os.path.relpath(os.path.join(wd, name + '.clean.mid'), proj),
                                   'log': r.stdout.replace('\n', ' | ')[:4000]})
        except FileNotFoundError:
            self.send_json({'error': 'not found'}, 404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)
