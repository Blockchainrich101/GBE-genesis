@echo off
rem Stages the 3-pane demo. Seeds the file, then opens one Windows Terminal window. Runs NO write.
set PY=C:\Python311\python.exe
set D=%~dp0
"%PY%" "%D%demo_writer.py" init
start "" wt.exe -w new -M --title "LEFT: Writer A (stale claim)" --suppressApplicationTitle "%PY%" "%D%demo_writer.py" A ; split-pane -V -s 0.6667 --title "MIDDLE: Writer B (clean write)" --suppressApplicationTitle "%PY%" "%D%demo_writer.py" B ; split-pane -V -s 0.5 --title "RIGHT: lock log tail" --suppressApplicationTitle powershell.exe -NoLogo -NoExit -ExecutionPolicy Bypass -File "%D%tail.ps1"
