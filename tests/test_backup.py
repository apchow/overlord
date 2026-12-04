import sqlite3

import backup


def test_backup_copies_and_prunes(tmp_path):
    db = tmp_path / "x.db"
    with sqlite3.connect(db) as c:
        c.execute("create table t(a)")
        c.execute("insert into t values (1)")
    for _ in range(4):
        out = backup.backup(db, tmp_path / "b", keep=2)
    assert len(list((tmp_path / "b").glob("*.sqlite"))) == 2
    assert sqlite3.connect(out).execute("select a from t").fetchone() == (1,)
