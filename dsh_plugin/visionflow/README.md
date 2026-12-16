# VisionFlow Automator bridge for DeepSeek Harness

This bundle connects DeepSeek Harness (DSH) to a **running** VisionFlow
Automator instance on the same Windows machine. It adds the `visionflow`
MCP tool namespace and the `visionflow-script-builder` skill.

Package: `@gewehr_41/visionflow-dsh` · License: MIT

## Requirements

- Windows.
- VisionFlow Automator 0.6.1 or compatible 0.6.x, started first.
- DSH 0.3.0-rc.2 or compatible 0.3.x (declared in `engines.dsh`).
- Python 3.10+ available as `python`, or set `VISIONFLOW_PYTHON` to the
  interpreter path.

The published package ships its own standalone `python/mcp_server.py` and
`skills/` files. A VisionFlow source checkout is therefore **not** required
when the bundle resolves through the DSH profile.

## Install

### From a package or tarball

1. Install the package with the DSH plugin manager using
   `@gewehr_41/visionflow-dsh` (or the local package directory), or unpack the
   release tarball and use **Plugins → Add plugin** to select the extracted
   directory.
2. Start VisionFlow Automator first, then start DSH.
3. Open a **new** DSH session so the `visionflow` tools and
   `visionflow-script-builder` skill are loaded.

The bundle resolves its bundled adapter and skill directory through the DSH
profile directory (from `DSH_PROFILE_DIR` or the profile argument passed to the
DSH host). For a local link or an unusual profile layout, set
`VISIONFLOW_HOME` to the VisionFlow project directory; the bundle then falls
back to:

```text
VISIONFLOW_HOME/mcp_server.py
VISIONFLOW_HOME/dsh_plugin/visionflow/skills
```

If `python` is not on PATH, set `VISIONFLOW_PYTHON` to the Python executable
before starting DSH:

```powershell
[Environment]::SetEnvironmentVariable(
  'VISIONFLOW_PYTHON',
  (Get-Command python).Source,
  'User'
)
```

Restart DSH after changing either environment variable.

### From this repository

In DSH: **Plugins → Add plugin** → choose this directory
(`dsh_plugin/visionflow`). The equivalent plugin-manager action is
`install_bundle` with this absolute directory as the target. Enable the two
inserted rows if the profile requires it, start VisionFlow, then open a new
DSH session.

### Operating guide

Read the full workflow in the project:

[AI 先玩游戏再录制步骤指南](https://github.com/Gewehr-41/VisionFlow_Automator/blob/main/docs/AI先玩游戏再录制步骤指南.md)

It covers exploration, recording, filtering actions, template selection,
explicit confirmation, state branches, failure handling, and replay
acceptance.

## What it adds

- MCP server `visionflow`, exposing whitelisted `vf_*` tools: project state,
  window enumeration, recording, template extraction and recognition tests,
  fallback action hints, step preview/commit, blueprint editing, preset
  lifecycle management, scoped game input, script replay, pause/resume,
  breakpoints, scene capture, and failure-repair contexts.
- The `visionflow-script-builder` skill with recording, template-selection,
  recognition-first, confirmation, commit, replay and repair rules.
- A local filesystem skill provider for that skill.

The bridge does **not** launch another VisionFlow GUI, rewrite `saved_*.json`,
expose arbitrary commands/files, or implement a chat UI/desktop controller.

## Uninstall / disable

Disable or remove the `@gewehr_41/visionflow-dsh` bundle in DSH's Plugins UI.
The equivalent plugin-manager action is `remove_bundle` with target
`@gewehr_41/visionflow-dsh`; to disable only the MCP tools, use `set_plugin` on
`include:visionflow-mcp` with `enabled: false`.

VisionFlow's local bridge stops when the GUI exits; a stale endpoint file is
ignored or overwritten on the next start. No VisionFlow user data is changed.

## Verified scope and limitations

- The MCP adapter is stdio-only and reads the current user's temp endpoint
  file; it never accepts a remote URL.
- Recording uses the existing global low-level hook recorder and stops with
  **F9** or `vf_stop_recording`.
- Only the tools declared by the MCP server are exposed; arbitrary files and
  commands are refused.
- A template is stored in the VisionFlow template library only on confirmed
  `vf_commit_*`; preview keeps it in memory.
- Coordinate clicks and key combinations are marked as risks/pending and are
  never guessed when a template/key cannot be identified.
- Public-release check on 2026-12-16 against DSH 0.3.0-rc.3 with VisionFlow
  0.6.1: installed from the generated `1.0.0` tarball in the desktop profile,
  `vf_ping` answered from the real DSH session, and the skill provider exposed
  `visionflow-script-builder` from the installed package. Earlier
  end-to-end checks against DSH 0.3.0-rc.2 / VisionFlow 0.6.0 covered
  recording, template tests, preview/commit, replay, pause/resume,
  breakpoints, failure context, preset management and scoped input. See
  `docs/DSH_VisionFlow_实现与验证记录.md` for the full log.

Not verified in the public-release check: a clean machine with a fresh DSH
profile and no local checkout, moving the installation to another drive, and
target-window DPI/zoom changes.
