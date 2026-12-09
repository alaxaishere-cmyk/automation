# This file is part of blue-toolkit.
# blue-toolkit is a fork of NeuraSelf-UwU by Routo.
# Copyright (c) 2025-Present Routo (NeuraSelf-UwU)
# Copyright (c) 2025-Present blue (blue-toolkit)
#
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# You should have received a copy of the GNU General Public License
# along with blue-toolkit. If not, see <https://www.gnu.org/licenses/>.

"""
Author: blue (fork of Routo's NeuraSelf-UwU)
blue-toolkit - https://github.com/alaxaishere-cmyk/blue-toolkit

Startup banners for blue-toolkit (blue gradient, glitch reveal animation).
"""


import os
import sys
import time
import random
from rich.console import Console
from rich.align import Align
from rich.live import Live

AUTHOR = "BLUE"
BRAND = "BLUE TOOLKIT"

_DIVIDER = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈"

_BLUE_ROWS = (
    "#1d4ed8",
    "#2563eb",
    "#3b82f6",
    "#4f8ef8",
    "#60a5fa",
    "#7db6fb",
)

_BLUE_LETTERS = [
    "██████╗ ██╗     ██╗   ██╗███████╗",
    "██╔══██╗██║     ██║   ██║██╔════╝",
    "██████╔╝██║     ██║   ██║█████╗  ",
    "██╔══██╗██║     ██║   ██║██╔══╝  ",
    "██████╔╝███████╗╚██████╔╝███████╗",
    "╚═════╝ ╚══════╝ ╚═════╝ ╚══════╝",
]


def _paint(rows, tag_color=True):
    painted = []
    for index, row in enumerate(rows):
        color = _BLUE_ROWS[index % len(_BLUE_ROWS)] if tag_color else "#3b82f6"
        painted.append(f"[{color}]{row}[/{color}]")
    return painted


def _logo_text(title_line_1, title_line_2):
    rows = _paint(_BLUE_LETTERS)
    return "\n".join(
        rows
        + [
            f"[#1d4ed8]{_DIVIDER}[/#1d4ed8]",
            f"[bold {_BLUE_ROWS[4]}]{title_line_1}[/bold {_BLUE_ROWS[4]}]"
            f"  [white]•[/white]  [bold {_BLUE_ROWS[2]}]{title_line_2}[/bold {_BLUE_ROWS[2]}]",
            f"[#1d4ed8]{_DIVIDER}[/#1d4ed8]",
        ]
    )


NEURA_MAIN_LOGO = _logo_text(f"B L U E   T O O L K I T", f"made by {AUTHOR}")

NEURA_SETUP_LOGO = _logo_text("b l u e   s e t u p", f"made by {AUTHOR}")

NOISE = "█▓▒░@#$%&/=+*<>"


def decode_frame(logo_lines, progress):
    frame = []
    for line in logo_lines:
        out = ""
        in_tag = False
        for ch in line:
            if ch == "[":
                in_tag = True
                out += ch
                continue
            if in_tag:
                out += ch
                if ch == "]":
                    in_tag = False
                continue
            if ch == " ":
                out += " "
                continue
            if random.random() < progress:
                out += ch
            else:
                out += random.choice(NOISE)
        frame.append(out)
    return "\n".join(frame)


def glitch_frame(logo_lines):
    frame = []
    for line in logo_lines:
        out = ""
        in_tag = False
        for ch in line:
            if ch == "[":
                in_tag = True
                out += ch
                continue
            if in_tag:
                out += ch
                if ch == "]":
                    in_tag = False
                continue
            if ch == " ":
                out += " "
                continue
            if random.random() < 0.15:
                out += random.choice(NOISE)
            else:
                out += ch
        frame.append(out)
    return "\n".join(frame)


def show_banner(banner_type='main', animate=True):
    if sys.stdout.encoding != 'utf-8':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass

    os.system('cls' if os.name == 'nt' else 'clear')

    if banner_type == 'setup':
        raw_logo = NEURA_SETUP_LOGO
    else:
        raw_logo = NEURA_MAIN_LOGO

    logo_lines = raw_logo.splitlines()

    console = Console()

    if not animate:
        console.print(Align.center("\n".join(logo_lines), vertical="middle"))
        print("\n")
        return

    with Live("", console=console, screen=False, refresh_per_second=60) as live:
        # boot noise
        for _ in range(5):
            live.update(Align.center(decode_frame(logo_lines, 0), vertical="middle"))
            time.sleep(0.04)

        # decode
        total = 30
        for i in range(total):
            progress = (i / (total - 1)) ** 1.8
            live.update(Align.center(decode_frame(logo_lines, progress), vertical="middle"))
            time.sleep(0.03)
            if i == total - 1:
                break

        time.sleep(0.08)

        # glitch
        for _ in range(4):
            live.update(Align.center(glitch_frame(logo_lines), vertical="middle"))
            time.sleep(0.035)
            live.update(Align.center("\n".join(logo_lines), vertical="middle"))
            time.sleep(0.03)

        # last flash
        live.update("")
        time.sleep(0.04)
        live.update(Align.center("\n".join(logo_lines), vertical="middle"))
        time.sleep(0.1)
    print("\n")
