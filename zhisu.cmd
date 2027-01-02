@echo off
rem zhisu.cmd —— Windows 下的备用入口（v78 新增）。
rem
rem 用法：  zhisu 沪深300
rem
rem DSH 对话里直接说指数名即可；终端分析用本文件或 ./zhisu，不依赖 shell 钩子。
rem Windows 用户把本文件所在目录放到 PATH 后即可使用 zhisu 命令。
setlocal
set "BASE=%~dp0"
python "%BASE%analyze.py" %*
exit /b %ERRORLEVEL%
