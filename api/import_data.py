"""Bulk-import objects, questions and answers.   Usage:  python import_data.py data.txt [--dry]

File format:
    QUESTIONS
    1|Is it alive?
    2|Can you eat it?
    OBJECTS
    Cat|1,7,12~
    Pizza|2,15

Each object lists the question numbers whose answer is YES; a trailing ~ means "usually yes".
Every question not listed counts as NO. Blank lines, ``` fences, # comments and repeated
QUESTIONS/OBJECTS headers are ignored, so several pasted batches can sit in one file.
Existing objects and questions (matched by name, case-insensitive) are reused and existing
answers are never overwritten. Bad lines are skipped and reported.
"""
import re
import sys

from app import connect

K = 6                                    # pseudo-observations per seeded cell
CODES = {'Y': (K, 0), 'y': (0.75 * K, 0.25 * K), 'N': (0, K)}

if len(sys.argv) < 2:
    sys.exit(__doc__)

section, questions, pending, bad = None, {}, [], []
for lineno, line in enumerate(open(sys.argv[1], encoding='utf-8-sig'), start=1):
    line = line.strip()
    if not line or line.startswith(('```', '#')):
        continue
    if line.upper() in ('QUESTIONS', 'OBJECTS'):
        section = line.upper(); continue
    left, bar, right = line.partition('|')
    if not bar or section is None:
        bad.append((lineno, 'expected "something|something"')); continue
    if section == 'QUESTIONS':
        text = ' '.join(right.split())
        if not left.strip().isdigit() or not text or len(text) > 200:
            bad.append((lineno, 'bad question line')); continue
        questions[int(left)] = text
    else:
        pending.append((lineno, ' '.join(left.split()), right))

texts = [t.lower() for t in questions.values()]
if not questions or len(set(texts)) != len(texts):
    sys.exit('Need a QUESTIONS section with distinct questions.')

db = connect()
count = lambda table: db.execute(f'select count(*) from {table}').fetchone()[0]
before = [count(t) for t in ('objects', 'questions', 'cells')]


def ensure(table, column, value):
    db.execute(f'insert or ignore into {table}({column}, approved) values (?, 1)', (value,))
    db.execute(f'update {table} set approved = 1 where {column} = ?', (value,))
    return db.execute(f'select id from {table} where {column} = ?', (value,)).fetchone()['id']


qid = {n: ensure('questions', 'text', t) for n, t in questions.items()}
seen = set()
for lineno, name, right in pending:
    tokens = [t for t in re.split(r'[,\s]+', right.strip()) if t]
    marks = [re.fullmatch(r'(\d+)(~?)', t) for t in tokens]
    if not name or len(name) > 80:
        bad.append((lineno, 'bad object name')); continue
    if any(m is None or int(m.group(1)) not in qid for m in marks):
        bad.append((lineno, f'{name!r}: unknown question number or bad token')); continue
    if name.lower() in seen:
        continue                                       # duplicate row in the file: keep the first
    seen.add(name.lower())
    answers = {int(m.group(1)): ('y' if m.group(2) else 'Y') for m in marks}
    o = ensure('objects', 'name', name)
    db.executemany('insert or ignore into cells(o, q, yes, no) values (?,?,?,?)',
                   [(o, qid[n], *CODES[answers.get(n, 'N')]) for n in qid])

after = [count(t) for t in ('objects', 'questions', 'cells')]
for label, b, a in zip(('objects  ', 'questions', 'cells    '), before, after):
    print(f'{label} {b} -> {a}')
for lineno, why in bad:
    print(f'SKIPPED line {lineno}: {why}')
if '--dry' in sys.argv:
    db.rollback(); print('dry run: nothing saved')
else:
    db.commit(); print('saved')
