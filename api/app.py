import hmac
import os
import sqlite3
import time
from collections import defaultdict, deque

import numpy as np
from flask import Flask, g, jsonify, request
from flask_cors import CORS

import engine

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, 'game.db')
# Your GitHub Pages ORIGIN (scheme + host, no path). Or set the ALLOWED_ORIGIN env var.
ORIGIN = os.environ.get('ALLOWED_ORIGIN', 'https://YOURNAME.github.io')
MAX_OBJECTS, MAX_QUESTIONS, MAX_PENDING = 2000, 500, 100
WRITES_PER_MIN = 10
# Secret lives in the server's WSGI file (never in the repo). Empty = admin endpoints disabled.
ADMIN_TOKEN = os.environ.get('ADMIN_TOKEN', '')

SCHEMA = """
create table if not exists objects  (id integer primary key, name text not null unique collate nocase, approved integer not null default 0);
create table if not exists questions(id integer primary key, text text not null unique collate nocase, approved integer not null default 0);
create table if not exists cells    (o integer, q integer, yes real default 0, no real default 0, primary key (o, q));
"""

app = Flask(__name__)
CORS(app, origins=[ORIGIN])


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def db():
    if 'db' not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_):
    d = g.pop('db', None)
    if d:
        d.close()


@app.errorhandler(ValueError)
@app.errorhandler(TypeError)
def bad_request(_):
    return jsonify(error='bad request'), 400


# ---------- helpers ----------

hits = defaultdict(deque)


def rate_limited(kind='write', limit=WRITES_PER_MIN, count=True):
    ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[-1].strip()   # last hop = added by the host's proxy; earlier entries are client-supplied
    now = time.time()
    if len(hits) > 5000:
        hits.clear()
    d = hits[(kind, ip)]
    while d and now - d[0] > 60:
        d.popleft()
    if len(d) >= limit:
        return True
    if count:
        d.append(now)
    return False


def text(s, required=True):
    s = ' '.join(str(s or '').split())[:80]
    if required and not s:
        raise ValueError
    return s


def body():
    b = request.get_json(force=True, silent=True)
    if not isinstance(b, dict):
        raise ValueError
    return b


def answers_of(b):
    a = b.get('answers') or {}
    if not isinstance(a, dict) or len(a) > 100:
        raise ValueError
    out = {int(q): float(v) for q, v in a.items()}
    if any(not 0 <= v <= 1 for v in out.values()):
        raise ValueError
    return out


_cache = {}


def index_map(ids):
    """id -> position lookup array (-1 for ids that are not present)."""
    m = np.full(max(ids, default=0) + 1, -1)
    for pos, x in enumerate(ids):
        m[x] = pos
    return m


def load():
    """(objects, questions, id->row, id->col, P). Cached until the database file changes."""
    d = db()
    st = os.stat(DB_PATH)
    key = (st.st_mtime_ns, st.st_size)
    if _cache.get('key') == key:
        return _cache['val']
    objs = d.execute('select id, name from objects where approved = 1 order by id').fetchall()
    qs = d.execute('select id, text from questions where approved = 1 order by id').fetchall()
    oi = {r['id']: i for i, r in enumerate(objs)}
    qi = {r['id']: i for i, r in enumerate(qs)}
    yes, no = np.zeros((len(objs), len(qs))), np.zeros((len(objs), len(qs)))
    cur = d.cursor()
    cur.row_factory = None                           # plain tuples: much faster for tens of thousands of rows
    raw = cur.execute('select o, q, yes, no from cells').fetchall()
    if raw and len(objs) and len(qs):
        a = np.array(raw, dtype=float)
        om, qm = index_map(list(oi)), index_map(list(qi))
        o, q = a[:, 0].astype(int), a[:, 1].astype(int)
        ok = (o < len(om)) & (q < len(qm))           # drop cells of pending / deleted items
        o, q, a = o[ok], q[ok], a[ok]
        oo, qq = om[o], qm[q]
        ok = (oo >= 0) & (qq >= 0)
        yes[oo[ok], qq[ok]], no[oo[ok], qq[ok]] = a[ok, 2], a[ok, 3]
    val = (objs, qs, oi, qi, engine.probs(yes, no))
    _cache['key'], _cache['val'] = key, val
    return val


def add_counts(o, q, yes, no):
    db().execute('insert into cells(o, q, yes, no) values (?,?,?,?) '
                 'on conflict(o, q) do update set yes = yes + excluded.yes, no = no + excluded.no',
                 (o, q, yes, no))


def learn(o, answers):
    known = {r['id'] for r in db().execute('select id from questions')}
    for q, v in answers.items():
        if v != 0.5 and q in known:      # "don't know" teaches nothing
            add_counts(o, q, v, 1 - v)


# ---------- API (stateless: the browser keeps the answers) ----------

@app.post('/api/next')
def api_next():
    b = body()
    answers = answers_of(b)
    rejected = [int(x) for x in (b.get('rejected') or [])][:50]
    objs, qs, oi, qi, P = load()
    if not objs or not qs:
        return jsonify(error='database is empty'), 409
    cols = {qi[q]: v for q, v in answers.items() if q in qi}
    r = engine.step(P, cols, [oi[o] for o in rejected if o in oi])
    if r['done']:
        if r['guess'] is None:
            return jsonify(done=True, guess=None)
        o = objs[r['guess']]
        return jsonify(done=True, guess={'id': o['id'], 'name': o['name'], 'p': round(r['p'], 3)})
    q = qs[r['q']]
    return jsonify(done=False, question={'id': q['id'], 'text': q['text']},
                   top=[{'name': objs[i]['name'], 'p': round(p, 3)} for i, p in r['top']])


@app.post('/api/learn')
def api_learn():
    """The guess was right: reinforce this object with the answers given."""
    if rate_limited():
        return jsonify(error='slow down'), 429
    b = body()
    o = int(b['object_id'])
    if not db().execute('select 1 from objects where id = ?', (o,)).fetchone():
        raise ValueError
    learn(o, answers_of(b))
    db().commit()
    return jsonify(ok=True)


@app.post('/api/teach')
def api_teach():
    """Unknown object. Optionally also a question that separates it from the wrong guess."""
    if rate_limited():
        return jsonify(error='slow down'), 429
    b = body()
    name, question = text(b.get('name')), text(b.get('question'), required=False)
    d = db()
    if d.execute('select count(*) from objects').fetchone()[0] >= MAX_OBJECTS or pending_count() >= MAX_PENDING:
        return jsonify(error='database full'), 409
    d.execute('insert or ignore into objects(name) values (?)', (name,))
    new = d.execute('select id from objects where name = ?', (name,)).fetchone()['id']
    learn(new, answers_of(b))
    if question and b.get('new_yes') is not None:
        if d.execute('select count(*) from questions').fetchone()[0] >= MAX_QUESTIONS:
            return jsonify(error='database full'), 409
        d.execute('insert or ignore into questions(text) values (?)', (question,))
        q = d.execute('select id from questions where text = ?', (question,)).fetchone()['id']
        yes = bool(b['new_yes'])
        add_counts(new, q, 3.0 * yes, 3.0 * (not yes))
        wrong = b.get('wrong_id')
        if wrong is not None and int(wrong) != new and \
                d.execute('select 1 from objects where id = ?', (int(wrong),)).fetchone():
            add_counts(int(wrong), q, 3.0 * (not yes), 3.0 * yes)   # the wrong guess gets the opposite
    d.commit()
    return jsonify(ok=True)


# ---------- moderation ----------

def pending_count():
    return db().execute('select (select count(*) from objects where approved = 0) + '
                        '(select count(*) from questions where approved = 0)').fetchone()[0]


def deny():
    """Returns an error response unless the request carries the admin token."""
    if rate_limited('admin', limit=10, count=False):
        return jsonify(error='slow down'), 429
    token = request.headers.get('Authorization', '').removeprefix('Bearer ').strip()
    if ADMIN_TOKEN and hmac.compare_digest(token.encode(), ADMIN_TOKEN.encode()):
        return None
    rate_limited('admin', limit=10)             # count failed attempts only
    return jsonify(error='forbidden'), 403


@app.get('/api/admin/pending')
def admin_pending():
    if (r := deny()):
        return r
    d = db()
    objects = [dict(x) for x in d.execute('select id, name from objects where approved = 0 order by id')]
    questions = []
    for x in d.execute('select id, text from questions where approved = 0 order by id'):
        cells = d.execute('select o.name, c.yes, c.no from cells c join objects o on o.id = c.o '
                          'where c.q = ? order by o.name', (x['id'],)).fetchall()
        questions.append({'id': x['id'], 'text': x['text'],
                          'answers': [f"{c['name']}: {'yes' if c['yes'] > c['no'] else 'no'}" for c in cells]})
    return jsonify(objects=objects, questions=questions)


@app.get('/api/admin/browse')
def admin_browse():
    """Approved items. For each object: the question where its answer differs most from the other objects'."""
    if (r := deny()):
        return r
    objs, qs, _, _, P = load()
    O = len(objs)
    known = np.abs(P - 0.5) > 1e-9                    # cells that have actual data
    others = (P.sum(axis=0) - P) / (O - 1) if O > 1 else np.full_like(P, 0.5)   # mean of the other objects
    score = np.where(known, np.abs(P - others), -1.0)
    objects = []
    for i, o in enumerate(objs):
        j = int(score[i].argmax()) if len(qs) else -1
        best = None
        if j >= 0 and score[i, j] > 0.05:
            best = {'text': qs[j]['text'], 'p': round(float(P[i, j]), 2), 'others': round(float(others[i, j]), 2)}
        objects.append({'id': o['id'], 'name': o['name'], 'best': best})
    questions = [{'id': q['id'], 'text': q['text'],
                  'yes': int((P[:, j] > 0.5 + 1e-9).sum()), 'no': int((P[:, j] < 0.5 - 1e-9).sum()),
                  'unknown': int((~known[:, j]).sum())} for j, q in enumerate(qs)]
    return jsonify(objects=objects, questions=questions)


@app.post('/api/admin/<action>')
def admin_decide(action):
    if (r := deny()):
        return r
    b = body()
    if action not in ('approve', 'reject', 'delete') or b.get('kind') not in ('object', 'question'):
        raise ValueError
    table, col = ('objects', 'o') if b['kind'] == 'object' else ('questions', 'q')
    i, d = int(b['id']), db()
    if action == 'approve':
        d.execute(f'update {table} set approved = 1 where id = ?', (i,))
    else:
        # 'reject' only removes pending items; 'delete' removes anything, approved or not
        d.execute(f'delete from {table} where id = ?' + (' and approved = 0' if action == 'reject' else ''), (i,))
        d.execute(f'delete from cells where {col} = ? and not exists (select 1 from {table} where id = ?)', (i, i))
    d.commit()
    return jsonify(ok=True, pending=pending_count())


@app.get('/api/health')
def health():
    return jsonify(ok=True)


connect().close()   # create tables on first import

if __name__ == '__main__':
    app.run(port=5000)
