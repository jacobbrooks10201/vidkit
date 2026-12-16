"""voice/state.json: recorded takes and studio choices for a project.

Several processes write it (the studio server, a mastering job, a render), so
every read-modify-write goes through an exclusive file lock.
"""
import contextlib
import fcntl
import json
import os


class VoiceState:
    def __init__(self, proj):
        self.dir = os.path.join(os.path.abspath(proj), 'voice')
        self.path = os.path.join(self.dir, 'state.json')

    @contextlib.contextmanager
    def _lock(self):
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, '.lock'), 'w') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _load(self):
        if os.path.exists(self.path):
            with open(self.path) as f:
                st = json.load(f)
        else:
            st = {}
        st.setdefault('shots', {})
        return st

    def read(self):
        with self._lock():
            return self._load()

    @contextlib.contextmanager
    def edit(self):
        """with VoiceState(p).edit() as st: ... (saved atomically on exit)"""
        with self._lock():
            st = self._load()
            yield st
            tmp = self.path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(st, f, indent=1)
            os.replace(tmp, self.path)
