# Mineshaft Tycoon QMath Solver

A Windows companion tool for Hypixel Housing's **Mineshaft Tycoon**. It reads Quick Maths challenges from the Minecraft log, calculates the answer, submits it through the `/qmath` grid, and can run the Automine workflow with a single action.

![QMath Solver preview](ui-preview.png)

> **Unofficial project:** This tool is not affiliated with Hypixel, Mojang, or Microsoft. Because it automates keyboard and mouse input, check the current Hypixel rules and use it only where permitted. Use it at your own risk.

## Features

- Detects `Solve` challenges from Minecraft chat logs.
- Solves addition, subtraction, multiplication, and integer division.
- Converts binary challenges to decimal.
- Submits answers to the 9 x 6 `/qmath` interface.
- Optional Automine workflow: hold left click, send `F3 + T`, then release the click.
- Run Automine manually with the `Alt + A` hotkey or from the application.
- Calibrates the `/qmath` grid for different screen positions and resolutions.
- Lets you select a custom Minecraft log file and adjust input delays.
- Only sends input while a Minecraft window is active.

## Requirements

- Windows
- Minecraft Java Edition
- Hypixel Housing with the Mineshaft Tycoon `/qmath` challenge interface
- Python 3.10 or newer for running from source

## Download

Download the latest `QMathSolver.exe` from the repository's **Releases** page. The executable is not committed to the repository.

Before running a release executable, verify the SHA-256 checksum published with that release.

## Usage

1. Start Minecraft and enter the Mineshaft Tycoon Housing.
2. Open `/qmath` and leave the answer grid visible.
3. Start `QMathSolver.exe`.
4. Click **Calibrate now**.
5. Move the cursor to the center of the top-left cell (column 1, row 1) and press `C`.
6. Move the cursor to the center of the bottom-right cell (column 9, row 6) and press `C`.
7. Return to Minecraft. The solver will wait for the next challenge.

To enable the optional Automine workflow, turn it on in the application or use the **Automine** tab. Press `Alt + A` to run it once manually.

The application automatically detects the active `latest.log` across Vanilla, OptiFine, Fabric (including installations with Essential mod), Forge, and third-party launchers (Prism, Modrinth, CurseForge, Lunar, Feather).

If you want to pin a specific log file, click **Choose log**. You can return to automatic detection at any time with **Auto log**.

## Run from source

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python qmath_solver.py
```

Run the built-in checks without opening the interface:

```powershell
python qmath_solver.py --self-test
```

## Build the Windows executable

```powershell
.\.venv\Scripts\Activate.ps1
python -m PyInstaller --noconfirm --clean QMathSolver.spec
```

The executable is created at `dist\QMathSolver.exe`.

## Configuration

Input delays and the Automine preference are stored locally at:

```text
%LOCALAPPDATA%\QMathSolver\config.json
```

The configuration file is created automatically when settings are saved.

## Project structure

```text
qmath_solver.py       Application, parser, solver, calibration, and Automine workflow
QMathSolver.spec      PyInstaller build configuration
requirements.txt      Python dependencies
imgs/                 Application icon and logo
ui-preview.png        Application preview
```

## Limitations

- Windows only.
- The `/qmath` grid must be calibrated again when its screen position changes.
- Negative answers are not supported by the `/qmath` input grid.
- The application must keep Minecraft as the active window before sending input.
- The tool is designed specifically for the Mineshaft Tycoon Housing workflow; it is not a general Minecraft automation tool.

## Contributing

Issues and pull requests are welcome. Keep changes focused on the Mineshaft Tycoon workflow, explain how the change was tested, and do not commit executables, virtual environments, logs, or local configuration files.

## License

This project is released under the MIT License. See [LICENSE](LICENSE).

Minecraft, Hypixel, Hypixel Housing, and Mineshaft Tycoon are trademarks or properties of their respective owners. This project is an independent, unofficial community tool.
