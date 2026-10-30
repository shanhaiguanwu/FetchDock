@echo off
rem TDM browser extension helper: open Chrome extensions page + this folder
set "C1=C:\Program Files\Google\Chrome\Application\chrome.exe"
set "C2=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
if exist "%C1%" (
  start "" "%C1%" "chrome://extensions/"
) else (
  if exist "%C2%" (
    start "" "%C2%" "chrome://extensions/"
  ) else (
    start chrome "chrome://extensions/"
  )
)
start "" explorer "%~dp0."
echo.
echo Chrome extensions page opened. Enable Developer mode, then "Load unpacked"
echo and select this browser_ext folder.
exit /b 0
