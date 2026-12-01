"""One-off import of the old Flask app's database.  Usage: python seed.py old_21questions.db

Old weights near 0.5 were just "unknown", so they are skipped. Other weights become
pseudo-counts (K observations) so new games can still move them.
"""
import sqlite3
import sys

from app import connect

K = 6
old = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
db = connect()
for i, name in old.execute('select id, name from game_object'):
    db.execute('insert or ignore into objects(id, name, approved) values (?,?,1)', (i, name.strip()))
for i, t in old.execute('select id, text from question'):
    db.execute('insert or ignore into questions(id, text, approved) values (?,?,1)', (i, t.strip()))
for o, q, w in old.execute('select object_id, question_id, value from weight'):
    if abs(w - 0.5) > 0.05:
        db.execute('insert or replace into cells values (?,?,?,?)', (o, q, w * K, (1 - w) * K))
db.commit()
print(db.execute('select count(*) from objects').fetchone()[0], 'objects,',
      db.execute('select count(*) from questions').fetchone()[0], 'questions,',
      db.execute('select count(*) from cells').fetchone()[0], 'known cells')
