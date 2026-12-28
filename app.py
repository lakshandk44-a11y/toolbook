import os, re, json, csv, io, time, hashlib, threading, datetime, collections
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import openpyxl

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('STATE_DIRECTORY', os.path.join(BASE, 'data'))
SAVE = os.path.join(DATA, 'returned.json')
PIN = os.environ.get('PIN', '1234')
# Summary PIN: kept outside git. Falls back to PIN until the file is made.
def summary_pin():
    try:
        with open(os.path.join(DATA, 'summary_pin'), encoding='utf-8') as f:
            return f.read().strip() or PIN
    except OSError:
        return PIN
BOOKS = [('hand', 'HAND_TOOL_ISSUE_BOOK.xlsm'), ('power', 'Power_Tool_Book.xlsx')]
# only these employee numbers may log in
ALLOWED = ['GTH-174', 'SGH-05', 'GTS-30', 'GTX-09', 'SGH-03']
TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
lock = threading.Lock()
cache = {}
os.makedirs(DATA, exist_ok=True)

def norm(s):
    s = re.sub(r'[^A-Z0-9]', '', str(s or '').upper())
    return re.sub(r'(?<![0-9])0+(?=[0-9])', '', s)

def text(v):
    if v is None: return ''
    if isinstance(v, datetime.datetime): return v.strftime('%Y-%m-%d')
    if isinstance(v, float) and v.is_integer(): v = int(v)
    return str(v).strip()

def read_book(kind, path):
    rows, seen = [], collections.Counter()
    for ws in openpyxl.load_workbook(path, data_only=True):
        cols = None
        for r in ws.iter_rows():
            if cols is None:
                h = {text(c.value).lower(): i for i, c in enumerate(r) if c.value is not None}
                no = h.get('service no.', h.get('number'))
                item = h.get('item', h.get('item name'))
                if no is not None and item is not None:
                    cols = dict(no=no, item=item, date=h.get('date'), qty=h.get('qty'),
                                page=h.get('page no.'), code=h.get('item code'), sup=h.get('supervisor'))
                continue
            d = {k: (text(r[i].value) if i is not None else '') for k, i in cols.items()}
            if not d['no']: continue
            sig = '|'.join([kind, d['date'], norm(d['no']), d['item'], d['qty'], d['page'], d['code']])
            seen[sig] += 1
            try: q = max(1, int(float(d['qty'])))
            except ValueError: q = 1
            d.update(key=hashlib.sha1(f'{sig}|{seen[sig]}'.encode()).hexdigest()[:16], kind=kind,
                     qty=q, row=r[0].row, struck=bool(r[cols['item']].font.strike),
                     item=d['item'] or '(නම ටයිප් කර නැත)')
            rows.append(d)
    if not rows: raise ValueError('no rows')
    return rows

def all_rows():
    out = []
    for kind, name in BOOKS:
        path = os.path.join(BASE, name)
        # the book may be uploaded as .xlsm (with macros) instead of .xlsx
        macro = os.path.splitext(path)[0] + '.xlsm'
        if os.path.exists(macro): path = macro
        try:
            m = os.path.getmtime(path)
            if cache.get(kind, (None,))[0] != m:
                cache[kind] = (m, read_book(kind, path))
        except Exception as e:
            print('READ ERROR', name, e, flush=True)
            if kind not in cache: raise
        out += cache[kind][1]
    return out

def load():
    if not os.path.exists(SAVE): return []
    with open(SAVE, encoding='utf-8') as f: return json.load(f)

def store(recs):
    today = datetime.datetime.now(TZ).strftime('%Y-%m-%d')
    for p in (SAVE, os.path.join(DATA, f'backup-{today}.json')):
        with open(p + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(recs, f, ensure_ascii=False, indent=1)
        os.replace(p + '.tmp', p)

def pending(rows, recs):
    done = collections.Counter()
    for x in recs: done[x['key']] += x['back']
    return [dict(r, left=r['qty'] - done[r['key']]) for r in rows
            if not r['struck'] and r['qty'] > done[r['key']]]

class H(BaseHTTPRequestHandler):
    def send(self, body, code=200, ctype='application/json', extra={}):
        if ctype == 'application/json': body = json.dumps(body, ensure_ascii=False)
        b = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype + '; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in extra.items(): self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def admin(self, pin=None):
        ok = self.headers.get('X-Pin', '') == (pin or PIN)
        if not ok:
            time.sleep(1)
            self.send({'error': 'PIN වැරදියි'}, 403)
        return ok

    def stores(self):
        ok = norm(self.headers.get('X-User', '')) in {norm(n) for n in ALLOWED}
        if not ok:
            time.sleep(1)
            self.send({'error': 'stores only'}, 401)
        return ok

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == '/':
            with open(os.path.join(BASE, 'index.html'), encoding='utf-8') as f:
                return self.send(f.read(), ctype='text/html')
        if u.path == '/api/items':
            if not (self.admin() and self.stores()): return
            no = norm(parse_qs(u.query).get('no', [''])[0])
            with lock: items = pending(all_rows(), load())
            return self.send([r for r in items if norm(r['no']) == no])
        if u.path == '/api/summary' and self.admin(summary_pin()):
            with lock: return self.send(load()[::-1])
        if u.path == '/api/csv' and self.admin(summary_pin()):
            s = io.StringIO()
            w = csv.writer(s)
            keys = ['time', 'kind', 'no', 'item', 'back', 'date', 'page', 'code', 'sup', 'row']
            w.writerow(keys)
            with lock:
                for x in load():
                    if x.get('cut'): continue
                    # stop Excel treating typed text as a formula
                    w.writerow([("'" + v) if isinstance(v, str) and v[:1] in ('=', '+', '-', '@') else v
                                for v in (x.get(k, '') for k in keys)])
            return self.send('\ufeff' + s.getvalue(), ctype='text/csv',
                             extra={'Content-Disposition': 'attachment; filename="returned.csv"'})
        if u.path not in ('/api/summary', '/api/csv'): self.send({'error': 'not found'}, 404)

    def do_POST(self):
        if not self.admin(summary_pin() if self.path in ('/api/cut', '/api/undo') else PIN): return
        if self.path == '/api/login':
            if self.stores(): self.send({'ok': True})
            return
        try:
            d = json.loads(self.rfile.read(min(int(self.headers['Content-Length']), 100000)))
            with lock:
                recs = load()
                if self.path == '/api/return':
                    left = {r['key']: r for r in pending(all_rows(), recs)}
                    now = datetime.datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')
                    for n, (key, q) in enumerate(d['items'].items()):
                        r = left.get(key)
                        if r and 0 < int(q) <= r['left']:
                            recs.append(dict(r, back=int(q), time=now, id=f'{time.time_ns()}-{n}'))
                elif self.path == '/api/cut':
                    ids = set(d['ids'])
                    for x in recs:
                        if x['id'] in ids: x['cut'] = True
                elif self.path == '/api/undo':
                    recs = [x for x in recs if x['id'] != d['id']]
                else:
                    return self.send({'error': 'not found'}, 404)
                store(recs)
            self.send({'ok': True})
        except Exception as e:
            print('ERROR', e, flush=True)
            self.send({'error': 'සේව් වුණේ නැහැ'}, 500)

if __name__ == '__main__':
    all_rows()
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', 8080))), H).serve_forever()
