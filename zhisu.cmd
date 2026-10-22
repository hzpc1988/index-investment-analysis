@echo off
rem zhisu.cmd —— Windows 下的备用入口（v78 新增）。
rem
rem 用法：  zhisu 沪深300
rem         zhisu --sync      （不依赖 git：调用 remote_sync.py）
rem
rem 首选入口仍然是「直接敲指数词」；那需要 POSIX shell 的 command_not_found
rem 钩子，Windows 没有等价机制，所以 Windows 用户用本文件（放到 PATH 里即可）。
setlocal
set "BASE=%~dp0"
if /I "%~1"=="--sync" (
    python "%BASE%remote_sync.py" pull
    exit /b %ERRORLEVEL%
)
python "%BASE%analyze.py" %*
exit /b %ERRORLEVEL%
