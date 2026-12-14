# ClickPilot

ClickPilot is a local-first auto-clicker project with a large, organized desktop panel and a separate browser extension.

## What is included

### Windows desktop app (Python + PySide6)
- Dark/light interface with app icon (also in the taskbar and Start Menu)
- Start, stop, pause controls
- **Start/stop trigger** for any program: a keyboard key (default F6; combinations like Ctrl+Shift+S work too) **or a mouse button** (middle or side buttons), either "press to start / stop" or "hold to click"
- Click interval from 60,000 ms down to 0.1 ms, plus a **Max speed** mode (0 ms)
- **Run until I stop it** (unlimited) or stop after N clicks
- Single, double, triple, 5x or 10x clicks per step
- Left, right, or middle mouse button
- Current cursor or fixed coordinate mode
- Initial delay (cancellable; Stop works during the delay)
- **Macro Recorder**: record your mouse path, clicks and key presses (with exact hold times), mark click points with F9, then play everything back with F8: ClickPilot jumps to the start point and replays the same path and timing. Speed 0.1x to 10x, repeat N times or until stopped, save macros by name
- **Tracker** with a Mouse / Keyboard switch:
  - Mouse: live X/Y position, speed, a trail map of where the mouse went, and saved positions (F7) that can be used as click target
  - Keyboard: on-screen keyboard (WASD, Q/E/R, the whole keyboard) that lights up while keys are held, live hold time per key, and statistics (presses, last / longest / total hold). Only key names and times are shown, only while the view is open, nothing is saved
- Safety: clicks that would land on the ClickPilot window itself are skipped
- Local profiles, settings page (theme, always on top, minimize while clicking, hotkeys, reset)
- Windows installer (`ClickPilot-Setup.exe`) and GitHub Actions workflow

### Browser extension (Chrome/Edge Manifest V3)
- Clicks at an X/Y coordinate inside the active webpage viewport
- Adjustable interval and repeat count
- Start and stop controls
- Does not control the Windows desktop and cannot run on restricted browser pages

## Important status note

This is a functional starter release, not a claim that the app is better than every existing auto-clicker. It has not been independently security-audited or tested on every Windows configuration. Test with a small click count first. Global hotkeys and input control can be restricted by OS settings or security software.

Use only where automation is permitted. Do not use this tool to manipulate advertisements, bypass access controls, or violate a game's or website's terms.

## Run on Windows

1. Install Python 3.15 from https://www.python.org/downloads/ and enable “Add Python to PATH”.
2. Open `desktop/`.
3. Double-click `install.bat`. It installs the dependencies and creates **ClickPilot shortcuts with the icon on the Desktop and in the Start Menu**.
4. Start ClickPilot via the shortcut (or `start.bat`). Use `start_debug.bat` if you want to see error messages.

If `py` is not recognized, install Python again with the launcher enabled or run the commands manually:

```powershell
python -m pip install -r requirements.txt
python main.py
```

## Build a real Windows installer (ClickPilot-Setup.exe)

1. Install Inno Setup once: `winget install JRSoftware.InnoSetup` (or https://jrsoftware.org/isdl.php).
2. Open `desktop/` and run `build_installer.bat`.
3. The result is `desktop/dist/ClickPilot-Setup.exe`. Upload that file to your website or a GitHub Release.

People download it, click it in the browser's download list, follow the installer window, and ClickPilot appears in the Start Menu (and optionally on the Desktop) with its icon. It can be removed via Windows Settings > Apps.

Only the single program file: `build_exe.bat` creates `desktop/dist/ClickPilot.exe` without installer. Builds are not code-signed, so Windows SmartScreen may warn ("More info" > "Run anyway").

## Build via GitHub Actions (no local build tools required)

1. Create a new GitHub repository.
2. Upload the contents of this folder, including `.github/workflows/build-windows.yml`.
3. Open the repository's **Actions** tab.
4. Choose **Build ClickPilot for Windows** and click **Run workflow**.
5. Download the `ClickPilot-Setup` (installer) or `ClickPilot-portable` artifact from the completed run.

## Load the browser extension in Chrome or Edge

1. Open `chrome://extensions` (Chrome) or `edge://extensions` (Edge).
2. Turn on **Developer mode**.
3. Click **Load unpacked**.
4. Select the `browser-extension` folder.
5. Open a normal webpage, open the extension, set X/Y coordinates and a low repeat count, then click Start.

The browser extension dispatches click events inside the webpage; these are not trusted physical mouse events and some sites may ignore them. Browser-internal pages and the extension store are restricted.

## Data and privacy

Settings and profiles are saved locally under `~/.clickpilot/`. The keyboard tracker keeps its data in memory only and listens only while the Keyboard view is open. The application does not include analytics, telemetry, advertising, accounts, or a network service.

## Troubleshooting

- If the app opens but mouse input does not work, check OS permissions and security software.
- Games or programs running as administrator ignore clicks from a normal app: start ClickPilot as administrator too.
- If F6 does not work, try another function key on the Auto Clicker page and click Save settings.
- Very fast clicking (below ~10 ms) depends on the target program: many programs and games cannot register that many clicks. Below 3 ms ClickPilot uses one CPU core to stay accurate.
- If a website ignores browser clicks, it may require trusted user input or block scripted events.
- On some systems, desktop input control may require accessibility/input-monitoring permission.

## License

MIT License. See `LICENSE`.

## Macro Recorder quick start

1. Open **Macro Recorder** and choose what to record (mouse, keyboard or both).
2. Press **F10** (or the Record button), move the mouse, press keys, and press **F9** on every spot that should be clicked.
3. Press **F10** again to stop. The recorded path appears on the map.
4. Press **F8** to play. ClickPilot jumps to the start point and replays the path, the clicks and every key for as long as you held it. Press **F8** again to stop.

Default keys: F6 auto clicker, F7 save position (Tracker), F8 play macro, F9 mark click point, F10 record. Change them on the Macro Recorder / Auto Clicker pages and click **Save settings**.

Notes: playback can't control programs running as administrator unless ClickPilot runs as administrator too. Many online games block simulated input and may treat macros as cheating, so check the game's rules first.
