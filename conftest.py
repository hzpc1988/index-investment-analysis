# -*- coding: utf-8 -*-
"""pytest 基座：每次会话使用仓库外独立临时目录，结束强制回收。

DSH/Windows 沙箱里默认临时基目录有时不可写；这里统一改用系统临时区下一个
每次会话独立的目录（可用 ``IIA_PYTEST_TMP_ROOT`` 覆盖基目录），不再在仓库
根创建共享的 ``.pytest_tmp`` / ``.test_tmp``。会话正常或失败结束都会强制
删除本次会话目录；进程被强杀时，下一次 pytest 启动会先回收带
``iia-pytest-`` 前缀、属主进程已退出的旧会话目录（不碰活动会话）。

只改测试基座，不改任何生产代码路径。
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import stat
import sys
import tempfile
import time

# M-17/M-20：测试进程本身及所有未显式指定 env 的子进程默认走 UTF-8。
# 只改本 pytest 进程的环境（子进程继承），session 结束后恢复原值，
# 不会写回用户 shell，也不影响显式传 PYTHONIOENCODING/PYTHONUTF8 的编码回归用例。
_UTF8_ENV_KEYS = ("PYTHONUTF8", "PYTHONIOENCODING")
_ORIGINAL_UTF8_ENV = {k: os.environ.get(k) for k in _UTF8_ENV_KEYS}
os.environ["PYTHONUTF8"] = "1"
os.environ["PYTHONIOENCODING"] = "utf-8"

import pytest as _pytest  # noqa: E402


_REPO_ROOT = pathlib.Path(__file__).resolve().parent
_SESSION_PREFIX = "iia-pytest-"
_TMP_ROOT_ENV = "IIA_PYTEST_TMP_ROOT"
_SESSION_NAME_RE = re.compile(
    r"^" + re.escape(_SESSION_PREFIX) + r"(\d+)-(\d+)$")
# 仅用于不符合本测试会话命名、但带本前缀的旧目录；超过该时长才回收。
_MALFORMED_STALE_SECONDS = 3600
_ORIGINAL_TEMPDIR = tempfile.tempdir
_SESSION_DIR: pathlib.Path | None = None
_PROBE_LOG_ORIGINAL = None


def _report(message: str) -> None:
    print(f"[conftest] {message}", file=sys.stderr, flush=True)


def _pid_alive(pid: int) -> bool:
    """判断 PID 是否仍存活；Windows 上绝不能用 os.kill(pid, 0)（会终止进程）。"""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            # ERROR_ACCESS_DENIED：进程存在但无权查询，保守当作活动。
            return ctypes.get_last_error() == 5
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _rmtree_onerror(func, path, _exc) -> None:
    """Windows 只读文件/目录先补写权限再重试；重试失败继续向上抛。"""
    try:
        mode = os.stat(path, follow_symlinks=False).st_mode
        os.chmod(path, mode | stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    func(path)


def _force_rmtree(path: pathlib.Path) -> None:
    """强制删除测试临时树；只读文件先补写权限，重试后仍失败则抛异常。"""
    path = pathlib.Path(path)
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not path.is_dir():
        try:
            path.unlink()
        except PermissionError:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            path.unlink()
        return
    last_exc: BaseException | None = None
    for attempt in range(5):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_rmtree_onerror)
            else:  # pragma: no cover - Python < 3.12 fallback
                shutil.rmtree(path, onerror=_rmtree_onerror)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_exc = exc
            if attempt < 4:
                time.sleep(0.2 * (attempt + 1))
    if path.exists() or path.is_symlink():
        raise RuntimeError(
            f"无法删除测试临时路径 {path}: {last_exc}") from last_exc


# 公开别名：夹具与用例经这里清理测试临时目录；失败抛出，绝不静默忽略。
# 直接绑定函数对象，避免测试临时替换 ``_force_rmtree``（如生命周期回归）时
# 误伤 tmp_path 夹具自身的收尾清理。Windows 只读文件由它补写权限后重试。
force_rmtree = _force_rmtree


def _resolve_base_root() -> pathlib.Path:
    """会话临时目录的基目录：默认系统临时区，环境变量可覆盖。"""
    raw = os.environ.get(_TMP_ROOT_ENV, "")
    root = (pathlib.Path(raw).expanduser() if raw
            else pathlib.Path(tempfile.gettempdir()))
    root = root.resolve()
    if root == _REPO_ROOT or _REPO_ROOT in root.parents:
        raise RuntimeError(
            f"{_TMP_ROOT_ENV}={root} 位于仓库内部；测试临时基目录必须在仓库外")
    return root


def _cleanup_stale_sessions(base: pathlib.Path) -> list[str]:
    """回收 base 下本测试前缀且属主进程已退出的会话目录。

    只删除本测试前缀的目录；活动会话（PID 仍存活，含当前进程）不碰。
    返回无法删除的目录及原因，调用方必须上报，不能静默忽略。
    """
    failures: list[str] = []
    base = pathlib.Path(base)
    if not base.is_dir():
        return failures
    try:
        entries = list(base.iterdir())
    except OSError as exc:
        return [f"无法枚举 {base}: {exc}"]
    for entry in entries:
        name = entry.name
        if not name.startswith(_SESSION_PREFIX):
            continue
        if entry.is_symlink() or not entry.is_dir():
            continue
        match = _SESSION_NAME_RE.match(name)
        if match is not None:
            pid = int(match.group(1))
            try:
                alive = _pid_alive(pid)
            except Exception as exc:  # noqa: BLE001 - 无法确认存活时保守不删
                failures.append(f"无法判断 {entry} 所属进程 {pid}: {exc}")
                continue
            if alive:
                continue
        else:
            try:
                age = time.time() - entry.stat().st_mtime
            except OSError as exc:
                failures.append(f"无法读取 {entry}: {exc}")
                continue
            if age < _MALFORMED_STALE_SECONDS:
                continue
        try:
            _force_rmtree(entry)
        except Exception as exc:  # noqa: BLE001 - 逐个上报，继续回收其余目录
            failures.append(f"{entry}: {exc}")
    return failures


def _create_session_dir(base: pathlib.Path) -> pathlib.Path:
    base.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    for _ in range(20):
        path = base / f"{_SESSION_PREFIX}{pid}-{time.time_ns()}"
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return path
    raise RuntimeError(f"无法在 {base} 创建独立 pytest 会话临时目录")


def _activate_session_dir() -> pathlib.Path:
    """首次调用创建会话目录；之后只确保目录存在并指向它。"""
    global _SESSION_DIR
    if _SESSION_DIR is not None and _SESSION_DIR.is_dir():
        tempfile.tempdir = str(_SESSION_DIR)
        return _SESSION_DIR
    base = _resolve_base_root()
    for failure in _cleanup_stale_sessions(base):
        _report(f"回收旧测试临时目录失败：{failure}")
    _SESSION_DIR = _create_session_dir(base)
    tempfile.tempdir = str(_SESSION_DIR)
    return _SESSION_DIR


def _clean_repo_pytest_cache() -> None:
    """只清仓库根的 pytest 缓存目录，不触碰其它文件。"""
    cache_dir = _REPO_ROOT / ".pytest_cache"
    if not cache_dir.exists() and not cache_dir.is_symlink():
        return
    try:
        _force_rmtree(cache_dir)
    except Exception as exc:  # noqa: BLE001
        _report(f"清理仓库 .pytest_cache 失败：{exc}")


def pytest_configure(config):  # noqa: D401
    """pytest 启动：清理旧 .pytest_cache，创建本次会话的仓库外临时目录。"""
    _activate_session_dir()
    _clean_repo_pytest_cache()


def pytest_sessionfinish(session, exitstatus):  # noqa: D401
    """pytest 会话正常/失败结束都回收本次会话目录。"""
    global _SESSION_DIR
    if _SESSION_DIR is None:
        return
    session_dir = _SESSION_DIR
    try:
        _force_rmtree(session_dir)
    except Exception as exc:  # noqa: BLE001 - 明确报告并让本轮失败
        _report(f"清理本次测试会话目录失败：{exc}")
        if getattr(session, "exitstatus", 0) == 0:
            session.exitstatus = _pytest.ExitCode.INTERNAL_ERROR
    else:
        if _SESSION_DIR == session_dir:
            _SESSION_DIR = None


def pytest_unconfigure(config):  # noqa: D401
    """兜底回收（含 configure 阶段失败）并恢复进程环境。"""
    global _SESSION_DIR
    session_dir = _SESSION_DIR
    if session_dir is not None:
        try:
            _force_rmtree(session_dir)
        except Exception as exc:  # noqa: BLE001
            _report(f"清理测试会话目录失败：{exc}")
        else:
            _SESSION_DIR = None
    _clean_repo_pytest_cache()
    tempfile.tempdir = _ORIGINAL_TEMPDIR
    for key, value in _ORIGINAL_UTF8_ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@_pytest.fixture(autouse=True)
def _ensure_pytest_tmp():
    """每个用例前确保会话目录存在且 tempfile 指向它。

    有些用例会运行真实的仓库入口，甚至删除临时内容；会话目录由 conftest
    托管在仓库外，这里只恢复当前会话目录，不干预产品清理行为。
    """
    _activate_session_dir()
    yield


@_pytest.fixture(scope="session", autouse=True)
def _isolate_real_probe_log():
    """M-19：整轮 pytest 把探活日志重定向到会话临时目录，绝不写真实 HOME。

    `token_pool.mark_dead()` / `record_success()` 会经 `subscription_probe.record`
    追加 `~/.lixinger_probe.jsonl`。只在 test_stats 里逐个用例隔离不够——
    test_platform 的 record_success smoke、直接 runner 以及任意新用例都可能触发。
    这里在会话级统一改模块路径，会话结束恢复原值（不写回用户环境/文件）。
    """
    global _PROBE_LOG_ORIGINAL
    try:
        import subscription_probe as _sp
    except Exception:  # noqa: BLE001
        _sp = None
    if _sp is not None:
        _PROBE_LOG_ORIGINAL = _sp.PROBE_LOG
        probe = _activate_session_dir() / "isolated_probe" / ".lixinger_probe.jsonl"
        probe.parent.mkdir(parents=True, exist_ok=True)
        _sp.PROBE_LOG = probe
    yield
    if _sp is not None and _PROBE_LOG_ORIGINAL is not None:
        _sp.PROBE_LOG = _PROBE_LOG_ORIGINAL
