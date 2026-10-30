@echo off
rem TDM browser extension helper: open Edge extensions page + this folder
set "C1=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
set "C2=C:\Program Files\Microsoft\Edge\Application\msedge.exe"
if exist "%C1%" (
  start "" "%C1%" "edge://extensions/"
) else (
  if exist "%C2%" (
    start "" "%C2%" "edge://extensions/"
  ) else (
    start msedge "edge://extensions/"
  )
)
start "" explorer "%~dp0."
echo.
echo Edge extensions page opened. Turn on Developer mode, then "Load unpacked"
echo and select this browser_ext folder.
exit /b 0
