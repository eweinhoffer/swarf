# Swarf

Open PCB milling and G-code control from your browser.

Swarf is an open-source tool for running the Othermill, Othermill Pro and Bantam Tools
Desktop PCB Milling Machine. It's inspired by Bantam Tools' own software, and its default
feeds and speeds are based on the ones the Bantam Tools app uses. Other G-code machines
(grbl, grblHAL, Marlin) are planned.

Swarf is an independent project, not affiliated with or endorsed by Bantam Tools.

## What it does today

- Connect over USB, home, jog (hold to move, or fixed steps in mm or inches), and go to the
  loading position.
- Set the job's origin on your material.
- Open a G-code file, check it, preview it on the bed, and run it with pause, resume and stop.
- Try everything on a built-in simulated mill, no machine needed.

Not yet: probing, tool changes mid-job, or turning board files (Gerbers) into toolpaths.
Until then, make G-code with other CAM software, using one file per tool.

## Quick start

You need Python 3.9 or newer, on macOS or Linux. Nothing else to install.

```
git clone https://github.com/eweinhoffer/swarf.git
cd swarf
python3 -m swarf
```

Open http://127.0.0.1:8765/ in your browser. Pick your machine from the list, or
"Simulated mill" to try Swarf without one, then press Connect.

To install it as a `swarf` command instead: `python3 -m pip install .`

`examples/demo-board.nc` is a small job to try. Run it in the air first.

## Milling a board

1. Close any other machine software: only one program can use the USB port.
2. Connect, then Home.
3. Put in the tool, fix your material to the bed, and jog the tool tip to the material's
   front-left corner. Press **Set X Y origin here**.
4. Lower the tool until it just touches the surface, and press **Set Z zero here**.
5. Open your G-code file. Swarf lists anything it won't send and shows the job on the bed.
6. Close the lid and press **Run job**.

Swarf refuses jobs that would leave the machine's travel, files with codes this firmware
handles badly (reverse spindle, cutter compensation, canned cycles, offset changes, more than
one tool), and starting a spindle job with the lid open.

## Safety

- Stay at the machine with a hand near its E-stop whenever it can move.
- Swarf's on-screen **Stop** is a controlled stop, not an emergency stop.
- After an E-stop, Swarf won't move the machine until it has been homed again.
- Swarf only accepts connections from the same computer, and ignores commands from other
  websites.

## Troubleshooting

- **"in use by another program"**: close other machine software, then connect again.
- **"Not allowed to open"** on Linux: `sudo usermod -aG dialout $USER`, then log out and in.
- **No machine in the list**: check the cable and power, then press ↻.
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
