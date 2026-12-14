# Swarf: notes for contributors and coding agents

Swarf is open-source PCB milling and G-code control from the browser. The first supported
machines are the Othermill, Othermill Pro and Bantam Tools Desktop PCB Milling Machine
(g2core firmware over USB serial). The goal is the whole PCB workflow: load board files,
generate toolpaths for traces, holes and outlines, then set up, probe and run the machine.
Other G-code machines (grbl, grblHAL, Marlin) should fit later through per-firmware drivers.

If an untracked `AGENTS.private.md` exists next to this file, read it too.

## Layout

- `swarf/server.py`: the local web service (`python3 -m swarf`). It owns the USB port; the
  browser screen in `swarf/web/` talks to it.
- `swarf/g2core.py`: the g2core driver (connection, status, homing, jogging, jobs).
- `swarf/gcode.py`: checks and cleans G-code before it is sent, and builds the preview.
- PCB CAM: `swarf/board.py` (board model, file detection), `swarf/gerber.py` (Gerber and
  Excellon), `swarf/kicad.py` (`.kicad_pcb`), `swarf/geometry.py` (shapes, raster, contours),
  `swarf/cam.py` (isolation, holes, outline, G-code) and `swarf/tools.py` (tool library, saved
  in the user's settings folder, never in the repo).
- `examples/blinky/`: a made-up demo board used by the tests and screenshots; regenerate it
  with `make_blinky.py`. Don't commit real users' board designs.
- `docs/screenshots/`: README pictures, taken against the simulated mill.
- `swarf/sim.py`: a simulated Othermill Pro on a pseudo-terminal, used by the tests and by
  the "Simulated mill" choice on the screen.
- `tests/`: `python3 -m unittest discover -s tests -t .` Run it before every commit; it
  needs no hardware.

## Rules

- Python standard library only at runtime. Adding a dependency needs a good reason and the
  maintainer's agreement.
- License: GPL v3 or later. Every source file starts with
  `SPDX-License-Identifier: GPL-3.0-or-later`. Code borrowed from other projects must have a
  GPL v3-compatible license (GPL v3, GPL v2-or-later, LGPL, MIT, BSD, Apache 2.0) and be
  credited. GPL v2-only code can't be combined with GPL v3.
- Swarf is independent of Bantam Tools. Use their product names only to say which machines
  Swarf works with, and keep the README's "not affiliated with or endorsed by" line. Don't
  commit Bantam Tools' files or data.
- Never commit machine logs (`logs/`): they contain the control board's hardware ID.
- The web service listens on 127.0.0.1 only and refuses requests from other web pages
  (Origin and Host checks, JSON-only API). Keep it that way unless a change adds proper
  authentication.

## Machine safety

- Anything that moves a real machine, or turns the spindle on, needs a person at the machine
  with a hand on its E-stop. Test against the simulator first.
- Only one program can use the mill's USB port: close other control software first.
- Swarf's Stop is a controlled stop (Ctrl-D, "kill job"). It is not an emergency stop, and the
  screen must never call it one.
- Never send a feed hold (`!`) unless the machine is moving. On this firmware a hold sent
  during an E-stop shutdown sticks until the machine is power-cycled.
- After an E-stop the reported position is wrong and homing is cleared. Nothing moves until the
  machine is homed again.
- The lid/window interlock blocks only the spindle. Moves are allowed with it open; jobs that
  use the spindle won't start with it open. If it opens during a job, Swarf holds the job and
  sends spindle off, and the job can't be resumed (the spindle has stopped). There is no
  setting to turn the interlock off: on connect Swarf turns the firmware's own (`saf`) back on
  if something left it off, and the console refuses to change `saf`. Keep it that way. (On
  the Othermill Pro the lid cuts spindle power in hardware even with `saf` off.)
- The console refuses `!`, `~`, `%` and `$` lines (the buttons handle those) and moves before
  homing. Keep those checks.
- Firmware details the driver relies on are listed at the top of `swarf/g2core.py`.
