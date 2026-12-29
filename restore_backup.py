"""Restore only into a new directory. Never overwrite, run, or auto-dispatch saved work."""
import argparse,sqlite3,contextlib,sys,os,tempfile
from pathlib import Path
from core import Store, Fault, write_checked_copy, publish_file
def restore(source,destination):
    source=Path(source).resolve(strict=True);destination=Path(destination).absolute()
    if not source.is_file():raise ValueError('请选择本应用的SQLite备份文件')
    if destination.exists():raise ValueError('目标目录必须不存在；禁止覆盖已有数据')
    if destination.is_symlink():raise ValueError('目标目录不能是符号链接')
    target = destination / 'workbench.sqlite3'
    # Never place live credentials or a dispatchable queue in the destination.
    with contextlib.closing(sqlite3.connect(':memory:', isolation_level=None)) as db:
        with contextlib.closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src:
            src.backup(db)
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('源备份不完整')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'agents','tasks','events','workspace_meta'} <= tables:
            raise ValueError('不是兼容的公开版备份')
        db.row_factory = sqlite3.Row
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE agents SET token_hash=NULL,last_seen=NULL')
            tasks = db.execute("SELECT * FROM tasks WHERE state IN ('approval','queued','claimed','working')").fetchall()
            for task in tasks:
                Store.update(db, task, {'state':'blocked','approved':0,'lease_hash':None,
                                        'lease_until':None,'reason':'从备份恢复，外部执行结果未知；需人工复核再调度'})
                Store.event(db, 'restore_hold', task['id'], actor='recovery')
            Store.event(db, 'restored', actor='recovery', detail='新目录恢复，旧成员令牌撤销，未完成任务停止调度')
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.restore-') as stage:
            ready = Path(stage) / 'ready'
            ready.mkdir()
            pending = ready / target.name
            write_checked_copy(db, pending)
            if os.name == 'nt':
                # On Windows rename is atomic and never replaces a destination.
                os.rename(ready, destination)
            else:
                destination.mkdir(exist_ok=False)
                publish_file(pending, target)
    return target
if __name__=='__main__':
    p=argparse.ArgumentParser(description='在新文件夹恢复本地数据库，永不覆盖现有数据库');p.add_argument('source',type=Path);p.add_argument('destination',type=Path);a=p.parse_args()
    try:print(restore(a.source,a.destination))
    except (ValueError,OSError,sqlite3.Error,Fault) as e:print(str(e),file=sys.stderr);sys.exit(1)
