# Contributing to Swarf

Thanks for helping. Swarf is young: the basics work on a real Othermill Pro, and there's
plenty left to build.

## Getting set up

You need Python 3.9 or newer on macOS or Linux, and nothing else.

```
git clone https://github.com/eweinhoffer/swarf.git
cd swarf
python3 -m swarf --connect sim
```

Open http://127.0.0.1:8765/. "Simulated mill" behaves like an Othermill Pro (homing, jogging,
jobs, the lid, the E-stop), so most work needs no machine.

Before every commit, run the tests:

```
python3 -m unittest discover -s tests -t .
```

Read `AGENTS.md` before changing anything. It covers where the code lives, and the rules for
licensing, privacy and machine safety.

## Making a change

1. Make a branch from `main`, for example `feature/two-sided-boards`.
2. Keep each change small, with a test where it makes sense. Use only the Python standard
   library.
3. Try it on the simulated mill in the browser.
4. Open a pull request saying what changed and how you checked it. Say clearly if it hasn't
   been tried on a real machine.

## Testing on a real mill

Anything that moves the mill or turns the spindle on needs someone at the machine with a hand
near the E-stop. Close other mill software first, since only one program can use the USB
port. Try new motion code in the air first: set Z well above the bed. Run these checks after
any change to motion, jobs, the spindle or the lid:

- Home, then jog each axis both ways.
- With no tool in, turn the spindle on at 8000 rpm, then open the lid. The spindle should
  stop and stay off after the lid closes.
- Run a job in the air (set Z about 20 mm above the bed), then open the lid partway through.
  Movement and the spindle should both stop.
- Press Stop during a job: the machine should stop, then jog normally.

Machine logs in `logs/` contain the control board's hardware ID. Never commit them or post
them publicly.

## Ideas to work on

- Two-sided boards (flip alignment).
- Measuring material thickness with the probe.
- Tool changes inside one job.
- Drivers for other firmware (grbl, grblHAL, Marlin).
