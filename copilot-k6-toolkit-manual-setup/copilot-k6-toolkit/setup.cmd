@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo  Copilot k6 Toolkit - setup without PowerShell
echo ============================================================
echo.
where py >nul 2>nul
if not errorlevel 1 (
  py -3 setup_manual.py
  set "RC=%ERRORLEVEL%"
  goto done
)
where python >nul 2>nul
if not errorlevel 1 (
  python setup_manual.py
  set "RC=%ERRORLEVEL%"
  goto done
)
echo Python 3.10+ was not found. No files have been installed.
echo You can still use the standalone JavaScript scripts with an existing k6 installation.
echo For full toolkit setup, ask IT for an approved Python 3.10+ environment, then rerun setup.cmd.
set "RC=2"
:done
echo.
if not "%RC%"=="0" echo Setup finished with status %RC%. Review the messages above.
pause
exit /b %RC%
