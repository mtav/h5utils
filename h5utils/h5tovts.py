#!/usr/bin/env python3

"""
Module providing the h5tovts function.

It can be used as is or via the console entry point defined in pyproject.toml.

It works with vtk 6.1.0, i.e. the python-vtk6 package on Debian-based distros.

Last successful test using:
  * Ubuntu 20.10
  * python3-vtk7   7.1.1+dfsg2-4ubuntu4 amd64

.. todo:: Add vtk version checker + eventual multiversion support.
"""

import argparse
import os
import sys
import warnings

import h5py
import numpy
import vtk

from h5utils import h5utils
from h5utils.h5utils import (
    BFDTD_h5_to_vts,
    MPB_h5tovts,
    h5_getDataSets,
)
from h5utils.unit_cell import MPB_h5_to_unit_cell, cell_is_axis_aligned


def h5tovts_parse_args(args):
    """
    Argument parser for *h5tovts*. The output of this function can be passed to :py:func:`h5tovts`.
    """

    parser = argparse.ArgumentParser(
        description="Convert HDF5 files created by MPB, MEEP or BFDTD  to .vts and .vti files files."
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        dest="verbosity",
        default=0,
        help="verbosity level",
    )

    parser.add_argument("h5file", action="store", help="input HDF5 file", nargs="+")

    # .. todo:: Remove python 2 support to simplify code?
    parser.add_argument(
        "--single-h5file",
        action="store_true",
        help="""If this option is given, all h5file arguments
                        passed are merged together into a single file,
                        i.e. "h5tovts.py a b c.h5" will try to open "a b c.h5".
                        This has been added to deal with spaces in filenames,
                        something python2 has trouble with.""",
    )
    # parser.add_argument('vtsfile', action="store", help='output .vts file', nargs='?')
    # parser.add_argument('-b','--basepath', action="store", default=None,
    #  help='basepath for output files')
    parser.add_argument(
        "-s",
        "--suffix",
        action="store",
        default="",
        help="additional suffix for output files",
    )

    # .. todo:: Auto-detect size for MEEP output? + Add examples in documentation.
    parser.add_argument(
        "--size",
        nargs=3,
        type=float,
        default=None,
        help="""lattice size (only used for .h5 files without lattice vectors,
                        i.e. MEEP output, not for MPB output.)""",
    )
    parser.add_argument(
        "-d",
        "--dataset",
        help="use dataset <name> in the input files (default: first dataset)",
        metavar="name",
        nargs="+",
        default=[],
    )

    parser.add_argument(
        "--bfdtd", action="store_true", help="HDF5 file is in the BFDTD format"
    )
    parser.add_argument("-l", "--list", action="store_true", help="list contents only")

    parser.add_argument(
        "--double", action="store_true", help="Use Double instead of Float."
    )
    parser.add_argument(
        "--vtk-data-mode",
        choices=["default", "appended", "binary", "ascii"],
        default="binary",
        help="""XML data layout of the output files: binary (inline base64), appended or ascii.
                        Default: binary, which older ParaView versions (e.g. 5.11) can read, unlike appended.
                        "default" leaves the choice to the installed VTK version.""",
    )
    parser.add_argument(
        "--vtk-compression",
        choices=["default", "zlib", "none"],
        default="default",
        help="compression of the binary/appended data (default: the VTK default, i.e. zlib).",
    )
    parser.add_argument(
        "--real-units",
        action="store_true",
        help="""Use "real units",
                        i.e. multiply by epsilon0/mu0 for energy densities.""",
    )

    # .. todo:: Document range options better.
    parser.add_argument("--x-range", default=[0, 1], type=float, nargs=2)
    parser.add_argument("--y-range", default=[0, 1], type=float, nargs=2)
    parser.add_argument("--z-range", default=[0, 1], type=float, nargs=2)

    # .. todo:: Check if documentation is correct regarding .vti output.
    # .. todo:: Add some preset unit-cells, like the one for woodpiles, or allow configuration files for it?.
    # .. todo:: Facilitate use of h5tovts as a module by other python scripts.
    parser.add_argument(
        "--cartesian-cell",
        "--unit-cell",
        dest="cartesian_cell",
        action="store_true",
        help="""Instead of the usual .vts/.vti output in lattice coordinates, write a unit cell
                        with any origin and any cell vectors (periodicity: P ~ P + k*a1 + l*a2 + m*a3),
                        whatever the lattice vectors of the data are. By default the cartesian cell from
                        (-0.5,-0.5,-0.5) to (0.5,0.5,0.5). Output: <basename>.cell.vts, plus <basename>.cell.vti if the
                        cell is a plain box along x, y, z (see --cell-format).""",
    )
    parser.add_argument(
        "--cell-origin",
        nargs=3,
        type=float,
        default=None,
        metavar=("X", "Y", "Z"),
        help="""cartesian cell origin (with --cartesian-cell). Default: the cell is centered on
                        the cartesian origin, i.e. the lower corner is -0.5*(b1+b2+b3), which is -0.5 -0.5 -0.5 for the default
                        1 1 1 cell (2D data stays at z=0). Use \"--cell-origin 0 0 0\" for a cell starting at the origin.""",
    )
    parser.add_argument(
        "--cell-size",
        nargs=3,
        type=float,
        default=None,
        metavar=("LX", "LY", "LZ"),
        help="size of a box cell along x, y, z (with --cartesian-cell, default: 1 1 1). Same as --cell-vectors LX 0 0 0 LY 0 0 0 LZ.",
    )
    # .. todo:: Split into separate flags, so less numbers need to be entered if only some vectors are entered? Or defaults for missing values?
    # .. todo:: Should the vectors be named a1,a2,a3 for consistency? Or similar? (different from MPB lattice)
    parser.add_argument(
        "--cell-vectors",
        nargs=9,
        type=float,
        default=None,
        metavar=("B1X", "B1Y", "B1Z", "B2X", "B2Y", "B2Z", "B3X", "B3Y", "B3Z"),
        help="""cartesian vectors b1 b2 b3 of the cell (with --cartesian-cell): the cell is
                        origin + s*b1 + t*b2 + u*b3 with s,t,u in [0,1]. Any vectors can be used,
                        e.g. rotated or non-orthogonal ones. Excludes --cell-size.""",
    )
    # .. todo:: Add examples to documentation.
    parser.add_argument(
        "--cell-format",
        choices=["both", "vts", "vti"],
        default="both",
        help="""output of --cartesian-cell: both = .cell.vts, plus .cell.vti when the cell is a box along
                        x, y, z (default); vts = only .cell.vts; vti = only .cell.vti (needs a box along x, y, z).""",
    )
    # .. todo:: Should default cell resolution scale based on cell size?
    parser.add_argument(
        "--cell-resolution",
        nargs=3,
        type=int,
        default=None,
        metavar=("NX", "NY", "NZ"),
        help="number of points of the cartesian cell (default: same pitch as the input grid)",
    )
    # .. todo:: Add example to documentation.
    parser.add_argument(
        "--interpolation",
        choices=["linear", "nearest"],
        default="linear",
        help="interpolation used for --cartesian-cell (default: linear)",
    )

    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="Just do a dry/test-run."
    )

    arguments = parser.parse_args(args)

    # Handle conflicting options.
    # .. todo:: Could this not be done using argparse exclusive options?
    if arguments.cartesian_cell and arguments.bfdtd:
        parser.error("--cartesian-cell only supports MPB files (not --bfdtd).")
    # .. todo:: Could this not be done using argparse exclusive options?
    if arguments.cell_size is not None and arguments.cell_vectors is not None:
        parser.error("--cell-size and --cell-vectors cannot be used together.")

    # Post-process cell vectors arguments:
    if arguments.cell_vectors is not None:
        cell_vectors = numpy.array(arguments.cell_vectors, dtype=float).reshape(3, 3)
    else:
        cell_vectors = numpy.diag(arguments.cell_size or [1, 1, 1]).astype(float)
    # Check that cell-volume is non-zero:
    if abs(numpy.linalg.det(cell_vectors)) <= 1e-12 * numpy.prod(
        numpy.linalg.norm(cell_vectors, axis=1)
    ):
        parser.error(f"degenerate cell vectors (zero volume):\n{cell_vectors}")
    arguments.cell_vectors = cell_vectors

    # Extra check for VTI output.
    if arguments.cell_format == "vti" and not cell_is_axis_aligned(cell_vectors):
        parser.error(
            "--cell-format vti needs a cell that is a box along x, y, z (i.e. of the form [Lx,0,0], [0,Ly,0], [0,0,Lz])."
        )
    print(arguments)
    return arguments


def h5tovts(arguments):
    """
    *h5tovts* argument processing function.
    The arguments can be generated by :py:func:`h5tovts_parse_args`.

    .. todo:: converting .prn to unstructured .h5 would increase conversion speed
      (and then of course direct .prn to .vts conversion and/or C++ code)
    """

    if arguments.verbosity > 0:
        print("---------")
        print(arguments)
        print("---------")

    # if not len(sys.argv) > 1:
    # parser.print_help()
    # else:
    # if arguments.basepath is None:
    # arguments.basepath = os.path.splitext(arguments.h5file)[0]
    if arguments.double:
        h5utils.vtkScalarArray = vtk.vtkDoubleArray

    h5utils.vtk_xml_writer_options["data_mode"] = getattr(
        arguments, "vtk_data_mode", "binary"
    )
    h5utils.vtk_xml_writer_options["compression"] = getattr(
        arguments, "vtk_compression", "default"
    )

    if arguments.single_h5file:
        arguments.h5file = [" ".join(arguments.h5file)]

    for h5file in arguments.h5file:
        if not os.path.exists(h5file):
            warnings.warn(f"Error: File not found: {h5file}")
            warnings.warn(
                """If the filename contains spaces, simply use the --single-h5file option
              (for a single input file).
              For multiple files, use escaped double quotes,
              i.e. \"a b c\", or even \"" if there are parentheses, etc."""
            )
            continue

        basepath = os.path.splitext(h5file)[0] + arguments.suffix
        if arguments.list:
            with h5py.File(h5file, "r") as hdf5_file_object:
                h5_getDataSets(hdf5_file_object)
        else:
            if arguments.cartesian_cell:
                print(f"==> {h5file} -> {basepath}.cell.vts and/or {basepath}.cell.vti")
            else:
                print(f"==> {h5file} -> {basepath}.vts and/or {basepath}.vti")
            # .. todo:: might be worth switching to a class/object to reduce argument length?
            if arguments.cartesian_cell:
                MPB_h5_to_unit_cell(
                    h5file,
                    basepath,
                    arguments.size,
                    arguments.dataset,
                    arguments.verbosity,
                    arguments.cell_origin,
                    arguments.cell_vectors,
                    arguments.cell_resolution,
                    arguments.interpolation,
                    arguments.cell_format,
                )
            elif arguments.bfdtd:
                BFDTD_h5_to_vts(
                    h5file,
                    basepath,
                    arguments.size,
                    arguments.dataset,
                    arguments.verbosity,
                    arguments.x_range,
                    arguments.y_range,
                    arguments.z_range,
                    arguments.real_units,
                    arguments.dry_run,
                )
            else:
                MPB_h5tovts(
                    h5file,
                    basepath,
                    arguments.size,
                    arguments.dataset,
                    arguments.verbosity,
                )


def main():
    """main function, used as console entry point in pyproject.toml"""
    return h5tovts(h5tovts_parse_args(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
