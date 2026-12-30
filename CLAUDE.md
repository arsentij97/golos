# Golos: guide for Claude Code

Golos is a local push-to-talk dictation app for Windows and macOS: hold a key, speak, release, and the text appears at the cursor.
It is meant for dictating prompts in Russian, English and a mix of both. Speech never leaves the computer.
Talk to the user in the language they write in. The app's interface is in Russian.

## If the user asks to install it

### macOS (Apple Silicon, macOS 14 or newer)
The macOS version was written on Windows. If something fails, read the error, fix the code here and tell the user what you changed.

1. Clone to `~/golos`. Avoid Desktop, Documents and Downloads: macOS asks separately for access to those.
2. If `xcrun --find clang` fails, ask the user to run `xcode-select --install`, click Install and wait for it to finish.
3. Run `bash install.sh` (no sudo). It installs everything into the project folder, builds `~/Applications/Golos.app` and opens it.
   The first launch downloads the models, which are large; the app shows progress.
4. Check that the package is complete: `~/Applications/Golos.app/Contents/MacOS/Golos --smoke-test` prints `smoke test ok`.
5. The user has to grant permissions by hand. You cannot, and must not try to work around it. Guide them:
   - Microphone: Allow in the system prompt.
   - Keyboard and paste, in System Settings → Privacy & Security:
     - macOS 14 to 26: Accessibility → turn Golos on.
     - macOS 27.0 to 27.2: Device Control and Data Access → turn Golos on.
     - macOS 27.3 and later: System & App Protection Override → "+" → Golos → Override System Protections. With "Choose Apps" the key
       and paste do not work. Tell the user plainly that this is very broad access, that macOS shows a red warning, and let them decide.
6. Ask the user to open Notes, hold the **right Option** key, speak, and release. Double-tapping starts hands-free mode, Esc cancels.

To update: `git pull && bash install.sh`.

| Problem | What to do |
|---|---|
| The key does nothing, or text is not pasted | Check the keyboard permission, then quit Golos from the menu bar and open it again |
| Permission is on but nothing works | Remove Golos from the list with "−" and add it again |
| No microphone | Privacy & Security → Microphone → turn Golos on |
| "Golos не запустился" | Run `bash install.sh` again; read `golos.log` and `launch.log` in `~/Library/Application Support/Golos` |
| Paste refused in one place | A password field is active, or Terminal has Secure Keyboard Entry on |

### Windows 10/11
Needs Python 3.12 or newer. Run `powershell -ExecutionPolicy Bypass -File install.ps1`, then open Golos from the desktop shortcut.
The key is Ctrl+Win. No permissions are needed. Windows does not allow pasting into programs that run as administrator.

## Working on the code
- Tests: `.venv/bin/python -m pytest -q -m "not slow and not desktop"` (Windows: `.venv\Scripts\python.exe`, with `PYTHONUTF8=1`).
  `slow` needs the real models, `desktop` opens windows and presses keys.
- Set `GOLOS_HOME` to a temporary folder when running the app for a test: the real one holds the user's settings and dictation history.
  Do not read that history unless the user asks. Dictated text must never go to the log.
- `golos/app.py` holds the state machine. The GUI thread owns the interface; recording, recognition, polishing and pasting run on
  single-thread executors. `engine.py` recognizes, `polish.py` tidies, `text.py` applies commands, the dictionary and replacements.
- Platform code is in `*_win.py` and `*_mac.py` behind shared names. Words the recognizer knows in advance are in `golos/terms.py`.
