# Dockyard

Ferdium-style workspaces for **real, native Windows app windows**. Add any running window
(Chrome, Slack, Outlook, VS Code, Notepad…) to a workspace; it disappears from the taskbar and
is shown in Dockyard's content area when you click its icon in the sidebar.

Windows 10 and 11 only. Python 3.11+.

## Quick start

Double-click `run.bat`. The first run creates `.venv` and installs the requirements (again
whenever `requirements.txt` changes), then Dockyard starts without a console window.

```bat
run.bat              :: start without a console
run.bat --console    :: keep the console open and show the log
run.bat --debug      :: verbose logging (combine with --console to watch it)
```

## Manual setup

```powershell
cd Dockyard
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Run

```powershell
.venv\Scripts\python main.py           # with a console (log output visible)
.venv\Scripts\pythonw main.py          # without a console
.venv\Scripts\python main.py --debug   # verbose logging
```

Data lives in `%APPDATA%\Dockyard`:

| Path | Content |
| --- | --- |
| `config.json` | workspaces, saved apps, settings, last active workspace/window, crash-recovery session |
| `logs\dockyard.log` | rotating log; every failed Win32 call is logged here |
| `logs\native-crash.log` | Python `faulthandler` output for native crashes |
| `icons\` | cached app icons (shown before an app is re-attached) |

Set `DOCKYARD_HOME` to use a different folder (the tests do this).

## Using it

- **Workspaces** (far-left bar): click to switch, `+` to add, right-click to rename, recolor or delete.
- **Apps** (second bar): click an icon to show that window; hover for its title.
  Right-click: *Rename*, *Move to workspace*, *Reload icon*, *Embed (experimental)*, *Remove (release window)*.
- **`+`** at the bottom opens the window picker (icon, title, process, live DWM preview).
- **⚙** opens settings: re-attach behaviour on startup, clipping of oversized windows,
  *Restart as administrator*, and shortcuts to the config/log folders.
- Greyed-out icons are saved apps without a window (after a restart). Clicking one looks for a
  running window of the same exe (title pattern first), lets you choose if there are several,
  or offers to start the program.

## How it works

**Overlay mode (default).** On add, Dockyard saves the window's `GWL_STYLE`, `GWL_EXSTYLE`, owner,
placement and visibility, hides it, adds `WS_EX_TOOLWINDOW` / removes `WS_EX_APPWINDOW`, makes the
main window its owner (`SetWindowLongPtr(GWLP_HWNDPARENT)`) and strips `WS_CAPTION | WS_THICKFRAME`
(`SWP_FRAMECHANGED`). When shown, it is positioned exactly over the content area. The content area is
a native child window, so its `GetWindowRect` is already in physical pixels (Per-Monitor DPI Aware V2);
invisible DWM borders are compensated. Tracking uses `moveEvent`/`resizeEvent` plus `WM_MOVING`
(the proposed rect) for lag-free dragging, and a delayed re-check after DPI changes.

Because the window is *owned* by Dockyard, Windows keeps it directly above Dockyard in the z-order:
it goes behind other apps together with Dockyard and comes back with it.

**Embed mode (per app, experimental).** Uses `SetParent` to make the window a `WS_CHILD` of the
content area. Many apps misbehave (no redraw, lost keyboard input, shared input queue), so the UI
warns before enabling it and falls back to overlay mode if it fails.

**Lifecycle.** A `SetWinEventHook` listener (destroy/show/hide/minimize/foreground) plus a 1-second
`IsWindow` poll detect windows closed by their app (the icon is removed), apps that hide their own
window (e.g. to the tray) and apps that show themselves (Dockyard switches to them).

**Closing from inside.** The app's own close button (or Alt+F4) closes the app as it would outside
Dockyard. Apps that destroy their window disappear from the sidebar. Apps that keep running in the
background and only minimize or hide on close (Ferdium, chat clients) are given back in that state
(minimized on the taskbar, or in the tray) and removed from the sidebar. The app's minimize button
still minimizes Dockyard. A close is recognised by the cursor sitting on the window's close button
(`WM_NCHITTEST` → `HTCLOSE`, or the top-right corner for apps that draw their own title bar) when
the app minimizes or hides itself.

**Giving windows back.** On normal exit every window gets its original style, exstyle, owner,
position and visibility back, before Dockyard's main window (their owner) is destroyed. The same
restore runs from `atexit`, a `try/finally` around the event loop, `sys.excepthook` (an unhandled
exception is treated as a crash: restore, show a message, exit), the console Ctrl+C/close handler
and `WM_ENDSESSION`. The original state is written to `config.json` *before* a window is touched,
so after a hard crash the next start restores any window whose HWND still belongs to the same process.

## Known limits

- **Administrator windows**: a normal process cannot change an elevated window (UIPI). Dockyard
  detects this (token elevation check plus verifying every style change) and explains how to
  *Restart as administrator* from settings.
- **Windows Store / UWP apps** (`ApplicationFrameHost`): detected and warned about. Their frame
  window refuses an owner, so Dockyard keeps them *unowned* and keeps the z-order in sync itself
  (activating Dockyard forwards focus to the shown UWP window). When the Windows session is
  disconnected (closed RDP), Windows cloaks UWP windows and they cannot be listed or shown.
- **Minimum window size** larger than the content area: the window keeps its size and is clipped
  to the content area (setting), the layout of Dockyard is not affected.
- **Focus**: Windows only lets the foreground process change focus. Dockyard uses
  `AttachThreadInput` and, if that is denied, a no-op input event to obtain the foreground right.
- **Embed mode + crash**: if Dockyard dies while a window is embedded, Windows may destroy that
  window together with its parent. Overlay mode does not have this risk (owned windows survive).

## Testing

### Manual test

1. Start Notepad and Calculator, then run `.venv\Scripts\python main.py`.
2. Click `+`, pick Notepad, *Add*. Notepad's taskbar button disappears and it fills the content area
   without a title bar. Do the same for Calculator (confirm the UWP warning).
3. Click the two sidebar icons: only the selected window is shown; the icon is highlighted.
4. Drag Dockyard around and resize/maximize it: the window follows without lag. Minimize and
   restore Dockyard: the window hides and comes back.
5. Click another app (e.g. Explorer) that overlaps Dockyard: Notepad must go behind it together with
   Dockyard, not float on top.
6. Add a second workspace, move Calculator there (right-click → Move to workspace), switch back and forth.
7. Close Notepad from inside (click into it and press Alt+F4): its icon disappears from the sidebar.
8. Close Dockyard: Calculator is back on the taskbar with its normal title bar and position.
9. Start Dockyard again: it offers to re-attach Calculator (matched by exe path).

### Automated tests

They manipulate real windows on the desktop (they reuse an open Notepad and never close it), so run
them in a **connected** desktop session and don't touch the mouse/keyboard while they run.

```powershell
.venv\Scripts\python tests\test_step1_win32.py     # win32_utils: hide/restore Notepad from the taskbar
.venv\Scripts\python tests\test_step2_manager.py   # window manager: switching, tracking, z-order, embed, crash recovery
.venv\Scripts\python tests\test_step3_ui.py        # the real main window: picker, sidebar, workspaces, re-attach
.venv\Scripts\python tests\test_step4_crash.py     # main.py: hard kill + unhandled exception restore
.venv\Scripts\python tests\test_close_inside.py    # close button inside Dockyard: destroy / minimize / hide on close
.venv\Scripts\python tests\render_ui.py [name]     # render the UI with sample data to .testdata\shots\ (nothing on screen)
```

## Code layout

```
main.py                  entry point: DPI awareness, single instance, crash hooks, startup recovery
core/win32_utils.py      every Win32 call (enumeration, icons, styles, owner, show/hide, positioning, DWM)
core/window_manager.py   ManagedWindow (original state, apply/restore) and WindowManager (switching, tracking)
core/workspace.py        Workspace / SavedApp / Settings and config.json load/save
core/events.py           SetWinEventHook listener
core/app_paths.py        %APPDATA% paths and logging setup
ui/main_window.py        main window, layout, content area, native event handling
ui/sidebar.py            workspace switcher and app icons with context menus
ui/window_picker.py      add-window dialog with live thumbnail
ui/settings_dialog.py    settings
ui/icons.py, ui/theme.py, ui/workers.py   icon conversion/cache, dark theme, background tasks
tests/                   step-by-step test scripts and a probe window helper
```
