import os, json, time, re, threading, datetime, difflib, urllib.request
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

cool = {}

def keys():
    # ~/mr-keys.env : one "gemini=..", "groq=.." or "openrouter=.." per line. Read on every scan.
    found = []
    try:
        with open(os.path.expanduser('~/mr-keys.env')) as f:
            found = [tuple(x.strip() for x in l.split('=', 1)) for l in f if '=' in l and l[0] != '#']
    except FileNotFoundError: pass
    if KEY: found.append(('gemini', KEY))
    return [(p, k) for p, k in dict.fromkeys(found) if k]

def call(provider, model, key, prompt, image):
    if provider == 'gemini':
        url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
        head = {'x-goog-api-key': key}
        body = {'contents': [{'parts': [{'inline_data': {'mime_type': 'image/jpeg', 'data': image}}, {'text': prompt}]}],
                'generationConfig': {'responseMimeType': 'application/json', 'thinkingConfig': {'thinkingLevel': 'low'}}}
    else:
        url = {'groq': 'https://api.groq.com/openai/v1/chat/completions',
               'openrouter': 'https://openrouter.ai/api/v1/chat/completions'}[provider]
        head = {'Authorization': 'Bearer ' + key}
        body = {'model': model, 'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': prompt},
                {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + image}}]}]}
        if provider == 'groq': body.update(response_format={'type': 'json_object'}, reasoning_format='hidden')
    head.update({'Content-Type': 'application/json', 'User-Agent': 'mr-scan/1.0'})
    with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(), head), timeout=20) as r:
        out = json.load(r)
    text = (''.join(p.get('text', '') for p in out['candidates'][0]['content']['parts'])
            if provider == 'gemini' else out['choices'][0]['message']['content'])
    res = json.loads(text[text.index('{'):text.rindex('}') + 1])
    if not isinstance(res.get('rows'), list): raise ValueError('bad answer')
    return res

def match(written, items):
    # used when a backup AI did not get the item list
    learned = load('learn.json', {}).get(written.lower())
    words = re.findall(r'[a-z0-9]+', written.lower())
    scored = []
    for i, (no, desc) in enumerate(items):
        have = re.findall(r'[a-z0-9]+', desc.lower())
        score = sum(bool(difflib.get_close_matches(w, have, 1, .75)) for w in words) / max(len(words), 1)
        # never offer a different colour from the one written
        colours = {'clear', 'white', 'black', 'grey', 'gray', 'red', 'blue', 'green', 'yellow', 'brown'}
        want = {w.replace('gray', 'grey') for w in words if w in colours}
        got = {w.replace('gray', 'grey') for w in have if w in colours}
        if want and got and not want & got: score = 0
        if no == learned: score = 2
        if score >= .5: scored.append((-score, i))
    return [items[i] for _, i in sorted(scored)[:5]]

def fix_date(text, today=None):
    today = today or datetime.datetime.now(TZ).date()
    try: y, mon, day = map(int, text.split('-'))
    except ValueError: return '', True
    changed = False
    if y < 2026:
        # "24/12/26" read backwards gives 2024-12-26
        if day == today.year % 100: day = y % 100
        y, changed = today.year, True
    try:
        d = datetime.date(y, mon, day)
        if d > today and changed and y > 2026: d = d.replace(year=y - 1)
    except ValueError: return '', True
    return d.isoformat(), changed or not 0 <= (today - d).days <= 3

def scan(image):
    m = master()
    base = f'''Read this handwritten Material Requisition (the photo may be rotated).
Return JSON: {{"mr":"printed number","date":"MR Date as YYYY-MM-DD, empty if unreadable. It is written dd/mm/yy (24/12/26 = 2026-12-24) or yyyy/mm/dd. Today is {datetime.datetime.now(TZ):%Y-%m-%d}; MRs are only a few days old",
"officer":"Requested by name","deduct":false,"rows":[{{"written":"description as written","qty":"Req. quantity","unit":"",
"cost":"cost code NN-NN-NN-NN","matches":[],"sure":true}}]}}
Never guess: use "" for anything unreadable. A brace or one cost code spanning rows applies to each of those rows.
Set sure=false if the text, quantity or cost code is doubtful, or if more than one item (size, type, colour) fits.
Known officers: {', '.join(m['officers'])}. Use that spelling if it matches.'''
    full = base + f'''
Put in matches the indexes of fitting ITEMS, best first, max 5, or [] if none is that material.
Earlier user corrections (written => item no): {json.dumps(load('learn.json', {}), ensure_ascii=False)}
ITEMS (index|description):
''' + '\n'.join(f'{i}|{d}' for i, (n, d) in enumerate(m['items']))
    have = keys()
    if not have: raise ValueError('AI key එකක් නැහැ (~/mr-keys.env)')
    plan = [(p, model, k) for p, model in (('gemini', MODEL), ('groq', 'qwen/qwen3.8-27b'),
            ('gemini', 'gemini-3.5-flash-lite'), ('openrouter', 'google/gemma-4-31b-it:free'))
            for kp, k in have if kp == p]
    for step in plan:
        if cool.get(step, 0) > time.time(): continue
        provider, model, key = step
        start = time.time()
        try:
            res = call(provider, model, key, full if provider == 'gemini' else base, image)
        except Exception as e:
            code = getattr(e, 'code', None)
            # skip a failing key for a while, so later scans do not waste time on it
            cool[step] = time.time() + (3600 if code in (401, 403) else 600 if code == 429 else 60 if code == 503 else 0)
            print(f'scan fail {provider} {model} {time.time() - start:.1f}s {e!r}', flush=True)
            continue
        print(f'scan ok {provider} {model} {time.time() - start:.1f}s', flush=True)
        for row in res['rows']:
            if provider == 'gemini':
                row['matches'] = [m['items'][i] for i in row.get('matches', []) if isinstance(i, int) and 0 <= i < len(m['items'])]
            else:
                row['matches'] = match(str(row.get('written', '')), m['items'])
        res['backup'] = model != MODEL
        res['date'], res['dateWarn'] = fix_date(str(res.get('date', '')))
        return res
    raise ValueError('AI ඔක්කොම busy හෝ සීමාව ඉවරයි. ටිකකින් ආයෙ')

def save(d):
    recs, learn, m = load('recs.json', []), load('learn.json', {}), master()
    old = next((r for r in recs if r['id'] == d.get('id')), None)
    if old and old['sent']: raise ValueError('දැනටමත් Excel එකට ගිහින්')
    mr = clean(d['mr'])
    day = clean(d.get('date', ''))
    if datetime.date.fromisoformat(day).year < 2026: raise ValueError('Date එකේ අවුරුද්ද වැරදියි')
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
