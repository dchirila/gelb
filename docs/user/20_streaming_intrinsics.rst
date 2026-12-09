=========================
Streaming and bounce-back
=========================

Streaming moves populations along the discrete velocity links.
``upstream_dfs`` gathers populations into a fluid cell.
``bounce_back_dfs`` gathers populations into a wall cell and reverses
their directions. The fluid then pulls them back on its next step.

Reading a distribution function
===============================

Let ``E[i]`` be the velocity of DF slot ``i`` and ``opp(i)`` the slot
whose velocity is ``-E[i]``. For a D2Q9 set ordered rest, east, north,
west, south, northeast, northwest, southwest, southeast, the opposite
slots are ``{0, 3, 4, 1, 2, 7, 8, 5, 6}``. The rest slot is its own
opposite.

Each row below gives the read that fills output element ``i``. Use the
current cell's coordinates in order.

.. list-table::
   :header-rows: 1
   :widths: 10 43 47

   * - Grid
     - ``upstream_dfs`` pull
     - ``bounce_back_dfs`` reflection
   * - 1-D
     - ``f.in[x - EX[i] | i]``
     - ``f.in[x + EX[i] | opp(i)]``
   * - 2-D
     - ``f.in[x - EX[i], y - EY[i] | i]``
     - ``f.in[x + EX[i], y + EY[i] | opp(i)]``
   * - 3-D
     - ``f.in[x - EX[i], y - EY[i], z - EZ[i] | i]``
     - ``f.in[x + EX[i], y + EY[i], z + EZ[i] | opp(i)]``

Pass ``EX`` in 1-D, ``{EX, EY}`` in 2-D, and ``{EX, EY, EZ}`` in 3-D.
Each component is a one-dimensional array of length ``Q`` declared in
``global_constants``. Integer and real widths may be mixed, but every
component must have an integral value. Bounce-back requires an opposite
for every velocity. Both calls return ``array[T, Q]``, where ``T`` is the
lattice element type.

Pull streaming
--------------

A pull keeps the slot number and reads one velocity step upstream.
Periodic axes wrap. If a painted cell's pull would leave a non-periodic
axis, the compiler points to the offending access.

.. figure:: figures/20_pull_streaming.*
   :align: center
   :width: 94%
   :alt: D2Q9 upstream pulls into a cell, including a wrap at the left edge.

   Each arrow brings slot ``i`` from the neighbour at ``(x,y) - E[i]``
   into slot ``i`` of the destination. At ``x = 0``, the east-going
   population comes from the rightmost column.

Full-way bounce-back
--------------------

The wall reads incoming slot ``opp(i)`` from the neighbour in direction
``i`` and writes that value to its own outgoing slot ``i``. After the
buffer swap, the fluid neighbour pulls that same slot back. This
full-way rule places the effective wall halfway between the wall and
fluid cells.

A link that leaves the non-periodic grid in any coordinate reads
``opp(i)`` from the wall cell itself, with all coordinates held fixed.
No fluid cell pulls that outward slot along the missing link.
A masked solid interior also works behind a bounce-back layer:
masked DFs start at zero in both buffers, and members with no
initializer or dynamic block keep those zeros. Wall reads into that
solid interior contribute zero.

.. figure:: figures/20_fullway_bounce_back.*
   :align: center
   :width: 94%
   :alt: Full-way reflection at a wall, with a self-read on a link outside the grid.

   A wall update reads downward slot 4 from the fluid and stores it in
   upward slot 2. At the next update the fluid pulls slot 2 from the
   wall. The outward link at the domain edge uses a wall self-read.

Where to use the calls
======================

Use either intrinsic in a dynamic or gauge block. The compiler reports a
source location for calls in an initializer, user function, or global
constant declaration. In a dynamic block a call can be the whole
right-hand side of a lattice store. The array can also participate in
arithmetic, casts, comparisons, destructuring, or expressions beside
inline array literals, and can be read in a gauge.

For collide-and-stream, bind the pull in the dynamic block and reuse
``fIn`` for moments and collision. The bound pull has the same values
as a direct call. Two written calls read twice.

.. code-block:: gelb

    array[real, 9] fIn = upstream_dfs(f, x, y, {EX, EY});

Two equivalent D2Q9 programs
============================

Both programs use periodic ``x``, with bounce-back rows at the bottom
and top in non-periodic ``y``. The initial value identifies the slot,
row and column, so the comparisons exercise distinct cardinal and
diagonal populations, wraps, and reflections. There is no collision.
The gauge writes all nine populations, including those at the walls.

With the intrinsics
-------------------

.. code-block:: gelb

    simulation_description("D2Q9 streaming between walls");

    global_constants {
        const int NX = 64;
        const int NY = 8;
        const array[real, 9] BASE = {0.0, 1024.0, 2048.0, 3072.0, 4096.0,
                                          5120.0, 6144.0, 7168.0, 8192.0};
        const array[int, 9] EX = {0, 1, 0, -1, 0, 1, -1, -1, 1};
        const array[int, 9] EY = {0, 0, 1, 0, -1, 1, 1, -1, -1};
    }
    lattices { lattice f(2, 9, real, {NX, NY}, {true, false}); }

    initializer Init { f.out[x, y | :] = BASE + real(x + NX * y); }

    dynamic Pull { f.out[x, y | :] = upstream_dfs(f, x, y, {EX, EY}); }
    dynamic Reflect { f.out[x, y | :] = bounce_back_dfs(f, x, y, {EX, EY}); }

    gauge Populations -> (real p0, real p1, real p2, real p3, real p4,
                          real p5, real p6, real p7, real p8) {
        p0 = f.in[x, y | 0];
        p1 = f.in[x, y | 1];
        p2 = f.in[x, y | 2];
        p3 = f.in[x, y | 3];
        p4 = f.in[x, y | 4];
        p5 = f.in[x, y | 5];
        p6 = f.in[x, y | 6];
        p7 = f.in[x, y | 7];
        p8 = f.in[x, y | 8];
    }

    node_classes {
        node_class FLUID(Init, Pull, Populations);
        node_class WALL(Init, Reflect, Populations);
    }
    geometry {
        nodes[:, :] = FLUID;
        nodes[:, 0] = WALL;
        nodes[:, NY - 1] = WALL;
    }

With explicit reads
-------------------

The wall blocks differ only in which links leave the grid. Here those
slots read at ``(x, y)``, even when the link is diagonal.

.. code-block:: gelb

    simulation_description("D2Q9 streaming between walls");

    global_constants {
        const int NX = 64;
        const int NY = 8;
        const array[real, 9] BASE = {0.0, 1024.0, 2048.0, 3072.0, 4096.0,
                                          5120.0, 6144.0, 7168.0, 8192.0};
    }
    lattices { lattice f(2, 9, real, {NX, NY}, {true, false}); }

    initializer Init { f.out[x, y | :] = BASE + real(x + NX * y); }

    dynamic Pull {
        f.out[x, y | 0] = f.in[x, y | 0];
        f.out[x, y | 1] = f.in[x - 1, y | 1];
        f.out[x, y | 2] = f.in[x, y - 1 | 2];
        f.out[x, y | 3] = f.in[x + 1, y | 3];
        f.out[x, y | 4] = f.in[x, y + 1 | 4];
        f.out[x, y | 5] = f.in[x - 1, y - 1 | 5];
        f.out[x, y | 6] = f.in[x + 1, y - 1 | 6];
        f.out[x, y | 7] = f.in[x + 1, y + 1 | 7];
        f.out[x, y | 8] = f.in[x - 1, y + 1 | 8];
    }

    dynamic Bottom {
        f.out[x, y | 0] = f.in[x, y | 0];
        f.out[x, y | 1] = f.in[x + 1, y | 3];
        f.out[x, y | 2] = f.in[x, y + 1 | 4];
        f.out[x, y | 3] = f.in[x - 1, y | 1];
        f.out[x, y | 4] = f.in[x, y | 2]; // link leaves the grid
        f.out[x, y | 5] = f.in[x + 1, y + 1 | 7];
        f.out[x, y | 6] = f.in[x - 1, y + 1 | 8];
        f.out[x, y | 7] = f.in[x, y | 5]; // link leaves the grid
        f.out[x, y | 8] = f.in[x, y | 6]; // link leaves the grid
    }

    dynamic Top {
        f.out[x, y | 0] = f.in[x, y | 0];
        f.out[x, y | 1] = f.in[x + 1, y | 3];
        f.out[x, y | 2] = f.in[x, y | 4]; // link leaves the grid
        f.out[x, y | 3] = f.in[x - 1, y | 1];
        f.out[x, y | 4] = f.in[x, y - 1 | 2];
        f.out[x, y | 5] = f.in[x, y | 7]; // link leaves the grid
        f.out[x, y | 6] = f.in[x, y | 8]; // link leaves the grid
        f.out[x, y | 7] = f.in[x - 1, y - 1 | 5];
        f.out[x, y | 8] = f.in[x + 1, y - 1 | 6];
    }

    gauge Populations -> (real p0, real p1, real p2, real p3, real p4,
                          real p5, real p6, real p7, real p8) {
        p0 = f.in[x, y | 0];
        p1 = f.in[x, y | 1];
        p2 = f.in[x, y | 2];
        p3 = f.in[x, y | 3];
        p4 = f.in[x, y | 4];
        p5 = f.in[x, y | 5];
        p6 = f.in[x, y | 6];
        p7 = f.in[x, y | 7];
        p8 = f.in[x, y | 8];
    }

    node_classes {
        node_class FLUID(Init, Pull, Populations);
        node_class BOTTOM(Init, Bottom, Populations);
        node_class TOP(Init, Top, Populations);
    }
    geometry {
        nodes[:, :] = FLUID;
        nodes[:, 0] = BOTTOM;
        nodes[:, NY - 1] = TOP;
    }

Save the blocks as ``intrinsic.gelb`` and ``explicit.gelb``, and run each
for four steps in a separate directory:

.. code-block:: bash

    gelb-run -n 4 -w 1 intrinsic.gelb
    gelb-run -n 4 -w 1 explicit.gelb

The two programs give bit-for-bit identical NetCDF fields on Fortran,
on Highway in SoA, AoS and CBT, and on CUDA, with both default and
``--strict-fp`` builds. The comparison includes the initial record and
all four updates, with every population checked at every cell.
