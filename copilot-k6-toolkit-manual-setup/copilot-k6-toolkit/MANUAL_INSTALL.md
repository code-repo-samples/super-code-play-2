# Manual Windows setup (no PowerShell)

This is the supported setup path for managed Windows laptops where `.ps1` files are blocked. It does **not** require administrator rights, but your organization's policies must permit Python, local files, VS Code MCP servers, and package installation. If Python/package installation is also blocked, ask IT to provision the environment or use the standalone k6 script workflow in `NATIVE_K6_ONLY.md`.

## Fast path: CMD setup

1. Extract the ZIP to a normal user-writable folder, e.g. `C:\Users\<you>\Downloads\copilot-k6-toolkit`.
2. Double-click `setup.cmd` (or open Command Prompt in that folder and run `setup.cmd`).
3. The command copies skills and instructions to `%USERPROFILE%\.copilot`, copies the MCP server to `%USERPROFILE%\.copilot\k6-toolkit`, creates a Python virtual environment, and installs `server\requirements.txt`.
4. It writes an MCP configuration snippet to `%USERPROFILE%\.copilot\k6-toolkit\mcp-snippet.json`.
5. Follow the VS Code configuration steps below, then run `verify.cmd`.

The setup helper preserves existing `server\config\standard.json` and `allowed_hosts.txt` files. It does not modify an existing MCP configuration automatically.

## VS Code user settings

Open VS Code → `Ctrl+Shift+P` → **Preferences: Open User Settings (JSON)**. Merge these keys into your existing settings object; do not replace the whole file:

```json
{
  "chat.instructionsFilesLocations": {
    "~/.copilot/instructions": true
  },
  "chat.agentSkillsLocations": {
    "~/.copilot/skills": true
  }
}
```

If those keys already exist, add the path to the existing object rather than creating duplicate JSON keys. Setting names/availability can vary with VS Code and Copilot versions and organizational policy.

## Register the MCP server

The setup helper creates `%USERPROFILE%\.copilot\k6-toolkit\mcp-snippet.json`. Open it and copy its `k6-toolkit` entry into your existing MCP configuration's `servers` object.

For VS Code user-level MCP configuration, open `Ctrl+Shift+P` → **MCP: Open User Configuration** (if available). Alternatively, create/open `%APPDATA%\Code\User\mcp.json`. Merge the server entry; preserve all other servers and settings. A typical entry looks like this, but use the exact absolute paths in your generated snippet:

```json
{
  "servers": {
    "k6-toolkit": {
      "type": "stdio",
      "command": "C:\\Users\\YOUR_USER\\.copilot\\k6-toolkit\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\Users\\YOUR_USER\\.copilot\\k6-toolkit\\server\\server.py"
      ],
      "env": {
        "K6_WORKDIR": "C:\\Users\\YOUR_USER\\k6-workspace"
      }
    }
  }
}
```

Restart VS Code, open the MCP server list, and start `k6-toolkit`. Use Copilot Chat in Agent mode and confirm the toolkit tools are available. Agent mode/MCP may be disabled by your organization; ask IT if the server cannot be enabled.

## Configure before running tests

- Edit `%USERPROFILE%\.copilot\k6-toolkit\server\config\allowed_hosts.txt`. Add only hosts you are authorized to test. An empty allowlist intentionally refuses managed test execution.
- Review `%USERPROFILE%\.copilot\k6-toolkit\server\config\standard.json` for framework paths, profile settings and naming conventions.
- If your repository has a shared performance framework, follow `FRAMEWORK_COMPATIBILITY.md` and provide its capability manifest. If files are missing, generation should report the gap and use native k6 fallback.
- Install k6 separately if you want the toolkit's `run_k6` and `validate_script` tools. Script generation/review does not require the k6 executable.

## GUI-only copy (if CMD/Python setup is blocked)

You can copy `content\skills` to `%USERPROFILE%\.copilot\skills` and `content\instructions` to `%USERPROFILE%\.copilot\instructions` using File Explorer. Copy `server` to `%USERPROFILE%\.copilot\k6-toolkit\server` as well, but MCP will not run until IT supplies Python 3.10+ and the dependencies from `server\requirements.txt`. Configure VS Code paths as described above. If MCP is prohibited, use `NATIVE_K6_ONLY.md` instead.

## Uninstall

Delete only the toolkit folders/files you added under `%USERPROFILE%\.copilot` and remove the `k6-toolkit` entry from your MCP configuration. Do not delete the entire `.copilot` folder if it contains other tools or personal settings. Keep or remove `%USERPROFILE%\k6-workspace` separately.
