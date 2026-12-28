"""Hold an OS-owned lock while the desktop server owns a workspace."""
import os
from pathlib import Path

class WorkspaceBusy(RuntimeError): pass

class WorkspaceLock:
    def __init__(self, folder):
        path=Path(folder).resolve()
        path.mkdir(parents=True,exist_ok=True)
        self.file=(path/'workbench.lock').open('a+b')
        try:
            if os.name=='nt':
                import msvcrt
                if self.file.seek(0,2)==0:self.file.write(b'0');self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as e:
            self.file.close()
            raise WorkspaceBusy('该工作空间已运行；请关闭已有实例或选择独立目录。') from e
    def close(self):
        # Closing the descriptor releases the lock even after a crash.
        self.file.close()
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
