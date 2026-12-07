#!/usr/bin/env python3
"""Render the compiler pass registry for the HTML and PDF developer manuals."""

import argparse
from pathlib import Path
import tempfile

import matplotlib as mpl
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from gelb.compiler_pipeline import (
    PIPELINE_PASS_SPECS, STAGE25_PASS_SPECS, PipelineProfile,
)


FIGURES = Path(__file__).resolve().parents[1] / 'docs' / 'figs'
BASENAME = 'compilation_pipeline'
TITLE = 'GeLB compiler pipeline'
INK = '#182d42'
EDGE = '#43647c'
STAGE = '#edf5fa'
BRANCH = '#f2f0fa'
GATE = '#e4f2e9'
ROW = 0.147


def render(directory):
    fonts = Path(mpl.get_data_path()) / 'fonts' / 'ttf'
    regular = FontProperties(fname=fonts / 'DejaVuSans.ttf')
    bold = FontProperties(fname=fonts / 'DejaVuSans-Bold.ttf')
    mono = FontProperties(fname=fonts / 'DejaVuSansMono.ttf')

    style = dict(mpl.rcParamsDefault)
    # Deflate output can vary across zlib implementations.
    style.update({'svg.hashsalt': 'gelb-compilation-pipeline',
                  'svg.fonttype': 'none', 'pdf.fonttype': 42, 'pdf.compression': 0})
    with mpl.rc_context(style):
        fig = Figure(figsize=(6.8, 9.4), facecolor='white')
        FigureCanvasAgg(fig)
        ax = fig.add_axes((0, 0, 1, 1), xlim=(0, 6.8), ylim=(11.45, 0))
        ax.set_axis_off()

        def label(x, y, text, *, size=7.6, font=regular):
            ax.text(x, y, text, fontsize=size, fontproperties=font, color=INK,
                    ha='left', va='center', zorder=3)

        def panel(x, top, width, title, labels, *, color=STAGE, columns=1, names=True):
            rows = (len(labels) + columns - 1) // columns
            height = 0.32 + rows * ROW
            ax.add_patch(FancyBboxPatch(
                (x, top), width, height, boxstyle='round,pad=0,rounding_size=0.075',
                facecolor=color, edgecolor=EDGE, linewidth=0.65, zorder=2))
            label(x + 0.12, top + 0.15, title, size=8.2, font=bold)
            for i, text in enumerate(labels):
                column, row = divmod(i, rows)
                label(x + 0.12 + column * width / columns, top + 0.32 + row * ROW,
                      text, font=mono if names else regular)
            return top + height

        def passes(x, top, width, title, specs, **layout):
            return panel(x, top, width, title,
                         [spec.name + (' *' if spec.optional and spec.condition != 'stage2_gate' else '')
                          + (' †' if spec.stage == '1a' and len(spec.profiles) < len(PipelineProfile)
                             else '') for spec in specs],
                         **layout)

        def route(*points):
            if len(points) > 2:
                ax.plot(*zip(*points[:-1]), color=EDGE, linewidth=0.85, zorder=1)
            ax.add_patch(FancyArrowPatch(
                *points[-2:], arrowstyle='-|>', shrinkA=0, shrinkB=0,
                mutation_scale=7, color=EDGE, linewidth=0.85, zorder=1))

        def stage(name):
            return [spec for spec in PIPELINE_PASS_SPECS if spec.stage == name]

        label(0.20, 0.25, TITLE, size=17, font=bold)
        label(0.21, 0.50, 'Read each column down.   * Option-dependent   † CODEGEN and DIAGNOSTICS',
              size=8.2)

        y = 0.68
        for name, title, columns in (
            ('1a', 'Stage 1a  •  Parse and build symbols', 2),
            ('1b', 'Stage 1b  •  Resolve constants, ranges and types', 2),
            ('G1', 'Gate G1  •  Frontend invariants', 1),
            ('2a', 'Stage 2a  •  Fold and lower constants in all profiles', 2),
        ):
            bottom = passes(0.20, y, 6.40, title, stage(name), columns=columns)
            if name != '2a':
                route((3.40, bottom), (3.40, bottom + 0.14))
            y = bottom + 0.14

        left, right, width = 0.20, 3.60, 3.00
        lx, rx = left + width / 2, right + width / 2
        gate = stage('G2')
        analysis = PipelineProfile.PROGRAM_ANALYSIS
        stage2c = stage('2c')
        analysis_specs = [spec for spec in stage2c if analysis in spec.profiles]
        analysis_bottom = passes(right, y, width, 'PROGRAM_ANALYSIS  •  Viewer path',
                                 analysis_specs + gate, color=BRANCH)
        panel(right, analysis_bottom + 0.13, width, 'Stop  •  Program analysis',
              ['Geometry precedes stencil extraction.'], color=BRANCH, names=False)
        lower_bottom = passes(left, y, width, 'Stage 2b  •  CODEGEN / DIAGNOSTICS',
                              stage('2b'))
        route((lx, y - 0.14), (lx, y))
        route((rx, y - 0.14), (rx, y))
        route((rx, analysis_bottom), (rx, analysis_bottom + 0.13))

        y = lower_bottom + 0.14
        stencils = [spec for spec in stage2c if analysis not in spec.profiles
                    and spec.condition == 'require_stencils']
        resolved = [spec for spec in stage2c if analysis not in spec.profiles
                    and spec.condition != 'require_stencils']
        stencils_bottom = passes(left, y, width, 'Stage 2c  •  Stencils and coverage', stencils)
        geometry_bottom = passes(right, y, width, 'Stage 2c  •  Resolve and check the map', resolved)
        route((lx, lower_bottom), (lx, y))
        route((left + width, y + 0.20), (right, y + 0.20))
        label(right + 0.12, geometry_bottom + 0.085, '▲ In-pipeline or deferred CLI geometry', size=7)

        deferred_y = stencils_bottom + 0.15
        deferred_bottom = panel(
            left, deferred_y, width, 'Deferred CODEGEN  •  CLI checks',
            ['Output mode and CBT availability'], color=BRANCH, names=False)
        route((lx, stencils_bottom), (lx, deferred_y))
        route((left + width, deferred_y + 0.18), (3.41, deferred_y + 0.18),
              (3.41, y + 0.62), (right, y + 0.62))

        gate_y = geometry_bottom + 0.18
        gate_bottom = passes(right, gate_y, width, 'Gate G2  •  Midware invariants', gate, color=GATE)
        route((right + width - 0.16, geometry_bottom), (right + width - 0.16, gate_y))
        stop_y = gate_bottom + 0.15
        stop_bottom = panel(right, stop_y, width, 'Stop  •  DIAGNOSTICS and report modes',
                            ['Diagnostics JSON, stencils, identifier mapping'], color=BRANCH, names=False)
        route((rx, gate_bottom), (rx, stop_y))

        c_y = max(gate_bottom, deferred_bottom) + 0.15
        c_bottom = passes(left, c_y, width, 'Stage 2.5  •  C-family preparation',
                          [spec for spec in STAGE25_PASS_SPECS if spec.stage == '2.5'])
        route((right, gate_y + 0.24), (3.42, gate_y + 0.24), (3.42, c_y + 0.16),
              (left + width, c_y + 0.16))
        c_gate_y = c_bottom + 0.14
        c_gate_bottom = passes(left, c_gate_y, width, 'Gate G2.5  •  Prepared AST invariants',
                               [spec for spec in STAGE25_PASS_SPECS if spec.stage == 'G2.5'],
                               color=GATE)
        route((lx, c_bottom), (lx, c_gate_y))

        fortran_y = stop_bottom + 0.18
        panel(right, fortran_y, width, 'Stage 3  •  Fortran (.f90)',
              ['Backend context from Stage 2'], color=BRANCH, names=False)
        route((right + width, gate_y + 0.23), (6.70, gate_y + 0.23),
              (6.70, fortran_y + 0.20), (right + width, fortran_y + 0.20))

        backend_y = c_gate_bottom + 0.14
        panel(left, backend_y, width, 'Stage 3  •  Highway (.cpp)',
              ['Backend context from Stage 2.5'], color=BRANCH, names=False)
        panel(right, backend_y, width, 'Stage 3  •  CUDA (.cu)',
              ['Backend context from Stage 2.5'], color=BRANCH, names=False)
        route((lx, c_gate_bottom), (lx, backend_y))
        route((left + width, c_gate_y + 0.24), (rx, c_gate_y + 0.24), (rx, backend_y))

        svg = directory / f'{BASENAME}.svg'
        fig.savefig(svg, metadata={'Title': TITLE, 'Creator': 'GeLB', 'Date': None})
        # The SVG backend leaves trailing spaces in path attributes.
        svg.write_bytes(b'\n'.join(line.rstrip() for line in svg.read_bytes().split(b'\n')))
        pdf = directory / f'{BASENAME}.pdf'
        fig.savefig(pdf,
                    metadata={'Title': TITLE, 'Creator': 'GeLB', 'Producer': 'GeLB',
                              'CreationDate': None, 'ModDate': None})
        # Mark the uncompressed PDF as binary for Git. Replace the space in
        # Matplotlib's binary header comment so the cross-reference offsets
        # and the four high bytes of the comment stay intact.
        header, comment, body = pdf.read_bytes().split(b'\n', 2)
        if not comment.startswith(b'%') or b' ' not in comment:
            raise RuntimeError('Unexpected PDF binary header comment')
        pdf.write_bytes(b'\n'.join((header, comment.replace(b' ', b'\x00', 1), body)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out-dir', type=Path, default=FIGURES)
    parser.add_argument('--check', action='store_true', help='Check existing figures without writing them')
    args = parser.parse_args()
    if args.check:
        with tempfile.TemporaryDirectory() as temporary:
            generated = Path(temporary)
            render(generated)
            mismatches = [path.name for path in sorted(generated.iterdir())
                          if not (args.out_dir / path.name).is_file()
                          or path.read_bytes() != (args.out_dir / path.name).read_bytes()]
        if mismatches:
            parser.exit(1, f"Stale pipeline figures: {', '.join(mismatches)}. "
                        "Regenerate with python scripts/gen_pipeline_flowchart.py.\n")
        print('Pipeline SVG and PDF match the pass registry')
    else:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        render(args.out_dir)


if __name__ == '__main__':
    main()
