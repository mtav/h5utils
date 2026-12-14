#!/usr/bin/env python3

"""
Unit cells with any origin and any cell vectors, from periodic MPB data.

MPB data is periodic: a point P is equivalent to P + k*a1 + l*a2 + m*a3 (k, l, m integers),
where a1, a2, a3 are the lattice vectors. This module uses that to fill a unit cell with any
origin and any cell vectors (for example the cartesian cell from (-0.5,-0.5,-0.5) to (0.5,0.5,0.5)),
whatever the lattice vectors of the data are.

.. note:: VTK numbering is in increasing X, then Y, then Z.
"""

import warnings

import h5py
import numpy
import vtk
from numpy import array, linspace, zeros
from numpy.linalg import norm
from vtk.util.numpy_support import numpy_to_vtk

from h5utils.h5utils import configure_xml_writer, h5_setupLattice


def sample_periodic_grid(data, fractional_coords, interpolation="linear"):
    """
    Sample an MPB-style periodic grid at arbitrary lattice coordinates.

    MPB logic: the data is periodic, i.e. a point P is equivalent to P + k*a1 + l*a2 + m*a3
    for any integers k, l, m. In lattice coordinates f = (f1, f2, f3) (in units of the lattice vectors),
    the grid point with index (i, j, l) of an (Nx, Ny, Nz) array is located at

    .. math:: f_1 = (i - \\lfloor N_x/2 \\rfloor)/N_x, \\quad f_2 = (j - \\lfloor N_y/2 \\rfloor)/N_y, \\quad f_3 = (l - \\lfloor N_z/2 \\rfloor)/N_z

    i.e. the lattice origin sits on grid index N//2 (checked against the MPB example files) and the
    last grid point is followed by the first one, so the endpoint is *not* duplicated.

    * data : array of shape (Nx, Ny, Nz)
    * fractional_coords : array of shape (..., 3), any real values (wrapped into the unit cell)
    * interpolation : "linear" (periodic trilinear) or "nearest"

    Returns an array of shape fractional_coords.shape[:-1].
    """
    if interpolation not in ("linear", "nearest"):
        raise ValueError(f"Unknown interpolation: {interpolation}")
    shape = numpy.array(data.shape)
    # continuous grid index
    g = numpy.asarray(fractional_coords, dtype=float) * shape + shape // 2

    if interpolation == "nearest":
        idx = numpy.rint(g).astype(int) % shape
        return data[idx[..., 0], idx[..., 1], idx[..., 2]]

    i0 = numpy.floor(g)
    t = g - i0
    i0 = i0.astype(int)
    out = numpy.zeros(g.shape[:-1])
    for dx in (0, 1):
        wx = t[..., 0] if dx else 1 - t[..., 0]
        for dy in (0, 1):
            wy = t[..., 1] if dy else 1 - t[..., 1]
            for dz in (0, 1):
                wz = t[..., 2] if dz else 1 - t[..., 2]
                idx = (i0 + numpy.array([dx, dy, dz])) % shape
                out += wx * wy * wz * data[idx[..., 0], idx[..., 1], idx[..., 2]]
    return out


def cell_is_axis_aligned(cell_vectors):
    """True if the cell vectors are along x, y, z (positive lengths), i.e. the cell is a plain box."""
    B = numpy.asarray(cell_vectors, dtype=float)
    d = numpy.diag(B)
    return bool(numpy.allclose(B, numpy.diag(d)) and numpy.all(d > 0))


def cell_points(origin, cell_vectors, resolution):
    """
    Cartesian positions of the regular grid filling a unit cell with any origin and any cell vectors:

    .. math:: P(s,t,u) = O + s\\,b_1 + t\\,b_2 + u\\,b_3, \\quad s,t,u \\in [0,1]

    * origin : O, cartesian
    * cell_vectors : 3x3 array, rows b1, b2, b3 (cartesian)
    * resolution : (Nx, Ny, Nz) points per direction, endpoints included (1 = single layer at s,t or u = 0)

    Returns an array of shape (Nx, Ny, Nz, 3).
    """
    B = numpy.asarray(cell_vectors, dtype=float)
    s = [linspace(0, 1, n) if n > 1 else array([0.0]) for n in resolution]
    S, T, U = numpy.meshgrid(*s, indexing="ij")
    return (
        numpy.asarray(origin, dtype=float)
        + S[..., None] * B[0]
        + T[..., None] * B[1]
        + U[..., None] * B[2]
    )


def resample_to_cell(
    data,
    lattice_matrix,
    origin=(0, 0, 0),
    cell_vectors=((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    resolution=(10, 10, 10),
    interpolation="linear",
):
    """
    Resample periodic lattice data onto a regular grid filling a unit cell with *any* origin and cell vectors,
    whatever the lattice vectors of the data are.

    For every point P of the cell, the lattice coordinates are :math:`f = A^{-1} P`
    (A has the lattice vectors as columns) and the value is read from the periodic data
    with :py:func:`sample_periodic_grid`, so P and P + k*a1 + l*a2 + m*a3 always give the same value.

    * data : array (Nx, Ny, Nz), MPB-style periodic grid
    * lattice_matrix : 3x3 matrix with the cartesian lattice vectors of the data as columns
    * origin, cell_vectors : the cell is {origin + s*b1 + t*b2 + u*b3, s,t,u in [0,1]},
      cell_vectors = 3x3 array with the cartesian vectors b1, b2, b3 as rows
    * resolution : (Nx, Ny, Nz) number of points of the output grid, endpoints included

    Returns an array of shape resolution, in the order of :py:func:`cell_points`.
    """
    origin = numpy.asarray(origin, dtype=float)
    B = numpy.asarray(cell_vectors, dtype=float)
    A_inv = numpy.linalg.inv(lattice_matrix)
    s = [linspace(0, 1, n) if n > 1 else array([0.0]) for n in resolution]
    S, T = numpy.meshgrid(s[0], s[1], indexing="ij")
    base = origin + S[..., None] * B[0] + T[..., None] * B[1]
    out = zeros(tuple(resolution))
    # one layer at a time, to keep the memory use low for big grids
    for k, u in enumerate(s[2]):
        out[:, :, k] = sample_periodic_grid(
            data, (base + u * B[2]) @ A_inv.T, interpolation
        )
    return out


def default_cell_resolution(
    shape, lattice_vectors, cell_vectors=((1, 0, 0), (0, 1, 0), (0, 0, 1))
):
    """
    Default output resolution for :py:func:`resample_to_cell`:
    the output grid pitch matches the finest pitch of the input grid, h = min_i(|a_i|/N_i),
    i.e. N_k = |b_k|/h + 1. 2D data (Nz=1, a3 and b3 along z) stays a single layer.
    """
    Ns = list(shape) + [1] * (3 - len(shape))
    B = numpy.asarray(cell_vectors, dtype=float)
    h = min(norm(a) / N for a, N in zip(lattice_vectors, Ns) if N > 1)
    resolution = [max(2, round(norm(b) / h) + 1) for b in B]
    if (
        Ns[2] == 1
        and numpy.allclose(lattice_vectors[2][:2], 0)
        and numpy.allclose(B[2][:2], 0)
    ):
        resolution[2] = 1
    return resolution


def _make_image_grid(origin, B, resolution):
    """vtkImageData for a cell that is a plain box along x, y, z."""
    grid = vtk.vtkImageData()
    grid.SetDimensions(*resolution)
    grid.SetOrigin(*[float(x) for x in origin])
    grid.SetSpacing(
        *[float(B[d, d]) / (n - 1) if n > 1 else 1.0 for d, n in enumerate(resolution)]
    )
    return grid


def _make_structured_grid(origin, B, resolution):
    """vtkStructuredGrid with the cartesian positions of any cell."""
    grid = vtk.vtkStructuredGrid()
    grid.SetDimensions(*resolution)
    points = vtk.vtkPoints()
    pts = cell_points(origin, B, resolution)  # (Nx,Ny,Nz,3)
    # VTK point order: x fastest
    points.SetData(numpy_to_vtk(pts.transpose(2, 1, 0, 3).reshape(-1, 3), deep=True))
    grid.SetPoints(points)
    return grid


def MPB_h5_to_unit_cell(
    h5file,
    basepath,
    total_lattice_size=None,
    requested_dataset=None,
    verbosity=0,
    cell_origin=None,
    cell_vectors=None,
    cell_resolution=None,
    interpolation="linear",
    output_format="both",
):
    """
    Convert an MPB .h5 file to files containing a unit cell with any origin and any cell vectors
    (default: the cartesian cell from (-0.5,-0.5,-0.5) to (0.5,0.5,0.5)), no matter what the lattice vectors of the data are.

    Uses the MPB periodicity logic, P ~ P + k*a1 + l*a2 + m*a3 (k, l, m integers),
    see :py:func:`resample_to_cell`. Writes ``basepath + ".cell.vts"`` (structured grid, works for any cell)
    and, if the cell is a plain box along x, y, z, also ``basepath + ".cell.vti"`` (image data).

    * cell_origin : cartesian position of the cell origin. Default: the cell is centered on the cartesian
      origin, i.e. the lower corner is``-0.5*(b1+b2+b3)`` (without the vectors of single-layer directions, so 2D data stays at z=0).
    * cell_vectors : 3x3 array, rows = cartesian cell vectors b1, b2, b3. Default: identity.
    * cell_resolution : (Nx, Ny, Nz) of the output grid. Default: same pitch as the input grid.
    * interpolation : "linear" or "nearest"
    * output_format : "both" (.vts, plus .vti when the cell is a box along x, y, z), "vts" or "vti"
      (only possible for a box along x, y, z)
    """
    if output_format not in ("both", "vts", "vti"):
        raise ValueError(f"Unknown output_format: {output_format}")
    requested_dataset = requested_dataset or []
    B = (
        numpy.eye(3)
        if cell_vectors is None
        else numpy.asarray(cell_vectors, dtype=float)
    )
    if B.shape != (3, 3) or abs(numpy.linalg.det(B)) <= 1e-12 * numpy.prod(
        norm(B, axis=1)
    ):
        raise ValueError(f"Degenerate or invalid cell vectors:\n{B}")
    axis_aligned = cell_is_axis_aligned(B)
    if output_format == "vti" and not axis_aligned:
        raise ValueError(
            "vti output needs a cell that is a box along x, y, z (positive diagonal cell vectors), use vts."
        )
    with h5py.File(h5file, "r") as HDF5_file_object:
        print("Reading from " + h5file)
        mylattice, complete_dataset_list = h5_setupLattice(
            HDF5_file_object, total_lattice_size, requested_dataset
        )
        if any(m in HDF5_file_object for m in ("xmesh", "ymesh", "zmesh")):
            warnings.warn(
                "x/y/zmesh found in the file: the unit cell assumes a uniform MPB-style grid and ignores them."
            )
        dataset_list = requested_dataset if requested_dataset else complete_dataset_list
        A = mylattice.getLatticeMatrix()
        shape = tuple(mylattice.getResolution())
        if cell_resolution is None:
            cell_resolution = default_cell_resolution(
                shape, mylattice.getLatticeVectors(), B
            )
        cell_resolution = [int(n) for n in cell_resolution]
        if cell_origin is None:
            # Center the cell on the cartesian origin, i.e. make the lower corner -0.5*(b1+b2+b3).
            # A single-layer direction (e.g. 2D data) stays at 0 instead of moving to -0.5*b.
            cell_origin = -0.5 * sum(
                (B[k] for k in range(3) if cell_resolution[k] > 1), numpy.zeros(3)
            )
        print(
            f"unit cell: origin = {list(cell_origin)}, vectors = {B.tolist()}, resolution = {cell_resolution}"
        )

        # (writer, grid) for each requested output file
        outputs = []
        if output_format in ("both", "vts"):
            outputs.append(
                (
                    configure_xml_writer(vtk.vtkXMLStructuredGridWriter()),
                    _make_structured_grid(cell_origin, B, cell_resolution),
                )
            )
        if output_format in ("both", "vti") and axis_aligned:
            outputs.append(
                (
                    configure_xml_writer(vtk.vtkXMLImageDataWriter()),
                    _make_image_grid(cell_origin, B, cell_resolution),
                )
            )

        active_scalars = (
            "data" if "data" in dataset_list else next(iter(dataset_list), None)
        )
        for key in dataset_list:
            print(f"key = {key}")
            data = HDF5_file_object[key][...].reshape(shape)  # 2D -> (Nx, Ny, 1)
            cell = resample_to_cell(
                data, A, cell_origin, B, cell_resolution, interpolation
            )
            vtk_data = numpy_to_vtk(cell.flatten(order="F"), deep=True)  # x fastest
            vtk_data.SetName(key)
            for _, grid in outputs:
                grid.GetPointData().AddArray(vtk_data)

        for writer, grid in outputs:
            if active_scalars is not None:
                grid.GetPointData().SetActiveScalars(active_scalars)
            writer.SetInputData(grid)
            outfile = basepath + ".cell." + writer.GetDefaultFileExtension()
            writer.SetFileName(outfile)
            writer.Write()
            print(f"Written {outfile}")
