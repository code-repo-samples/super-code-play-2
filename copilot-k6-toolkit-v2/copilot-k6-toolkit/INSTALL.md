# Installation Guide - Copilot k6 Toolkit (Windows 11)

Time needed: about 15 minutes. You install once; it then works in every VS Code workspace.

---

## Step 1 - Check prerequisites

Open **PowerShell** and run each line.

| Check | Command | Expected | If missing |
|---|---|---|---|
| Python 3.10+ | `py --version` | `Python 3.10` or higher | Install from python.org; tick **Add to PATH**; reopen PowerShell |
| k6 | `k6 version` | a version number | `choco install k6` or download from k6.io |
| VS Code | open it, Help > About | recent version | Update VS Code |
| Copilot | Copilot Chat icon visible | signed in | Ask IT for a Copilot licence |

Your organisation must allow **Agent mode** and **MCP servers** for Copilot. If the MCP option never appears later, ask your admin to enable it.

Optional (only if you need them): `gh` CLI for GitHub run downloads, `gcloud` for Spanner / Cloud Run.

---

## Step 2 - Unpack

1. Unzip `copilot-k6-toolkit.zip` to a simple path, for example `C:\temp\copilot-k6-toolkit`.
2. Open PowerShell in that folder (File Explorer > address bar > type `powershell` > Enter).

---

## Step 3 - Install (Option A: installer, recommended)

1. Preview, nothing is changed:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -WhatIf
```

2. Install:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

   Add `-WithGcp` at the end if you want the Spanner tool.

3. Verify:

```powershell
powershell -ExecutionPolicy Bypass -File .\verify.ps1
```

You should see `MCP server imports OK` and `OK` at the end.

What it did: copied instructions and 16 skills to `%USERPROFILE%\.copilot`, copied the tool server to `%USERPROFILE%\.copilot\k6-toolkit`, created its own Python environment, and registered the server in VS Code (only if you had no `mcp.json` yet).

### If MCP is not allowed on the laptop

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -NoMcp
```

Needs only Python 3.10+ and k6; nothing is downloaded from pypi and `mcp.json` is not touched. Skip the MCP parts of Step 5. If scripts are blocked too, copy `content\instructions` and `content\skills` to `%USERPROFILE%\.copilot`, and `server` to `%USERPROFILE%\.copilot\k6-toolkit\server`, by hand. Without Python, copying `content` alone still works (model-written scripts from `native-template.js`).

### Option B: manual, no scripts

1. Copy `content\instructions` to `%USERPROFILE%\.copilot\instructions` and `content\skills` to `%USERPROFILE%\.copilot\skills`.
2. Copy the `server` folder to `C:\k6-toolkit\server`.
3. In PowerShell:

```powershell
py -3 -m venv C:\k6-toolkit\.venv
C:\k6-toolkit\.venv\Scripts\python.exe -m pip install -r C:\k6-toolkit\server\requirements.txt
```

4. Add to your VS Code `mcp.json` (Command Palette > **MCP: Open User Configuration**):

```json
{
  "servers": {
    "k6-toolkit": {
      "type": "stdio",
      "command": "C:\\k6-toolkit\\.venv\\Scripts\\python.exe",
      "args": ["C:\\k6-toolkit\\server\\server.py"],
      "env": { "K6_WORKDIR": "C:\\k6-workspace" }
    }
  }
}
```

---

## Step 4 - Configure (two files)

Folder: `%USERPROFILE%\.copilot\k6-toolkit\server\config\` (Option B: `C:\k6-toolkit\server\config\`).

1. **`allowed_hosts.txt`** - one dev/QA host pattern per line, for example `*.qa.example.com`. An empty file refuses every k6 run (this is on purpose).
2. **`standard.json`** - check these against your repo:
   - `framework_import`, `profiles_import`, `sla_fallback` (relative paths; depth depends on your folder layout)
   - `profiles` (the numbers were read from a photo - verify them)
   - `action_name_template`, `default_profile`

---

## Step 5 - Start

1. **Restart VS Code** completely.
2. Command Palette (Ctrl+Shift+P) > **MCP: List Servers** > `k6-toolkit` > **Start Server**.
3. Open Copilot Chat and switch to **Agent** mode.
4. Open the tools picker and make sure the `k6-toolkit` tools are ticked.

If slash commands (`/create-k6-script` ...) do not appear, add to VS Code **User settings (JSON)** and restart:

```json
"chat.instructionsFilesLocations": { "~/.copilot/instructions": true },
"chat.agentSkillsLocations": { "~/.copilot/skills": true }
```

---

## Step 6 - Test it works

In Agent mode, type:

```
/create-k6-script
curl https://your-qa-host.example.com/api/health
domain: test, service: health
```

Expected: a script is written to `%USERPROFILE%\k6-workspace\script.js`, reviewed, and you get the env vars and SLA entries needed.

Then try: `/review-k6-script script.js`

---

## Everyday use

| Command | Use |
|---|---|
| `/create-k6-script` | prose / curl / URL / HAR / Postman to script |
| `/review-k6-script` | scored review |
| `/fix-k6` | auto-heal and diagnose |
| `/create-k6-report` | markdown report from a run |
| `/analyze-logs`, `/analyze-performance` | compact analysis |
| `/handoff` | summary for a fresh chat |

Generated files are in `%USERPROFILE%\k6-workspace` - copy what you want into your repo yourself.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "running scripts is disabled" | Use the `-ExecutionPolicy Bypass` command exactly as shown |
| `py` not found | Reinstall Python with **Add to PATH**; reopen PowerShell |
| pip cannot download | Proxy/firewall: ask IT to allow pypi.org |
| Server will not start | Run `verify.ps1`; check `mcp` is below version 2 (the requirements pin this) |
| MCP tools missing | Start `k6-toolkit` from MCP: List Servers; tick tools in the picker |
| Already had an `mcp.json` | Installer did not edit it; copy the entry from `%USERPROFILE%\.copilot\k6-toolkit\mcp-snippet.json` |
| "k6 not found" | Install k6, restart VS Code |
| Run refused | Host missing from `allowed_hosts.txt` |
| Import errors in generated scripts | Fix the three paths in `standard.json` |

## Update / uninstall

- Update: unzip the new version and run `install.ps1` again. Changed files are backed up; your config files are kept (new defaults arrive as `*.new`).
- Uninstall: `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall`

## Note

The installer was run under PowerShell 7 on Linux, not on Windows. If a step fails, copy the exact error message and send it for a fix.
