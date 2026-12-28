"""Restore only into a new directory. Never overwrite, run, or auto-dispatch saved work."""
import argparse,sqlite3,contextlib,sys
from pathlib import Path
from core import Store, Fault, now
def restore(source,destination):
    source=Path(source).resolve(strict=True);destination=Path(destination).resolve()
    if not source.is_file():raise ValueError('请选择本应用的SQLite备份文件')
    if destination.exists():raise ValueError('目标目录必须不存在；禁止覆盖已有数据')
    # Validate before creating anything; use read-only source connection.
    with contextlib.closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src:
        if src.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('源备份不完整')
        tables={r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'agents','tasks','events','workspace_meta'}<=tables:raise ValueError('不是兼容的公开版备份')
        destination.mkdir(parents=False,exist_ok=False);target=destination/'workbench.sqlite3'
        with contextlib.closing(sqlite3.connect(target)) as db:src.backup(db)
    s=Store(target)
    try:
        with s.tx() as db:
            db.execute('UPDATE agents SET token_hash=NULL,last_seen=NULL')
            tasks=db.execute("SELECT * FROM tasks WHERE state IN ('approval','queued','claimed','working')").fetchall()
            for t in tasks:
                s.update(db,t,{'state':'blocked','approved':0,'lease_hash':None,'lease_until':None,'reason':'从备份恢复，外部执行结果未知；需人工复核再调度'})
                s.event(db,'restore_hold',t['id'],actor='recovery')
            s.event(db,'restored',actor='recovery',detail='新目录恢复，旧成员令牌撤销，未完成任务停止调度')
        return target
    finally:s.close()
if __name__=='__main__':
    p=argparse.ArgumentParser(description='在新文件夹恢复本地数据库，永不覆盖现有数据库');p.add_argument('source',type=Path);p.add_argument('destination',type=Path);a=p.parse_args()
    try:print(restore(a.source,a.destination))
    except (ValueError,OSError,sqlite3.Error,Fault) as e:print(str(e),file=sys.stderr);sys.exit(1)
