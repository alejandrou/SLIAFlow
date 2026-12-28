@echo off
rem Opens the UC1 window (SLIA-058). Prototype software, not clinically validated.
rem It waits for a cube from IUMA's app: Load HS Cube, then Send Capture.
rem Without the app: uc1_start -StandIn         (the stand-in sends a recorded capture)
rem                  uc1_start -Cube <header>  (the stand-in sends this capture)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\development\run-separated-session.ps1" -Start uc1 %*
exit /b %errorlevel%
