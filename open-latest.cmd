@echo off
if exist "%~dp0output\latest.html" (
  start "" "%~dp0output\latest.html"
) else (
  echo No daily report yet. Run run-now.cmd first.
  pause
)
