"""共享会话索引和记忆锁，由 FastAPI 启动时初始化。"""
from contextlib import contextmanager
from functools import cache
import os
from pathlib import Path

from app.core.config import PROJECT_ROOT
from app.storage.memory import MemoryStore
from app.storage.research_index import ResearchIndex
from app.storage.sessions import SessionStore


def sessions_directory() -> Path:
    return PROJECT_ROOT / (os.environ.get("SESSIONS_DIR") or "storage/sessions")


@contextmanager
def writer_lease():
    """同一会话目录只允许一个在线后端。操作系统会在进程退出时释放锁。"""
    directory = sessions_directory()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".writer.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("无法独占会话目录，请检查权限及是否已有后端在使用此目录。") from error
        yield


@cache
def get_storage() -> MemoryStore:
    directory = sessions_directory()
    index = ResearchIndex(directory / "research-index.sqlite3")
    sessions = SessionStore(directory, index=index)
    if index.needs_rebuild():  # 首次启用或表结构升级：从 JSONL 重建，JSONL 是事实来源
        index.rebuild(sessions)
    return MemoryStore(sessions)


def close_storage():
    """关闭 SQLite 索引连接再清掉缓存（Windows 上连接未关时数据库文件无法删除或移动）。"""
    if get_storage.cache_info().currsize:
        get_storage().sessions.index.close()
    get_storage.cache_clear()
