@echo off
rem Opens one window with the live view, UC1 and UC2 (SLIA-058). Prototype software, not clinically validated.
rem It waits for a cube from IUMA's app: Load HS Cube, then Send Capture.
rem Without the app: stratum_start -StandIn         (the stand-in sends a recorded capture)
rem                  stratum_start -Cube <header>  (the stand-in sends this capture)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\development\run-separated-session.ps1" -Start stratum %*
exit /b %errorlevel%
