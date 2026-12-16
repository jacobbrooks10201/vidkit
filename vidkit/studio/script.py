"""Read a project's SCRIPT.md: sections ('## ...'), shot cues ('[S1a — ...]')
and the narration that follows each cue."""
import os
import re

CUE = re.compile(r'^\[(S\d+[a-z]?)\b\s*[—-]?\s*(.*)$')


def parse_script(path):
    """{shot id: {'section', 'cue', 'text'}}. Missing file -> {}."""
    if not os.path.exists(path):
        return {}
    out, section, cur, in_cue = {}, '', None, False
    for line in open(path).read().split('## Facts to double-check')[0].splitlines():
        s = line.strip()
        if s.startswith('## '):
            section, cur = s[3:].strip(), None
            continue
        m = CUE.match(s)
        if m:
            cur = m.group(1)
            out[cur] = {'section': section, 'cue': m.group(2).rstrip(']'), 'text': ''}
            in_cue = not s.endswith(']')
            continue
        if cur is None:
            continue
        if in_cue:
            # a cue that continues over several lines, up to the closing bracket
            out[cur]['cue'] += ' ' + s.rstrip(']')
            in_cue = not s.endswith(']')
            continue
        if not s or s.startswith(('---', '(')):
            if not s and out[cur]['text'] and not out[cur]['text'].endswith('\n\n'):
                out[cur]['text'] += '\n\n'
            continue
        out[cur]['text'] += (' ' if out[cur]['text'] and not out[cur]['text'].endswith('\n') else '') + s
    for v in out.values():
        v['text'] = v['text'].strip()
        v['cue'] = v['cue'].strip()
    return out


def write_script(path, sid, text=None, cue=None):
    """Replace one shot's narration (and/or cue) in SCRIPT.md, leaving
    everything else, including stage directions in parentheses, untouched."""
    lines = open(path).read().split('\n')
    i = next((k for k, l in enumerate(lines) if (m := CUE.match(l.strip())) and m.group(1) == sid), None)
    if i is None:
        raise KeyError(f'{sid} has no cue line in {os.path.basename(path)}')
    j = i
    while not lines[j].rstrip().endswith(']') and j + 1 < len(lines):
        j += 1
    k = j + 1
    while k < len(lines):
        s = lines[k].strip()
        if CUE.match(s) or s.startswith('## ') or s.startswith('---'):
            break
        k += 1
    body = lines[j + 1:k]
    if text is not None:
        keep = [l for l in body if l.strip().startswith('(')]
        paras = [p.strip() for p in text.replace('\r', '').split('\n\n') if p.strip()]
        new = ['']
        for p in paras:
            new += [' '.join(p.split('\n')), '']
        for l in keep:
            new += [l, '']
        body = new
    head = lines[i:j + 1]
    if cue is not None:
        head = [f'[{sid} — {" ".join(cue.split())}]']
    lines[i:k] = head + body
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write('\n'.join(lines))
    os.replace(tmp, path)
