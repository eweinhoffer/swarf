# Swarf

Open PCB milling and G-code control from your browser.

Swarf is an open-source tool for running the Othermill, Othermill Pro and Bantam Tools
Desktop PCB Milling Machine. It's inspired by Bantam Tools' own software, and its default
feeds and speeds are based on the ones the Bantam Tools app uses. Other G-code machines
(grbl, grblHAL, Marlin) are planned.

Swarf is an independent project, not affiliated with or endorsed by Bantam Tools.

![Swarf milling a demo board on the simulated mill](docs/screenshots/swarf-overview.png)

## What it does today

- **Set up:** connect over USB, home, jog (hold to move, or fixed steps in mm or inches), go
  to the loading position, set the origin on your material, and touch off Z on the copper.
- **Plan:** open a circuit board (Gerber and drill files, a .zip of them, or a KiCad
  `.kicad_pcb`) and Swarf makes the toolpaths: isolation around the copper, holes and the
  board outline, one job per tool. It warns where a tool is too wide to fit between copper
  and suggests one that fits. Or open G-code from other CAM software.
- **Tool library:** feeds and speeds per cutter, with defaults based on the ones the Bantam
  Tools app uses, editable and saved on your computer.
- **Mill:** check, preview and run a job with pause, resume and stop.
- **Spindle and console:** turn the spindle on and off, or send single G-code lines and JSON
  commands to the mill and read its replies (under "Console and machine log").
- Try everything on a built-in simulated mill, no machine needed.

Not yet: two-sided boards (flip alignment), tool changes inside one job, and measuring
material thickness with the probe.

![The tool library](docs/screenshots/tool-library.png)

## Quick start

You need Python 3.9 or newer, on macOS or Linux. Nothing else to install.

```
git clone https://github.com/eweinhoffer/swarf.git
cd swarf
python3 -m swarf
```

Open http://127.0.0.1:8765/ in your browser. Pick your machine from the list, or
"Simulated mill" to try Swarf without one, then press Connect.

`examples/blinky/` has a small demo board (Gerber and drill files) to try the planner with,
and `examples/demo-board.nc` is a ready-made G-code job.

To install it as a `swarf` command instead: `python3 -m pip install .`

## Milling a board

1. Close any other machine software: only one program can use the USB port.
2. Connect, then Home.
3. Fix your material to the bed with double-sided tape. Open your board files in **Plan**,
   check the warnings, and press **Make toolpaths**.
4. Put in the first job's tool. Jog the tool tip over the material's lower-left corner and
   press **Set X Y here**. Clip the probe lead to the copper and press **Touch off Z**.
5. **Load** job 1, close the lid and press **Run job**. Run it in the air first (set Z a few
   mm above the copper) if you're not sure.
6. For the next job, change the tool, touch off Z again, then load and run it.

Swarf refuses jobs that would leave the machine's travel, files with codes this firmware
handles badly (reverse spindle, cutter compensation, canned cycles, offset changes, more than
one tool), and starting a spindle job with the lid open. Measure your material: holes and the
outline are cut to its thickness plus 0.05 mm.

## Safety

- Stay at the machine with a hand near its E-stop whenever it can move.
- Swarf's on-screen **Stop** is a controlled stop, not an emergency stop.
- After an E-stop, Swarf won't move the machine until it has been homed again.
- **Lid interlock:** the spindle won't start with the lid open. If the lid opens during a job,
  the mill cuts spindle power and Swarf pauses the job; press Stop and run it again. Moves
  still work with the lid open. Settings can turn the interlock off (Swarf's checks and the
  mill's own) for work that won't fit under a closed lid. A red "Lid interlock OFF" stays in
  the header while it's off.
- Swarf only accepts connections from the same computer, and ignores commands from other
  websites.

## Troubleshooting

- **"in use by another program"**: close other machine software, then connect again.
- **"Not allowed to open"** on Linux: `sudo usermod -aG dialout $USER`, then log out and in.
- **No machine in the list**: check the cable and power, then press ↻.
- `--settings-dir FOLDER` keeps the tool library and settings in another folder.
- Machine logs are saved in `logs/`. They include the control board's ID, so don't post them
  publicly without removing it.

## Development

```
python3 -m unittest discover -s tests -t .
```

The tests use the simulated mill, so they need no hardware. See `AGENTS.md` for the layout
and rules.

## License

GPL v3 or later. See `LICENSE`.
