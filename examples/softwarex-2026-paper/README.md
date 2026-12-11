# SoftwareX 2026 paper examples

Pinned copies of every GeLB program referenced in the SoftwareX paper
*"GeLB: A Domain-Specific Language and Compiler for Lattice Boltzmann
Simulations"* (Chirila & Lohmann, 2026), plus the two programs written
specifically for the paper's Section 3 ("Illustrative examples").
The copies freeze what the paper describes; the canonical, maintained
versions of the Section 3.1 programs and of
`rayleigh_benard_2d_mrt.gelb` live in `examples/lbm/2d/`.

All commands below are run from the repo root.

## Section 3.1 — Taylor–Green vortex (accuracy + performance)

| File | Used for |
|------|----------|
| `taylor_green_vortex_2d_bgk.gelb` | convergence figure (BGK rows), performance table rows, TGV-2D row of the lbmpy table, appendix listing |
| `taylor_green_vortex_2d_mrt.gelb` | convergence figure (MRT rows) |
| `poiseuille_flow_2d_mrt.gelb` | convergence figure (Poiseuille rows) |
| `lid_driven_cavity_2d_bgk.gelb` | performance table rows, LDC-2D row of the lbmpy table (the benchmarked program is the canonical `examples/lbm/2d/` file, which has the same code as this copy with the `Hydro` gauge placed before the wall dynamics and different comments) |

```sh
# convergence data: prints the L2-error tables the figure is drawn from
# and plots them (the figure's Taylor-Green rows stop at N = 128):
uv run python scripts/validate_analytical.py -o tgv_convergence.png \
    --cases taylor_green_bgk taylor_green_mrt --resolutions 16 32 64 128
# the Poiseuille sweep is the long one: NY = 256 alone is 24 million steps,
# about 6 minutes on 16 CPU cores and 18 on 4.
uv run python scripts/validate_analytical.py -o poiseuille_convergence.png \
    --cases poiseuille --resolutions 16 32 64 128 256
# lbmpy table: see docs/benchmarks/lbmpy_reproduction.md for the full recipe
# (three grid sizes, fast-math on both sides); in short:
scripts/install_lbmpy.sh --prefix <dir>
<dir>/venv/bin/python scripts/benchmark_lbmpy_tgv.py --domain-size 512
<dir>/venv/bin/python scripts/benchmark_lbmpy_ldc.py --domain-size 512
gelb-run -b cpu_highway -F -n 5000 -w 5000 -D N=512 -D NU=0.063 \
    examples/lbm/2d/taylor_green_vortex_2d_bgk.gelb
gelb-run -b cpu_highway -F -n 5000 -w 5000 -D N=512 \
    examples/lbm/2d/lid_driven_cavity_2d_bgk.gelb
```

Note: the commands above run the canonical programs under
`examples/lbm/2d/`; the copies here are archival pins (pinned 2026-08-16,
identical up to ASCII-normalized punctuation in comments, except for the
lid-driven cavity as noted in the table).

The `terse/` subfolder holds print-compact twins of the programs the
paper actually typesets (comments/whitespace condensed, code
token-identical — see `terse/README.md`); the paper's printed listings
are byte-identical to those.

## Section 3.2 — Rayleigh–Bénard convection

| File | Used for |
|------|----------|
| `rayleigh_benard_2d_bgk.gelb` | appendix listing; seeded with the same delta-plus-noise initial condition as the MRT program, so it convects at the same Ra |
| `rayleigh_benard_2d_mrt.gelb` | Listing 1 (collision dynamic excerpt), temperature-snapshot figure, `find_ra_critical.py` |

```sh
# snapshot figure data (Ra = 1e4, six convection cells):
gelb-run -b cpu_highway -n 400000 -w 100000 \
    examples/softwarex-2026-paper/rayleigh_benard_2d_mrt.gelb
# critical-Rayleigh bracketing:
uv run python scripts/find_ra_critical.py --backend cpu
```

## Section 3.3 — Kármán vortex streets: cylinder + Madeira

Both programs share the same numerics and boundary treatment: D2Q9 BGK,
Zou–He velocity inlet along the top row, zero-gradient outflow along
the bottom row, periodic east–west boundaries, half-way bounce-back on
the obstacle ring. Flow runs top → bottom in both, so the island keeps its
normal map orientation (north up) and the street trails SSW as in the
satellite images. See the header comments in each program for the
physics rationale (atmospheric vs. oceanic wake, Reynolds numbers).

| File | Used for |
|------|----------|
| `flow_past_cylinder_2d_bgk_zouhe.gelb` | figure panel (a) — validation anchor, Re = 150 |
| `flow_past_madeira_2d_bgk_zouhe.gelb` | figure panel (b) — real coastline, Re = 300 |
| `gen_flow_past_madeira.py` | regenerates the Madeira program from ETOPO 2022 bathymetry |

```sh
gelb-run -b cpu_highway -n 200000 -w 10000 \
    examples/softwarex-2026-paper/flow_past_cylinder_2d_bgk_zouhe.gelb
gelb-run -b cpu_highway -n 250000 -w 10000 \
    examples/softwarex-2026-paper/flow_past_madeira_2d_bgk_zouhe.gelb
```

The Madeira program is committed as generated; rerun the generator only
to change parameters. It needs `madeira_etopo2022.tif` (~4 MB, not
committed), downloadable via:

```sh
curl "https://gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics/DEM_all/ImageServer/exportImage?bbox=-17.60,32.30,-16.50,33.20&bboxSR=4326&size=1056,864&format=tiff&pixelType=F32&noData=&interpolation=RSP_BilinearInterpolation&f=image" \
     -o madeira_etopo2022.tif
```

## Figures

The Colab notebooks in [`colab/`](../../colab/) reproduce the paper's
Section 3 figures in the browser, from these programs and with the
paper's step counts: `paper_s3_1_convergence.ipynb` (Section 3.1),
`paper_s3_2_rayleigh_benard.ipynb` (3.2) and
`paper_s3_3_karman_streets.ipynb` (3.3, on a GPU runtime).
