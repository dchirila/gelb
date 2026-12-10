#!/usr/bin/env python3
"""Draw the tutorial's streaming diagrams as vector SVG and PDF."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, Rectangle


FIGURES = Path(__file__).resolve().parents[1] / "docs/user/figures"
INK = "#172b40"
PULL = "#165e9b"
DIAGONAL = "#00796b"
REFLECT = "#9c4527"
GRID = "#9fb1bf"
FLUID = "#e9f4f8"
WALL = "#fff0d6"
VELOCITIES = ((0, 0), (1, 0), (0, 1), (-1, 0), (0, -1),
              (1, 1), (-1, 1), (-1, -1), (1, -1))


def panel(fig, rect, xlim, ylim):
    ax = fig.add_axes(rect, xlim=xlim, ylim=ylim, aspect="equal")
    ax.axis("off")
    return ax


def cell(ax, x, y, color=FLUID, *, size=1, edge=GRID, linestyle="-"):
    ax.add_patch(Rectangle((x - size / 2, y - size / 2), size, size,
                           facecolor=color, edgecolor=edge, linewidth=1,
                           linestyle=linestyle))


def arrow(ax, start, end, color=PULL, *, curve=0, dashed=False):
    ax.add_patch(FancyArrowPatch(
        start, end, arrowstyle="-|>", mutation_scale=13, linewidth=1.6,
        color=color, connectionstyle=f"arc3,rad={curve}",
        linestyle="--" if dashed else "-", shrinkA=0, shrinkB=0, zorder=4,
    ))


def label(ax, x, y, text, *, size=9, color=INK, bold=False, align="center"):
    ax.text(x, y, text, ha=align, va="center", color=color, fontsize=size,
            weight="bold" if bold else "normal", zorder=5)


def pull_streaming():
    fig = plt.figure(figsize=(8.6, 3.65), facecolor="white")
    local = panel(fig, (.035, .06, .425, .89), (-1.6, 1.6), (-1.94, 1.95))
    wrap = panel(fig, (.49, .06, .485, .89), (-.68, 4.68), (-1.25, 2.45))
    label(local, 0, 1.77, "Eight moving slots and the rest slot", bold=True, size=11)
    for dx, dy in VELOCITIES:
        cell(local, -dx, -dy, WALL if (dx, dy) == (0, 0) else FLUID)
    for i, (dx, dy) in enumerate(VELOCITIES[1:], 1):
        diagonal = dx != 0 and dy != 0
        color = DIAGONAL if diagonal else PULL
        arrow(local, (-.79 * dx, -.79 * dy), (-.29 * dx, -.29 * dy), color)
        label(local, -1.08 * dx, -1.08 * dy, str(i), color=color, bold=True)
    label(local, 0, .09, "0", bold=True)
    label(local, 0, -.11, "rest", size=8)
    label(local, 0, -1.73, "Destination at (x, y)")

    label(wrap, 2, 2.05, "Wrapping a pull on periodic x", bold=True, size=11)
    for x in range(5):
        cell(wrap, x, 0, WALL if x == 0 else FLUID)
    arrow(wrap, (3.98, .36), (.04, .36), PULL, curve=.42)
    label(wrap, 2, 1.44, "slot 1 wraps through the seam", color=PULL)
    label(wrap, 0, 0, "slot 1", color=PULL, bold=True)
    label(wrap, 4, 0, "slot 1", color=PULL, bold=True)
    label(wrap, 0, -.78, "x = 0")
    label(wrap, 4, -.78, "x = Nx − 1")
    return fig


def fullway_bounce_back():
    fig = plt.figure(figsize=(8.6, 3.75), facecolor="white")
    reflect = panel(fig, (.025, .04, .48, .92), (-2.45, 2.45), (-.88, 2.75))
    edge = panel(fig, (.53, .04, .445, .92), (-2.2, 2.2), (-1.25, 2.35))
    label(reflect, 0, 2.55, "Reflection takes two updates", bold=True, size=11)
    cell(reflect, 0, 1.52, FLUID, size=1.05)
    cell(reflect, 0, -.02, WALL, size=1.05)
    reflect.plot([-2.28, 2.28], [.75, .75], linestyle="--", color=GRID, linewidth=1.3)
    label(reflect, 0, 1.83, "fluid")
    label(reflect, 0, -.31, "wall")
    arrow(reflect, (-.26, 1.38), (-.26, .12), PULL, curve=.16)
    arrow(reflect, (.26, .12), (.26, 1.38), REFLECT, curve=.16)
    label(reflect, -1.49, 1.56, "1  Read slot 4", color=PULL, bold=True)
    label(reflect, -1.49, 1.27, "during wall update", color=PULL, size=8)
    label(reflect, 1.48, 1.56, "2  Pull slot 2", color=REFLECT, bold=True)
    label(reflect, 1.48, 1.27, "at the next update", color=REFLECT, size=8)
    label(reflect, -1.44, .6, "effective wall", size=8)
    label(reflect, 0, -.69, "Wall writes slot 2 between the two reads.", size=8.5)

    label(edge, 0, 2.17, "A link outside the grid", bold=True, size=11)
    cell(edge, 0, .69, WALL, size=1.4)
    cell(edge, 0, -.68, "white", size=.95, linestyle="--")
    label(edge, 0, 1.13, "wall at y = 0", bold=True)
    label(edge, -.43, .69, "2", color=REFLECT, bold=True)
    label(edge, .43, .69, "4", color=REFLECT, bold=True)
    arrow(edge, (-.34, .71), (.34, .71), REFLECT, curve=-.48)
    arrow(edge, (0, .17), (0, -.27), PULL, dashed=True)
    label(edge, 0, -.71, "outside", size=8)
    label(edge, 1.47, -.11, "outward link", color=PULL, size=8)
    label(edge, -1.43, .61, "read self", color=REFLECT, size=8)
    label(edge, 1.43, .61, "write slot 4", color=REFLECT, size=8)
    return fig


def bounce_back_boundaries():
    fig = plt.figure(figsize=(10.8, 3.7), facecolor="white")
    limits = (-1.85, 1.85), (-.35, 3.55)
    seam = panel(fig, (.015, .03, .31, .94), *limits)
    corner = panel(fig, (.345, .03, .31, .94), *limits)
    obstacle = panel(fig, (.675, .03, .31, .94), *limits)

    label(seam, 0, 3.29, "Periodic seam", size=13, bold=True)
    label(seam, -.73, 2.77, "x = Nx − 1", size=11)
    label(seam, .73, 2.77, "x = 0", size=11)
    for x in (-.73, .73):
        cell(seam, x, 2.12, FLUID, size=.92)
        cell(seam, x, 1.2, WALL, size=.92)
    seam.plot([0, 0], [.72, 2.59], color=GRID, linestyle="--")
    label(seam, -.91, 2.26, "8", color=DIAGONAL, bold=True, size=11)
    label(seam, .91, 1.46, "6", color=DIAGONAL, bold=True, size=11)
    arrow(seam, (-.79, 2.15), (.73, 1.49), DIAGONAL)
    label(seam, .41, 1.11, "5", color=REFLECT, bold=True, size=11)
    label(seam, 1.05, 1.11, "7", color=REFLECT, bold=True, size=11)
    arrow(seam, (.52, 1.14), (.94, 1.14), REFLECT, curve=.51)
    label(seam, 0, .38, "Slot 6 reads 8 across the seam", color=DIAGONAL, size=10)
    label(seam, 0, .02, "Slot 7 reads 5 from the same cell", color=REFLECT, size=10)

    label(corner, 0, 3.29, "Non-periodic corner", size=13, bold=True)
    spacing, centre_y = .8, 1.83
    for i, (dx, dy) in enumerate(VELOCITIES):
        x, y = spacing * dx, centre_y + spacing * dy
        if dx < 0 or dy < 0:
            cell(corner, x, y, "white", size=spacing, linestyle="--")
            label(corner, x, y, str(i), color=REFLECT, bold=True, size=11)
        else:
            color = FLUID if (dx, dy) == (1, 1) else WALL
            cell(corner, x, y, color, size=spacing)
            label(corner, x, y, str(i), color=PULL if i else INK, bold=True, size=11)
    for i in (1, 2, 5):
        dx, dy = VELOCITIES[i]
        arrow(corner, (.64 * dx, centre_y + .64 * dy),
              (.21 * dx, centre_y + .21 * dy))
    label(corner, 0, .38, "Read neighbours for 1, 2, 5", color=PULL, size=10)
    label(corner, 0, .02, "Read self for 3, 4, 6, 7, 8", color=REFLECT, size=10)

    label(obstacle, 0, 3.29, "Interior obstacle", size=13, bold=True)
    for x, color, name in ((-1, FLUID, "fluid"), (0, WALL, "wall"),
                           (1, "#e5e8eb", "masked solid")):
        cell(obstacle, x, 1.59, color)
        label(obstacle, x, 2.4, name, size=11)
    for x, slot, color in ((-1, "1", PULL), (-.24, "3", PULL),
                            (.24, "1", DIAGONAL), (1, "3", DIAGONAL)):
        label(obstacle, x, 1.39, slot, color=color, bold=True, size=11)
    arrow(obstacle, (-1, 1.79), (-.24, 1.79))
    arrow(obstacle, (1, 1.79), (.24, 1.79), DIAGONAL)
    label(obstacle, 0, .38, "Fluid slot 1 supplies wall slot 3", color=PULL, size=10)
    label(obstacle, 0, .02, "Solid slot 3 supplies zero to slot 1", color=DIAGONAL, size=10)
    return fig


def main():
    plt.rcParams.update({
        "font.family": "sans-serif",
        "pdf.fonttype": 42,
        "pdf.compression": 0,
        "svg.fonttype": "none",
        "svg.hashsalt": "gelb-streaming-figures",
    })
    for name, draw in (("20_pull_streaming", pull_streaming),
                       ("20_fullway_bounce_back", fullway_bounce_back),
                       ("20_bounce_back_boundaries", bounce_back_boundaries)):
        fig = draw()
        svg = FIGURES / f"{name}.svg"
        fig.savefig(svg, metadata={"Date": None})
        # Matplotlib leaves trailing spaces in its multiline SVG paths.
        svg.write_text("".join(line.rstrip() + "\n"
                               for line in svg.read_text().splitlines()))
        fig.savefig(FIGURES / f"{name}.pdf",
                    metadata={"CreationDate": None, "ModDate": None})
        plt.close(fig)


if __name__ == "__main__":
    main()
