# VisionFlow Automator bridge for DeepSeek Harness

This bundle connects DeepSeek Harness (DSH) to a **running** VisionFlow
Automator instance on the same Windows machine.

## Requirements

- DSH 0.3.0-rc.2 or compatible 0.3.x (declared in `engines.dsh`).
- VisionFlow Automator started first. The GUI owns the project, templates and
  recording session and starts a current-user local named-pipe bridge.
- Source checkout at `C:/Users/baconing/Desktop/VisionFlow_Automator` and
  Python at the path in `cordis.patch.yml`. If the project moves, update the
  two absolute paths in `cordis.patch.yml` before installing.

## What it adds

- MCP server `visionflow`, exposing whitelisted `vf_*` tools:
  project state, window enumeration, recording (start/stop/read/action images,
  template extraction/recognition test), fallback action hints, step preview
  and atomic commit, and script run/status/stop.
- Blueprint editing tools `vf_get_blueprint`, `vf_preview_blueprint` and
  `vf_commit_blueprint` expose node graphs with `condition` true/false
  branches, finite `loop` body/exit branches, switch/event outputs, detour and
  timeout jumps. Edits are validated (missing templates, non-positive loop
  counts, bad targets, missing branches warnings) and committed atomically
  with revision and idempotency checks.
- Run control includes `vf_pause_script`, `vf_resume_script` and
  `vf_run_script` breakpoints. `vf_get_scene` captures the current target
  window plus failed/current step, execution states and a bounded log tail for
  DSH analysis.
- Preset lifecycle tools cover select/create/rename/duplicate/delete and
  template listing. Scoped game input (`vf_click`, `vf_drag`, `vf_key`,
  `vf_move_mouse`) accepts only an explicit visible window and window-local
  coordinates; `vf_repair_context` returns screenshot + failure + blueprint
  for a DSH-authored repair draft.
- `vf_wait_run` waits for completion/failure and, for DSH-owned runs,
  suppresses blocking completion dialogs. On failure it captures the scene
  immediately for `vf_repair_context`, supporting a closed
  run → wait → analyze → preview → confirm → repair → rerun loop.
- The `visionflow-script-builder` skill with operating rules for recording,
  template selection, confirmation, commit and replay.
- A local filesystem skill provider (custom root only) for that skill.

It does **not** launch another VisionFlow GUI, rewrite `saved_*.json`, expose
arbitrary commands/files, or implement a chat UI/desktop controller.

## Install

In DSH: **Plugins** → **Add plugin** → choose this directory
(`C:\Users\baconing\Desktop\VisionFlow_Automator\dsh_plugin\visionflow`).

Or use the DSH plugin manager (`install_bundle`) with this absolute directory.
Enable the two inserted rows if your profile requires it, start VisionFlow,
then open a **new** DSH session so the new tool/skill catalog is loaded.

## Uninstall / disable

Disable or remove the `@local/visionflow-dsh` bundle in DSH's Plugins UI.
The equivalent plugin-manager action is `remove_bundle` with target
`@local/visionflow-dsh`; to disable only the MCP tools use `set_plugin` on
`include:visionflow-mcp` with `enabled: false`.
No VisionFlow user data is changed. VisionFlow's local bridge stops when the
GUI exits; a stale endpoint file is ignored/overwritten on the next start.

## Verified scope and limitations

- The MCP adapter is stdio-only and reads the current user's temp endpoint
  file; it never accepts a remote URL.
- Recording uses the existing global low-level hook recorder and stops with
  **F9** or `vf_stop_recording`.
- Only the tools declared by the MCP server are exposed; arbitrary files and
  commands are refused.
- A template is stored in the VisionFlow template library only on confirmed
  `vf_commit_steps`; preview keeps it in memory.
- Coordinate clicks and key combinations are marked as risks/pending and are
  never guessed when a template/key cannot be identified.

Verified on 2026-12-16 against DSH `0.3.0-rc.2` with real VisionFlow 0.6.0:

- `vf_ping` answered from the real DSH session; the skill provider exposed
  `visionflow-script-builder`.
- A real recording session captured clicks, a drag and an Enter key with
  window-local coordinates and before/after frames.
- Offline tests gave `0.36` (miss) / `1.0` (hit) for a counter-button template
  and `0.43` (miss) / `1.0` (hit) for a close-button template.
- A new preset was previewed, committed through the running GUI, and replayed
  on a reset target; the counter changed from 0 to exactly 1. An ignored blank
  click, drag and Enter did not become steps.
- Preview cancellation, stale revisions, duplicate `request_id`, save-failure
  rollback and more than 80 steps of pagination are covered by tests.
- The before frame is taken from the cache `pre_click_seconds` earlier; for
  fast-changing UI use a small value and/or inspect `after`.

Not verified in this run: whole-DSH-desktop restart, target-window zoom/DPI
changes, and visual inspection of the plugin-manager card. See
`docs/DSH_VisionFlow_实现与验证记录.md` in the project for the full log,
including the test-instance/data-isolation notes.
