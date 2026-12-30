import os, re, json, csv, io, time, hashlib, threading, datetime, collections
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import zlib, struct, functools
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
ALLOWED = ['GTH-174', 'SGH-05', 'GTS-30', 'GTX-09', 'SGH-03', 'TFH-23']
# the admin's devices may log in as any allowed number
ADMIN_NO = 'SGH-03'
ADMIN_DEVICES = 2  # PC + phone
LOCKS = os.path.join(DATA, 'device_locks.json')   # {employee_no: {"token": "..."}}
LOGINS = os.path.join(DATA, 'logins.json')        # [{"time":..,"no":..,"ip":..}] kept 14 days
LOGIN_KEEP_DAYS = 14
USERS = os.path.join(DATA, 'users.json')         # allowed numbers, once the admin edits them
PAUSED = os.path.join(DATA, 'paused')            # exists while the admin has locked the system
MAX_WRONG, BLOCK_SECONDS = 5, 300
wrong = {}                                       # ip -> [count, last time]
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

def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f: return json.load(f)
    except OSError:
        return default

def write_json(path, data):
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + '.tmp', path)

def load_locks():
    return read_json(LOCKS, {})

def save_locks(d):
    write_json(LOCKS, d)

def tokens(entry):
    # "tokens" is a list; older entries have a single "token"
    return entry.get('tokens') or ([entry['token']] if entry.get('token') else [])

def device_ok(locks, no, token):
    # this number's own device, or one of the admin's devices
    if len(token) < 32: return False
    return any(token in tokens(locks.get(k, {})) for k in (no, norm(ADMIN_NO)))

def allowed():
    return read_json(USERS, ALLOWED)

def load_logins():
    cutoff = (datetime.datetime.now(TZ) - datetime.timedelta(days=LOGIN_KEEP_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
    return [x for x in read_json(LOGINS, []) if x['time'] >= cutoff]

def log_login(no, ip):
    entries = load_logins()
    entries.append({'time': datetime.datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S'), 'no': no, 'ip': ip})
    write_json(LOGINS, entries)

def pending(rows, recs):
    done = collections.Counter()
    for x in recs: done[x['key']] += x['back']
    return [dict(r, left=r['qty'] - done[r['key']]) for r in rows
            if not r['struck'] and r['qty'] > done[r['key']]]

@functools.lru_cache(maxsize=2)
def icon(n):
    # home-screen icon (red toolbox), drawn here so no image file is needed
    def pixel(x, y):
        u, v = x / n, y / n
        if .25 <= u <= .75 and .43 <= v <= .72:
            if .50 <= v <= .53 or (.45 <= v <= .58 and (.34 <= u <= .39 or .61 <= u <= .66)): return (255, 255, 255)
            return (225, 52, 60)
        if .38 <= u <= .62 and .30 <= v < .43 and not (.43 < u < .57 and v > .35): return (255, 255, 255)
        t = (u + v) / 2
        return (int(124 - 104 * t), int(108 + 76 * t), int(255 - 89 * t))
    raw = b''.join(b'\0' + bytes(c for x in range(n) for c in pixel(x, y)) for y in range(n))
    part = lambda k, d: struct.pack('>I', len(d)) + k + d + struct.pack('>I', zlib.crc32(k + d))
    return (b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', n, n, 8, 2, 0, 0, 0))
            + part(b'IDAT', zlib.compress(raw)) + part(b'IEND', b''))

MANIFEST = {'name': 'Tool Book', 'short_name': 'Tool Book', 'start_url': '/', 'display': 'standalone',
            'background_color': '#0a0f1f', 'theme_color': '#0a0f1f',
            'icons': [{'src': f'/icon-{n}.png', 'sizes': f'{n}x{n}', 'type': 'image/png'} for n in (192, 512)]}

def is_admin_device(token):
    return len(token) >= 32 and token in tokens(load_locks().get(norm(ADMIN_NO), {}))

class H(BaseHTTPRequestHandler):
    def send(self, body, code=200, ctype='application/json', extra={}):
        if ctype == 'application/json': body = json.dumps(body, ensure_ascii=False)
        b = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype + '; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in extra.items(): self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def client_ip(self):
        # behind a reverse proxy the real address is in X-Forwarded-For; fall back to the socket peer
        xff = self.headers.get('X-Forwarded-For')
        return xff.split(',')[0].strip() if xff else self.client_address[0]

    def admin(self, pin=None):
        # block a network after too many wrong PINs; the admin's own devices are never blocked
        ip = self.headers.get('X-Forwarded-For', self.client_address[0]).split(',')[-1].strip()
        count, at = wrong.get(ip, (0, 0))
        if time.time() - at > BLOCK_SECONDS: count = 0
        if count >= MAX_WRONG and not is_admin_device(self.headers.get('X-Device', '')):
            self.send({'error': 'වැරදි PIN වැඩියි. විනාඩි 5කින් උත්සාහ කරන්න'}, 429)
            return False
        # while locked, people can log in but nothing else; only SGH-03 on an admin device is not affected
        boss = norm(self.headers.get('X-User', '')) == norm(ADMIN_NO) and is_admin_device(self.headers.get('X-Device', ''))
        if os.path.exists(PAUSED) and self.path != '/api/login' and not boss:
            self.send({'error': 'System එක තාවකාලිකව lock කරලා තියෙනවා'}, 423)
            return False
        ok = self.headers.get('X-Pin', '') == (pin or PIN)
        if ok: wrong.pop(ip, None)
        else:
            wrong[ip] = [count + 1, time.time()]
            time.sleep(1)
            self.send({'error': 'PIN වැරදියි'}, 403)
        return ok

    def stores(self):
        no = norm(self.headers.get('X-User', ''))
        if no not in {norm(n) for n in allowed()}:
            time.sleep(1)
            self.send({'error': 'stores only'}, 401)
            return False
        # login does its own device check (it may register a new phone)
        if self.path != '/api/login' and not device_ok(load_locks(), no, self.headers.get('X-Device', '')):
            time.sleep(1)
            self.send({'error': 'locked'}, 409)
            return False
        return True

    def boss(self):
        # admin panel: summary PIN, logged in as the admin, on an admin device
        if not self.admin(summary_pin()): return False
        ok = norm(self.headers.get('X-User', '')) == norm(ADMIN_NO) and is_admin_device(self.headers.get('X-Device', ''))
        if not ok: self.send({'error': 'admin only'}, 401)
        return ok

    def admin_get(self, what):
        if not self.boss(): return
        with lock:
            if what == 'state': return self.send({'locked': os.path.exists(PAUSED)})
            if what == 'pending':
                return self.send(sorted(pending(all_rows(), load()), key=lambda r: r['date']))
            if what == 'staff':
                locks, last = load_locks(), {norm(x['no']): x['time'] for x in load_logins()}
                return self.send([{'no': n, 'count': len(tokens(locks.get(norm(n), {}))), 'last': last.get(norm(n), ''),
                                   'admin': norm(n) == norm(ADMIN_NO)} for n in allowed()])
            if what == 'logins': return self.send(load_logins()[::-1])
            if what == 'backup':
                return self.send(load(), extra={'Content-Disposition': 'attachment; filename="backup.json"'})
            if what == 'activity':
                s = io.StringIO()
                w = csv.writer(s)
                keys = ['time', 'operator', 'no', 'item', 'back', 'date', 'kind']
                w.writerow(keys)
                for x in load():
                    w.writerow([("'" + v) if isinstance(v, str) and v[:1] in ('=', '+', '-', '@') else v
                                for v in (x.get(k, '') for k in keys)])
                return self.send('\ufeff' + s.getvalue(), ctype='text/csv')
        self.send({'error': 'not found'}, 404)

    def admin_post(self, what):
        if not self.boss(): return
        d = json.loads(self.rfile.read(min(int(self.headers['Content-Length']), 1000)))
        value = str(d.get('value', '')).strip().upper()
        no = norm(value)
        with lock:
            locks, users = load_locks(), list(allowed())
            if what == 'lock' and value in ('ON', 'OFF'):
                if value == 'ON': open(PAUSED, 'w').close()
                elif os.path.exists(PAUSED): os.remove(PAUSED)
            elif what == 'reset':
                if no == norm(ADMIN_NO):  # keep the device that is doing the reset
                    locks[no] = {'tokens': [self.headers.get('X-Device', '')]}
                else:
                    locks.pop(no, None)
                save_locks(locks)
            elif what == 'add' and re.fullmatch(r'[A-Z]+-\d+', value) and no not in map(norm, users):
                write_json(USERS, users + [value])
            elif what == 'remove' and no != norm(ADMIN_NO):
                write_json(USERS, [n for n in users if norm(n) != no])
                locks.pop(no, None); save_locks(locks)
            elif what == 'pin' and re.fullmatch(r'\d{4,12}', value):
                with open(os.path.join(DATA, 'summary_pin'), 'w', encoding='utf-8') as f: f.write(value)
            else:
                return self.send({'error': 'වැරදියි හෝ දැනටමත් තියෙනවා'}, 400)
        self.send({'ok': True})

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == '/manifest.json': return self.send(MANIFEST)
        if u.path in ('/icon-192.png', '/icon-512.png'):
            return self.send(icon(int(u.path[6:9])), ctype='image/png')
        if u.path == '/api/tool':
            if not (self.admin() and self.stores()): return
            flat = lambda v: re.sub(r'\s+', '', v).casefold()
            q = flat(parse_qs(u.query).get('name', [''])[0])
            with lock: items = pending(all_rows(), load())
            return self.send([r for r in items if len(q) >= 2 and q in flat(r['item'])][:200])
        if u.path == '/':
            with open(os.path.join(BASE, 'index.html'), encoding='utf-8') as f:
                return self.send(f.read(), ctype='text/html')
        if u.path.startswith('/api/admin/'): return self.admin_get(u.path[11:])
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
        if self.path.startswith('/api/admin/'): return self.admin_post(self.path[11:])
        if not self.admin(summary_pin() if self.path in ('/api/cut', '/api/undo') else PIN): return
        if self.path == '/api/login':
            if not self.stores(): return
            raw_no, ip = self.headers.get('X-User', '').strip(), self.client_ip()
            no = norm(raw_no)
            token = self.headers.get('X-Device', '')
            err = 'locked'
            with lock:
                locks = load_locks()
                ok = device_ok(locks, no, token)
                if not ok and len(token) >= 32:
                    mine = tokens(locks.get(no, {}))
                    if any(token in tokens(v) for v in locks.values()):
                        err = 'phone'  # this device already belongs to another number
                    elif len(mine) < (ADMIN_DEVICES if no == norm(ADMIN_NO) else 1):
                        locks[no] = {'tokens': mine + [token]}; save_locks(locks)
                        ok = True
                if ok: log_login(raw_no, ip)
            if ok: self.send({'ok': True, 'admin': is_admin_device(token)})
            else:
                time.sleep(1)
                self.send({'error': err}, 409)
            return
        if self.path == '/api/return' and not self.stores(): return
        try:
            d = json.loads(self.rfile.read(min(int(self.headers['Content-Length']), 100000)))
            with lock:
                recs = load()
                if self.path == '/api/return':
                    operator = self.headers.get('X-User', '').strip()  # who was logged in and tapped Save
                    left = {r['key']: r for r in pending(all_rows(), recs)}
                    now = datetime.datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')
                    for n, (key, q) in enumerate(d['items'].items()):
                        r = left.get(key)
                        if r and 0 < int(q) <= r['left']:
                            recs.append(dict(r, back=int(q), time=now, id=f'{time.time_ns()}-{n}', operator=operator))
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
