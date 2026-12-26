import os, json, time, re, threading, datetime, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('DATA', os.path.expanduser('~/mr-data'))
PIN, KEY = os.environ['PIN'], os.environ.get('KEY', '')
MODEL = os.environ.get('MODEL', 'gemini-3.6-flash')
TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
os.makedirs(DATA, exist_ok=True)
lock = threading.Lock()
fails = []

def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding='utf-8') as f: return json.load(f)
    except FileNotFoundError: return default

def store(name, value):
    p = os.path.join(DATA, name)
    with open(p + '.tmp', 'w', encoding='utf-8') as f: json.dump(value, f, ensure_ascii=False)
    os.replace(p + '.tmp', p)

def master(): return load('master.json', {'items': [], 'officers': [], 'mrs': [], 'project': ''})

def clean(v): return re.sub(r'[\t\r\n]+', ' ', str(v)).strip()

def set_master(text):
    m = {'items': [], 'officers': [], 'mrs': [], 'project': ''}
    for line in text.splitlines():
        p = line.split('\t')
        if p[0] == 'I': m['items'].append([p[1], p[2]])
        elif p[0] == 'O': m['officers'].append(p[1])
        elif p[0] == 'M': m['mrs'].append(p[1])
        elif p[0] == 'P': m['project'] = p[1]
    if m['items']: store('master.json', m)
    return len(m['items'])

def scan(image):
    m = master()
    listing = '\n'.join(f'{i}|{d}' for i, (n, d) in enumerate(m['items']))
    prompt = f'''Read this handwritten Material Requisition (the photo may be rotated).
Return JSON: {{"mr":"printed number","date":"MR Date as YYYY-MM-DD (written as yy/mm/dd or yyyy/mm/dd); empty if unreadable","officer":"Requested by name","deduct":false,"rows":[{{"written":"description as written",
"qty":"Req. quantity","unit":"","cost":"cost code NN-NN-NN-NN","matches":[item indexes, best first, max 5],"sure":true}}]}}
Never guess: use "" for anything unreadable. A brace or one cost code spanning rows applies to each of those rows.
Set sure=false if the text, quantity or cost code is doubtful, or if more than one item (size, type, colour) fits.
matches must be [] if no listed item is that material.
Known officers: {', '.join(m['officers'])}. Use that spelling if it matches.
Earlier user corrections (written => index item no): {json.dumps(load('learn.json', {}), ensure_ascii=False)}
ITEMS (index|description):
{listing}'''
    body = {'contents': [{'parts': [{'inline_data': {'mime_type': 'image/jpeg', 'data': image}}, {'text': prompt}]}],
            'generationConfig': {'responseMimeType': 'application/json'}}
    req = urllib.request.Request(
        f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent',
        json.dumps(body).encode(), {'Content-Type': 'application/json', 'x-goog-api-key': KEY})
    with urllib.request.urlopen(req, timeout=90) as r: out = json.load(r)
    res = json.loads(''.join(p.get('text', '') for p in out['candidates'][0]['content']['parts']))
    for row in res.get('rows', []):
        row['matches'] = [m['items'][i] for i in row.get('matches', []) if isinstance(i, int) and 0 <= i < len(m['items'])]
    return res

def save(d):
    recs, learn, m = load('recs.json', []), load('learn.json', {}), master()
    old = next((r for r in recs if r['id'] == d.get('id')), None)
    if old and old['sent']: raise ValueError('දැනටමත් Excel එකට ගිහින්')
    mr = clean(d['mr'])
    day = clean(d.get('date', ''))
    datetime.date.fromisoformat(day)
    dup = any(r['mr'] == mr and r is not old for r in recs) or (not old and mr in m['mrs'])
    if dup and not d.get('force'): return {'duplicate': True}
    if old: recs.remove(old)
    rows = [{k: clean(x.get(k, '')) for k in ('no', 'desc', 'qty', 'cost', 'officer', 'written')} for x in d['rows']]
    for x in rows:
        if x['written'] and x['no']: learn[x['written'].lower()] = x['no']
    recs.append({'id': str(time.time_ns()), 'mr': mr, 'date': day, 'rows': rows, 'sent': False,
                 'time': datetime.datetime.now(TZ).strftime('%Y-%m-%d %H:%M')})
    store('recs.json', recs)
    store('learn.json', dict(list(learn.items())[-200:]))
    return {'ok': True}

def pull():
    project = master()['project']
    return ''.join('\t'.join([f"{r['id']}-{i}", r['mr'], x['no'], x['desc'], x['qty'], project, x['cost'], x['officer'], r.get('date', '')]) + '\n'
                   for r in load('recs.json', []) if not r['sent'] for i, x in enumerate(r['rows']))

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, body, code=200, ctype='application/json'):
        if ctype == 'application/json': body = json.dumps(body, ensure_ascii=False)
        b = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype + '; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b)

    def auth(self):
        fails[:] = [t for t in fails if t > time.time() - 600]
        if len(fails) < 10 and self.headers.get('X-Pin') == PIN: return True
        fails.append(time.time()); time.sleep(1)
        self.send({'error': 'PIN වැරදියි (10 වතාවකට පස්සේ විනාඩි 10ක් lock)'}, 403)

    def do_GET(self):
        if self.path == '/':
            with open(os.path.join(BASE, 'mr.html'), encoding='utf-8') as f: return self.send(f.read(), ctype='text/html')
        if not self.auth(): return
        with lock:
            if self.path == '/api/master': return self.send(master())
            if self.path == '/api/list': return self.send(load('recs.json', [])[::-1][:100])
            if self.path == '/api/pull': return self.send(pull(), ctype='text/plain')
        self.send({'error': 'not found'}, 404)

    def do_POST(self):
        if not self.auth(): return
        try:
            n = int(self.headers['Content-Length'])
            if n > 8_000_000: raise ValueError('photo එක ලොකු වැඩියි')
            raw = self.rfile.read(n).decode('utf-8-sig')
            if self.path == '/api/scan': return self.send(scan(json.loads(raw)['image']))
            with lock:
                if self.path == '/api/master': return self.send({'items': set_master(raw)})
                if self.path == '/api/save': return self.send(save(json.loads(raw)))
                recs = load('recs.json', [])
                if self.path == '/api/ack':
                    ids = {x.split('-')[0] for x in raw.split()}
                    for r in recs:
                        if r['id'] in ids: r['sent'] = True
                elif self.path == '/api/delete':
                    recs = [r for r in recs if r['sent'] or r['id'] != json.loads(raw)['id']]
                else: return self.send({'error': 'not found'}, 404)
                store('recs.json', recs)
            self.send({'ok': True})
        except Exception as e:
            print('ERROR', repr(e), flush=True)
            self.send({'error': 'වැරැද්දක්: ' + str(e)[:200]}, 500)

if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('PORT', 8096))), H).serve_forever()
