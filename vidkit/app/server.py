"""The vidkit app: every tool of the video workflow in one page.

    python -m vidkit [--port 8765]          then open http://localhost:8765

Tabs (each tool is mounted under its own prefix and gets the chosen project as ?dir=):
    /voice/    Voice: record narration shot by shot, set voice + clip levels, re-render to fit
    /record/   Record MIDI: play the render, record your keyboard to it (-> midi/raw/)
    /clean/    Clean MIDI: analyze / AI-clean a take, review it, export MIDI + WAV (-> midi/clean/)
    /edit/     Edit & Mix: cut and arrange the picture, lay the score and other audio, export

Projects are the folders under ~/essays/projects/ with a src/scenes.py.
"""
import argparse
import os
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

from ..httpbase import BaseHandler
from ..projects import list_projects, PROJECTS
from ..studio.server import Handler as VoiceHandler
from ..midirec.server import Handler as RecordHandler, MON
from ..midiclean.server import Handler as CleanHandler
from ..edit.server import Handler as EditHandler

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
TOOLS = {'voice': VoiceHandler, 'record': RecordHandler, 'clean': CleanHandler, 'edit': EditHandler}


class Handler(BaseHandler):
    """Routes /<tool>/... to that tool's handler with the prefix stripped. Each
    request gets a fresh handler object, so switching its class per request is safe."""

    def route(self, method):
        u = urlparse(self.path)
        parts = u.path.split('/', 2)
        tool = TOOLS.get(parts[1]) if len(parts) > 1 else None
        if tool is None:
            return False
        if len(parts) == 2:                       # /voice -> /voice/ (relative URLs need the slash)
            self.send_response(301)
            self.send_header('Location', u.path + '/' + ('?' + u.query if u.query else ''))
            self.end_headers()
            return True
        self.path = '/' + parts[2] + ('?' + u.query if u.query else '')
        self.__class__ = tool
        getattr(tool, method)(self)
        return True

    def do_GET(self):
        if self.route('do_GET'):
            return
        u = urlparse(self.path)
        if u.path in ('/', '/index.html'):
            return self.send_file(os.path.join(STATIC, 'index.html'))
        if u.path == '/api/projects':
            return self.send_json(list_projects())
        self.send_error(404)

    def do_POST(self):
        if not self.route('do_POST'):
            self.send_error(404)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=8765)
    a = ap.parse_args()
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), Handler)
    print(f'vidkit: http://localhost:{a.port}  (projects in {PROJECTS})', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        MON.select(None)      # release the MIDI port


if __name__ == '__main__':
    main()
