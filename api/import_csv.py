"""Bulk-import a matrix of answers.   Usage:  python import_csv.py data.csv [--dry]

CSV layout: header row = "object" then one question per column.
Every other row = an object name then one code per question:
    Y yes   y usually yes   n usually no   N no   ? (or blank) unknown

Objects and questions are matched by name (case-insensitive) and reused if they exist.
New ones are added as approved. Existing answer cells are never overwritten,
so anything the game has already learned is kept. Bad rows are skipped and reported.
"""
import csv
import sys

from app import connect

K = 6   # pseudo-observations per seeded cell, same scale as seed.py
CODES = {'Y': (K, 0), 'y': (0.75 * K, 0.25 * K), 'n': (0.25 * K, 0.75 * K), 'N': (0, K)}

if len(sys.argv) < 2:
    sys.exit(__doc__)
rows = list(csv.reader(open(sys.argv[1], newline='', encoding='utf-8-sig')))
if not rows or not rows[0] or rows[0][0].strip().lower() != 'object':
    sys.exit('First cell of the header row must be "object".')
texts = [' '.join(t.split()) for t in rows[0][1:]]
if not texts or any(not t or len(t) > 200 for t in texts):
    sys.exit('Header has an empty or over-long question.')
if len({t.lower() for t in texts}) != len(texts):
    sys.exit('Header contains the same question twice.')

db = connect()
count = lambda table: db.execute(f'select count(*) from {table}').fetchone()[0]
n_obj, n_q, n_cells = count('objects'), count('questions'), count('cells')


def ensure(table, column, value):
    db.execute(f'insert or ignore into {table}({column}, approved) values (?, 1)', (value,))
    db.execute(f'update {table} set approved = 1 where {column} = ?', (value,))
    return db.execute(f'select id from {table} where {column} = ?', (value,)).fetchone()['id']


qids = [ensure('questions', 'text', t) for t in texts]
bad = []
for lineno, row in enumerate(rows[1:], start=2):
    if not any(c.strip() for c in row) or row[0].strip().lower() == 'object':
        continue                                    # blank line or a repeated header from a later batch
    name, cells = ' '.join(row[0].split()), [c.strip() for c in row[1:]]
    if not name or len(name) > 80:
        bad.append((lineno, 'bad object name')); continue
    if len(cells) != len(qids):
        bad.append((lineno, f'{name!r}: {len(cells)} answers, expected {len(qids)}')); continue
    if any(c not in CODES and c not in ('?', '') for c in cells):
        bad.append((lineno, f'{name!r}: unknown code {sorted({c for c in cells if c not in CODES and c not in ("?", "")})}')); continue
    o = ensure('objects', 'name', name)
    for q, c in zip(qids, cells):
        if c in CODES:
            db.execute('insert or ignore into cells(o, q, yes, no) values (?,?,?,?)', (o, q, *CODES[c]))

print(f'objects  {n_obj} -> {count("objects")}\nquestions {n_q} -> {count("questions")}\ncells    {n_cells} -> {count("cells")}')
for lineno, why in bad:
    print(f'SKIPPED line {lineno}: {why}')
if '--dry' in sys.argv:
    db.rollback(); print('dry run: nothing saved')
else:
    db.commit(); print('saved')
