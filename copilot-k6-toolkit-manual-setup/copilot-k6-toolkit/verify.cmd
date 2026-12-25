@echo off
setlocal
set "TOOL=%USERPROFILE%\.copilot\k6-toolkit"
set "VENV=%TOOL%\.venv\Scripts\python.exe"
echo ============================================================
echo  Copilot k6 Toolkit - verification
echo ============================================================
echo.
if not exist "%TOOL%\server\server.py" (
  echo [FAIL] MCP server files not found at %TOOL%\server
  goto failed
)
echo [OK] MCP server files found
if not exist "%VENV%" (
  echo [FAIL] Toolkit Python environment not found. Run setup.cmd or see MANUAL_INSTALL.md.
  goto failed
)
"%VENV%" -c "import mcp; print('[OK] Python MCP dependency imports successfully')"
if errorlevel 1 goto failed
if exist "%TOOL%\server\config\allowed_hosts.txt" (echo [OK] Host allowlist exists) else (echo [WARN] Host allowlist missing)
where k6 >nul 2>nul
if errorlevel 1 (echo [WARN] k6 not found on PATH - MCP generation can work, but local run/validate tools need k6) else (k6 version)
echo.
echo [OK] Basic verification completed. Start the MCP server from VS Code to verify registration.
goto end
:failed
echo.
echo Verification found an issue. Read TROUBLESHOOTING.md.
set "RC=1"
goto finish
:end
set "RC=0"
:finish
pause
exit /b %RC%
