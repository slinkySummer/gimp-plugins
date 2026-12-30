@echo off
py -3.12 "%~dp0\windows specific plugin scripts\install_win.py" 2>nul || python "%~dp0\windows specific plugin scripts\install_win.py"