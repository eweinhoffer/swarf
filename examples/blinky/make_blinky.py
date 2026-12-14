# SPDX-License-Identifier: GPL-3.0-or-later
"""Write the Swarf demo board ("blinky"): Gerber copper and outline plus an Excellon drill file.

A small single-sided layout, an 8-pin DIP chip with a few 0805 parts, an LED and a 2-pin
header, made up for trying Swarf and for its tests. Run it to regenerate the files:
    python3 examples/blinky/make_blinky.py
"""

import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
W, H, R = 34.0, 24.0, 2.0          # board size and corner radius (mm)


def n(v):  # Gerber 4.6 mm coordinates
    return str(int(round(v * 1_000_000)))


def header(function, polarity="Positive"):
    return [
        "G04 Swarf demo board (blinky)*",
        f"%TF.FileFunction,{function}*%",
        f"%TF.FilePolarity,{polarity}*%",
        "%FSLAX46Y46*%",
        "%MOMM*%",
        "%LPD*%",
    ]


# ---------------------------------------------------------------- parts (centre x, y)
DIP = (17.0, 12.0)
pins = {}
for i in range(4):
    pins[f"U1.{i + 1}"] = (DIP[0] - 3.81 + i * 2.54, DIP[1] - 3.81)       # bottom row, left to right
    pins[f"U1.{8 - i}"] = (DIP[0] - 3.81 + i * 2.54, DIP[1] + 3.81)       # top row
smd = {  # 0805: pads 1.0 x 1.3 mm, 1.9 mm apart; rot 90 = vertical
    "R1": ((14.45, 18.3), 0), "R2": ((17.55, 18.3), 0), "C1": ((15.73, 4.65), 90), "LED1": ((26.45, 6.0), 0),
}
for ref, ((x, y), rot) in smd.items():
    dx, dy = (0.95, 0.0) if rot == 0 else (0.0, 0.95)
    pins[f"{ref}.1"] = (x - dx, y - dy) if rot == 0 else (x + dx, y + dy)
    pins[f"{ref}.2"] = (x + dx, y + dy) if rot == 0 else (x - dx, y - dy)
pins["J1.1"] = (4.0, 13.27)
pins["J1.2"] = (4.0, 10.73)

# A 555 blinker: 1 GND, 2 trigger, 3 output, 4 reset, 6 threshold, 7 discharge, 8 VCC.
nets = {
    "VCC": ["J1.1", "U1.8", "U1.4", "R1.1"],
    "GND": ["J1.2", "U1.1", "C1.2", "LED1.2"],
    "DIS": ["R1.2", "U1.7", "R2.1"],
    "THR": ["R2.2", "U1.6", "U1.2", "C1.1"],
    "OUT": ["U1.3", "LED1.1"],
}
net_of = {p: name for name, ps in nets.items() for p in ps}

# Tracks (0.4 mm wide): one layer, no crossings.
tracks = {
    "VCC": [[pins["J1.1"], (4.0, 21.0), (23.5, 21.0), (23.5, 8.19), pins["U1.4"]],
            [(pins["R1.1"][0], 21.0), pins["R1.1"], pins["U1.8"]]],
    "GND": [[pins["J1.2"], (4.0, 3.0), (pins["LED1.2"][0], 3.0), pins["LED1.2"]],
            [pins["U1.1"], (13.19, 3.0)],
            [pins["C1.2"], (15.73, 3.0)]],
    "DIS": [[pins["U1.7"], pins["R1.2"], pins["R2.1"]]],
    "THR": [[pins["R2.2"], pins["U1.6"], pins["U1.2"], pins["C1.1"]]],
    "OUT": [[pins["U1.3"], (18.27, 6.0), pins["LED1.1"]]],
}
MOUNTING = ((30.5, 20.5), (30.5, 12.5))


def copper():
    out = header("Copper,L1,Top")
    out += [
        "%AMRoundRect*",
        "0 Rectangle with rounded corners: radius, then 4 corners*",
        "4,1,4,$2,$3,$4,$5,$6,$7,$8,$9,$2,$3,0*",
        "1,1,$1+$1,$2,$3*", "1,1,$1+$1,$4,$5*", "1,1,$1+$1,$6,$7*", "1,1,$1+$1,$8,$9*",
        "20,1,$1+$1,$2,$3,$4,$5,0*", "20,1,$1+$1,$4,$5,$6,$7,0*",
        "20,1,$1+$1,$6,$7,$8,$9,0*", "20,1,$1+$1,$8,$9,$2,$3,0*%",
        "%ADD10C,0.400000*%",       # tracks
        "%ADD11C,1.600000*%",       # DIP pads
        "%ADD12R,1.600000X1.600000*%",  # pin 1
        "%ADD13RoundRect,0.25X-0.25X-0.4X0.25X-0.4X0.25X0.4X-0.25X0.4*%",   # 0805 pad, 1.0 x 1.3 rounded
        "%ADD14RoundRect,0.25X-0.4X-0.25X0.4X-0.25X0.4X0.25X-0.4X0.25*%",   # rotated 90
        "%ADD15O,1.700000X1.700000*%",  # header pads
    ]

    def flash(ap, p, net):
        return [f"%TO.N,{net}*%", f"D{ap}*", f"X{n(p[0])}Y{n(p[1])}D03*", "%TD*%"]

    for i in range(1, 9):
        out += flash(12 if i == 1 else 11, pins[f"U1.{i}"], net_of.get(f"U1.{i}", "NC"))
    for ref, (_, rot) in smd.items():
        for k in (1, 2):
            out += flash(13 if rot == 0 else 14, pins[f"{ref}.{k}"], net_of.get(f"{ref}.{k}", "NC"))
    for k in (1, 2):
        out += flash(15, pins[f"J1.{k}"], net_of[f"J1.{k}"])
    out.append("D10*")
    for net, paths in tracks.items():
        out.append(f"%TO.N,{net}*%")
        for path in paths:
            out.append(f"X{n(path[0][0])}Y{n(path[0][1])}D02*")
            for x, y in path[1:]:
                out.append(f"X{n(x)}Y{n(y)}D01*")
        out.append("%TD*%")
    out.append("M02*")
    return "\n".join(out) + "\n"


def outline():
    out = header("Profile,NP")
    out += ["%ADD10C,0.100000*%", "D10*", "G75*", "G01*"]
    # rounded rectangle, counter-clockwise, arcs as G03
    out.append(f"X{n(R)}Y{n(0)}D02*")
    corners = [((W - R, 0), (W, R), (W - R, R)), ((W, H - R), (W - R, H), (W - R, H - R)),
               ((R, H), (0, H - R), (R, H - R)), ((0, R), (R, 0), (R, R))]
    for (lx, ly), (ax, ay), (cx, cy) in corners:
        out.append("G01*")
        out.append(f"X{n(lx)}Y{n(ly)}D01*")
        out.append("G03*")
        out.append(f"X{n(ax)}Y{n(ay)}I{n(cx - lx)}J{n(cy - ly)}D01*")
    out += ["G01*", "M02*"]
    return "\n".join(out) + "\n"


def drill():
    out = ["M48", "; Swarf demo board (blinky)", "; #@! TF.FileFunction,Plated,1,2,PTH", "FMAT,2",
           "METRIC", "T1C0.800", "T2C1.000", "T3C2.200", "%", "G90", "G05", "T1"]
    for i in range(1, 9):
        x, y = pins[f"U1.{i}"]
        out.append(f"X{x:.3f}Y{y:.3f}")
    out.append("T2")
    for k in (1, 2):
        x, y = pins[f"J1.{k}"]
        out.append(f"X{x:.3f}Y{y:.3f}")
    out.append("T3")
    for x, y in MOUNTING:
        out.append(f"X{x:.3f}Y{y:.3f}")
    out.append("M30")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    (HERE / "blinky-F_Cu.gbr").write_text(copper())
    (HERE / "blinky-Edge_Cuts.gbr").write_text(outline())
    (HERE / "blinky.drl").write_text(drill())
    print("wrote", ", ".join(p.name for p in sorted(HERE.glob("blinky*.*")) if p.suffix != ".py"))
