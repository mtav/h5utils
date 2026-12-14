#!/usr/bin/env python3

"""
This module provides various utilities to work with the HDF5 format (and the VTK formats).

Automatic documentation cannot be generated at the moment, since we use python3 by default.

This script only runs with python2 because the python VTK module is not yet fully ported to python3.

.. note:: VTK numbering is in increasing X, then Y, then Z.

.. todo:: Use virtual void vtkSTLReader::MergingOff() 	[virtual] - Turn on/off merging of points/triangles.
.. todo:: Read in multiple separate STL files.
"""

import os
import time

import h5py
import numpy
import vtk
from numpy import array, linspace, sqrt, zeros
from numpy.linalg import norm
from vtk.util.numpy_support import numpy_to_vtk

from h5utils import constants

# This value can be changed by the user for the whole module to change data precision.
vtkScalarArray = vtk.vtkFloatArray
# vtkScalarArray = vtk.vtkDoubleArray

# XML writer settings, applied by configure_xml_writer() to every .vts/.vti/.vtr writer.
# They can be changed by the user for the whole module (h5tovts sets them from --vtk-data-mode/--vtk-compression).
# Inline "binary" data is the default because older ParaView versions (e.g. 5.11) cannot read the "appended" layout.
vtk_xml_writer_options = {"data_mode": "binary", "compression": "default"}


def configure_xml_writer(writer, data_mode=None, compression=None):
    """
    Apply the XML writer settings to a vtkXMLWriter-derived *writer* and return it.

    * data_mode : "binary" (inline base64), "appended", "ascii", or "default" (leave the choice to the installed VTK, normally "appended").
    * compression : "default" (leave the VTK default), "zlib" or "none". Ignored for "ascii".

    Older readers (e.g. the VTK 9.2 inside ParaView 5.11) fail on the default "appended" layout
    but read ``data_mode="binary"`` (inline base64 data) fine, with or without compression.
    With ``compression="none"`` the header type is also pinned to UInt32, which every VTK/ParaView version reads.
    """
    if data_mode is None:
        data_mode = vtk_xml_writer_options["data_mode"]
    if compression is None:
        compression = vtk_xml_writer_options["compression"]

    if data_mode == "ascii":
        writer.SetDataModeToAscii()
    elif data_mode == "binary":
        writer.SetDataModeToBinary()
    elif data_mode == "appended":
        writer.SetDataModeToAppended()
    elif data_mode != "default":
        raise ValueError(f"Unknown VTK data mode: {data_mode!r}")

    if compression == "none":
        writer.SetCompressor(None)
    elif compression == "zlib":
        writer.SetCompressorTypeToZLib()
    elif compression != "default":
        raise ValueError(f"Unknown VTK compression: {compression!r}")

    if data_mode == "binary" and compression == "none":
        # UInt32 headers are what old readers expect (newer VTK can default to UInt64 for large data).
        writer.SetHeaderTypeToUInt32()
    return writer


class Lattice:
    """
    The lattice class is normally used only for the geometry-lattice variable, and specifies the three lattice directions of the crystal and the lengths of the corresponding lattice vectors.

    lattice
        Properties:

    basis1, basis2, basis3 [vector3]
        The three lattice directions of the crystal, specified in the cartesian basis. The lengths of these vectors are ignored--only their directions matter. The lengths are determined by the basis-size property, below. These vectors are then used as a basis for all other 3-vectors in the ctl file. They default to the x, y, and z directions, respectively.

    basis-size [vector3]
        The components of basis-size are the lengths of the three basis vectors, respectively. They default to unit lengths.

    size [vector3]
        The size of the lattice (i.e. the length of the lattice vectors Ri, in which the crystal is periodic) in units of the basis vectors. Thus, the actual lengths of the lattice vectors are given by the components of size multiplied by the components of basis-size. (Alternatively, you can think of size as the vector between opposite corners of the primitive cell, specified in the lattice basis.) Defaults to unit lengths.

    resolution [number or vector3]
        Specifies the computational grid resolution, in pixels per lattice unit (a lattice unit is one basis vector in a given direction).
        If resolution is a vector3, then specifies a different resolution for each direction;
        otherwise the resolution is uniform.
        (The grid size is then the product of the lattice size and the resolution, rounded up to the next positive integer.)
        Defaults to 10.

    If any dimension has the special size no-size, then the dimensionality of the problem is reduced by one; strictly speaking, the dielectric function is taken to be uniform along that dimension. (In this case, the no-size dimension should generally be orthogonal to the other dimensions.)

    .. todo:: This class still needs some work. But works to currently store necessary variables. Use with care.
    .. todo:: merge somehow with BFDTD meshing classes? (need proper definition for resolution, etc)
    """

    def __init__(self):
        """Constructor"""
        self.basis1 = array([1, 0, 0])
        self.basis2 = array([0, 1, 0])
        self.basis3 = array([0, 0, 1])
        self.basis_size = array([1, 1, 1])
        self.size = array([1, 1, 1])

        self.xmesh = [0, 1]
        self.ymesh = [0, 1]
        self.zmesh = [0, 1]
        self.setResolution(10, 10, 10)

    def __str__(self):
        """str constructor, used to print the object instance."""
        ret = "lattice:\n"
        ret += f"  basis1 = {self.basis1}\n"
        ret += f"  basis2 = {self.basis2}\n"
        ret += f"  basis3 = {self.basis3}\n"
        ret += f"  basis_size = {self.basis_size}\n"
        ret += f"  size = {self.size}"
        return ret

    def getLatticeVectors(self):
        """Return lattice vectors"""
        a1 = self.size[0] * self.basis_size[0] * self.basis1 / norm(self.basis1)
        a2 = self.size[1] * self.basis_size[1] * self.basis2 / norm(self.basis2)
        a3 = self.size[2] * self.basis_size[2] * self.basis3 / norm(self.basis3)
        return (a1, a2, a3)

    def getLatticeMatrix(self):
        """
        Return the 3x3 matrix :math:`A = [a_1\\ a_2\\ a_3]` whose *columns* are the (cartesian) lattice vectors.

        A point with lattice coordinates :math:`f` is at cartesian position :math:`P = A f`.
        """
        return numpy.column_stack(self.getLatticeVectors())

    def cartesianToFractional(self, points):
        """
        Convert cartesian coordinates to lattice (fractional) coordinates, :math:`f = A^{-1} P`.

        * points : array-like of shape (..., 3)

        Returns an array of the same shape, in units of the lattice vectors.
        """
        A = self.getLatticeMatrix()
        if abs(numpy.linalg.det(A)) <= 1e-12 * numpy.prod(norm(A, axis=0)):
            raise ValueError(f"Degenerate lattice vectors, cannot invert:\n{A}")
        return numpy.asarray(points, dtype=float) @ numpy.linalg.inv(A).T

    def getBounds(self):
        """Return (xmin,xmax, ymin,ymax, zmin,zmax) bounds of the lattice."""
        a1, a2, a3 = self.getLatticeVectors()

        # Axes with a single mesh point (e.g. 2D data) have no extent: the data lies in the plane through the centre.
        Nx, Ny, Nz = self.getResolution()
        fx = 0.5 if Nx > 1 else 0
        fy = 0.5 if Ny > 1 else 0
        fz = 0.5 if Nz > 1 else 0
        Pmax = fx * a1 + fy * a2 + fz * a3
        Pmin = -Pmax

        xmin = Pmin[0]
        ymin = Pmin[1]
        zmin = Pmin[2]

        xmax = Pmax[0]
        ymax = Pmax[1]
        zmax = Pmax[2]

        return (xmin, xmax, ymin, ymax, zmin, zmax)

    def getXmeshDelta(self):
        return numpy.diff(self.xmesh)

    def getYmeshDelta(self):
        return numpy.diff(self.ymesh)

    def getZmeshDelta(self):
        return numpy.diff(self.zmesh)

    def getMeshDelta(self):
        return (numpy.diff(self.xmesh), numpy.diff(self.ymesh), numpy.diff(self.zmesh))

    def getMinDeltas(self):
        dx = min(self.getXmeshDelta())
        dy = min(self.getYmeshDelta())
        dz = min(self.getZmeshDelta())
        return (dx, dy, dz)

    def getResolution(self):
        """Return resolution."""
        return [len(self.xmesh), len(self.ymesh), len(self.zmesh)]

    def getSpacing(self):
        xmin, xmax, ymin, ymax, zmin, zmax = self.getBounds()
        Nx, Ny, Nz = self.getResolution()
        # A single-point axis (2D data) has no meaningful spacing, so use 1 (VTK requires a non-zero value).
        dx = (xmax - xmin) / (Nx - 1) if Nx > 1 else 1.0
        dy = (ymax - ymin) / (Ny - 1) if Ny > 1 else 1.0
        dz = (zmax - zmin) / (Nz - 1) if Nz > 1 else 1.0
        return (dx, dy, dz)

    def setResolution(self, Nx, Ny, Nz):
        """
        Sets up homogeneous X,Y,Z grids with Nx,Ny,Nz points.
        """
        # A single point (e.g. the z axis of 2D data) is placed at the centre of the cell.
        self.xmesh = linspace(-0.5, 0.5, Nx) if Nx > 1 else array([0.0])
        self.ymesh = linspace(-0.5, 0.5, Ny) if Ny > 1 else array([0.0])
        self.zmesh = linspace(-0.5, 0.5, Nz) if Nz > 1 else array([0.0])

    def getMesh(self):
        return (self.xmesh, self.ymesh, self.zmesh)

    def setXmesh(self, xmesh):
        self.xmesh = xmesh

    def setYmesh(self, ymesh):
        self.ymesh = ymesh

    def setZmesh(self, zmesh):
        self.zmesh = zmesh

    def setSize(self, size):
        self.size = size

    def setBasisSize(self, basis_size):
        self.basis_size = basis_size


class FCClattice(Lattice):
    """Create a FCC lattice."""

    def __init__(self):
        """Constructor"""
        super().__init__()
        # set up lattice
        self.basis1 = array([0, 1, 1])
        self.basis2 = array([1, 0, 1])
        self.basis3 = array([1, 1, 0])
        self.basis_size = array([sqrt(0.5), sqrt(0.5), sqrt(0.5)])


class BCClattice(Lattice):
    """Create a BCC lattice."""

    def __init__(self):
        """Constructor"""
        super().__init__()
        # set up lattice
        self.basis1 = array([-1, 1, 1])
        self.basis2 = array([1, -1, 1])
        self.basis3 = array([1, 1, -1])
        self.basis_size = array([sqrt(3) / 2, sqrt(3) / 2, sqrt(3) / 2])


# Datasets which describe the grid/run and are not field data to be converted.
H5_METADATA_DATASETS = (
    "description",
    "lattice vectors",
    "Bloch wavevector",
    "xmesh",
    "ymesh",
    "zmesh",
)


def h5_getDataSets(HDF5_file_object):
    # create list of datasets
    # dataset_list = [k for k in HDF5_file_object.keys() if k not in ['description','lattice vectors', 'xmesh', 'ymesh', 'zmesh'] ]
    # print('=== Full content listing: ===')
    # def printname(name):
    # print name
    # HDF5_file_object.visit(printname)
    # print('======')
    dataset_list = []
    print("=== Contents: ===")

    def printname(name, obj):
        if isinstance(obj, h5py.Group):
            print(f"Group: {name}")
        elif isinstance(obj, h5py.Dataset):
            print(f"Dataset: {name}")
            if name in H5_METADATA_DATASETS:
                return
            # Field data must be 2D or 3D. Anything else (e.g. other small
            # 1D metadata arrays) cannot be mapped onto the grid.
            if obj.ndim not in (2, 3):
                print(f"Skipping {name}: {obj.ndim}D dataset (only 2D/3D supported).")
                return
            dataset_list.append(name)

    HDF5_file_object.visititems(printname)
    print("======")
    print(f"Available datasets: {dataset_list}")
    return dataset_list


def h5_readString(dataset):
    """Read a scalar string dataset, whether fixed-length or variable-length.

    MPB writes "description" as a fixed-length string, but other writers
    (e.g. h5py, newer MPB/MEEP builds) use variable-length strings, whose
    in-memory representation is an object pointer. Calling .tobytes() on
    those returns the pointer bytes, not the text.
    """
    value = dataset[()]
    if isinstance(value, numpy.ndarray):  # e.g. shape (1,) or fixed-length arrays
        value = value.reshape(-1)[0] if value.size else b""
    if isinstance(value, numpy.void):
        value = value.tobytes()
    if isinstance(value, (bytes, numpy.bytes_)):
        return bytes(value).decode("utf-8", errors="replace").strip("\0").strip()
    return str(value).strip("\0").strip()


def h5_gridShape(shape):
    """Return the 3D grid shape (Nx, Ny, Nz) corresponding to a dataset shape.

    2D data (Nx, Ny) is handled as a 3D grid with a single layer along z,
    i.e. (Nx, Ny, 1).
    """
    if len(shape) == 3:
        return tuple(shape)
    if len(shape) == 2:
        return (shape[0], shape[1], 1)
    raise Exception(
        f"Data of dimension {len(shape)}. Only 2D and 3D data supported at the moment."
    )


def h5_setupLattice(HDF5_file_object, total_lattice_size=None, requested_dataset=[]):
    # get description
    description = None
    if "description" in HDF5_file_object.keys():
        # description              Dataset {SCALAR}
        description = h5_readString(HDF5_file_object["description"])
        print(f"description = {description}")

    complete_dataset_list = h5_getDataSets(HDF5_file_object)
    if requested_dataset:
        for i in requested_dataset:
            if i not in complete_dataset_list:
                raise Exception(f"Requested dataset not found: {i}")

    # choose first dataset if not specified
    if requested_dataset:
        selected_dataset = requested_dataset[0]
    else:
        selected_dataset = complete_dataset_list[0]

    # set up data, Nx, Ny, Nz
    # TODO: Might cause conflict with size read from x/y/z mesh values... Add warnings?
    print(f"Using dataset = {selected_dataset} to determine dimensions.")
    grid_shape = h5_gridShape(HDF5_file_object[selected_dataset].shape)
    Nx, Ny, Nz = grid_shape

    # All datasets are put on the same grid, so they must have the same shape.
    # Explicitly requested datasets that do not match are an error.
    # Other (automatically selected) mismatching datasets are skipped, as
    # adding them would give a corrupt VTK file (VTK truncates or rejects arrays
    # whose length differs from the number of grid points).
    if requested_dataset:
        for name in requested_dataset:
            shape = HDF5_file_object[name].shape
            if h5_gridShape(shape) != grid_shape:
                raise ValueError(
                    f"Dataset {name} has shape {shape}, which does not match the grid "
                    f"shape {grid_shape} determined by {selected_dataset}."
                )
    compatible_dataset_list = []
    for name in complete_dataset_list:
        shape = HDF5_file_object[name].shape
        if h5_gridShape(shape) == grid_shape:
            compatible_dataset_list.append(name)
        else:
            print(
                f"Skipping {name}: shape {shape} does not match the grid shape "
                f"{grid_shape} determined by {selected_dataset}."
            )
    complete_dataset_list = compatible_dataset_list

    # set up lattice
    mylattice = Lattice()

    if "lattice vectors" in HDF5_file_object.keys():
        # lattice\ vectors         Dataset {3, 3}
        lattice_vectors = HDF5_file_object["lattice vectors"][...]
        mylattice.basis1 = lattice_vectors[0]
        mylattice.basis2 = lattice_vectors[1]
        mylattice.basis3 = lattice_vectors[2]
        mylattice.setSize(
            [norm(mylattice.basis1), norm(mylattice.basis2), norm(mylattice.basis3)]
        )

    if total_lattice_size:
        mylattice.setSize(total_lattice_size)

    # generate homogeneous mesh by default
    mylattice.setResolution(Nx, Ny, Nz)

    if "xmesh" in HDF5_file_object.keys():
        mylattice.setXmesh(HDF5_file_object["xmesh"][...])
    if "ymesh" in HDF5_file_object.keys():
        mylattice.setYmesh(HDF5_file_object["ymesh"][...])
    if "zmesh" in HDF5_file_object.keys():
        mylattice.setZmesh(HDF5_file_object["zmesh"][...])

    a1, a2, a3 = mylattice.getLatticeVectors()
    xmesh, ymesh, zmesh = mylattice.getMesh()
    print(f"a1 = {a1}")
    print(f"a2 = {a2}")
    print(f"a3 = {a3}")
    print(f"data.shape = {Nx} x {Ny} x {Nz}")
    print(f"mesh.shape = {len(xmesh)} x {len(ymesh)} x {len(zmesh)}")
    if Nx != len(xmesh) or Ny != len(ymesh) or Nz != len(zmesh):
        raise Exception(
            "Inconsistent number of cells between the dataset and the x/y/z meshs."
        )
    return (mylattice, complete_dataset_list)


def MPB_h5tovts(
    h5file, basepath, total_lattice_size=None, requested_dataset=[], verbosity=0
):
    """
    * total_lattice_size : total length of the lattice vectors, i.e. **size*basis-size** in MPB terms. Overrides any values obtained from reading the lattice vectors in the .h5 file.

    .. todo:: Emulate the -x/y/z options of mpb-data, i.e. create a periodic structure from a unit-cell.
    """
    # read in .h5 file
    with h5py.File(h5file, "r") as HDF5_file_object:
        print("Reading from " + h5file)

        mylattice, complete_dataset_list = h5_setupLattice(
            HDF5_file_object, total_lattice_size, requested_dataset
        )
        Nx, Ny, Nz = mylattice.getResolution()
        a1, a2, a3 = mylattice.getLatticeVectors()
        xmesh, ymesh, zmesh = mylattice.getMesh()

        # create the vtkPoints structure for the coordinates
        points = vtk.vtkPoints()
        points.SetNumberOfPoints(Nx * Ny * Nz)

        if requested_dataset:
            dataset_list = requested_dataset
        else:
            dataset_list = complete_dataset_list

        # create the vtkScalarArray structures for the data
        dataset_dict = dict()
        for key in dataset_list:
            print(f"key = {key}")

            try:
                # We need flat 1D data for VTK structures (and for numpy_to_vtk). Equivalent ways of achieving this:
                #  A.reshape(-1, order='F')
                #  A.flatten(order='F')
                #  A.ravel(order='F')
                # ‘F’ means to read / write the elements using Fortran-like index order, with the first index changing fastest, and the last index changing slowest. (VTK style)
                # scalar = HDF5_file_object[key][...].transpose().reshape(-1,1) # OK
                # scalar = HDF5_file_object[key][...].reshape(-1,1, order='F') # fail
                # scalar = HDF5_file_object[key][...].reshape(-1, order='F') # OK
                scalar = HDF5_file_object[key][...].flatten(order="F")  # OK
                # scalar = HDF5_file_object[key][...].ravel(order='F') # OK
            except:
                print(f"scalar = {scalar}")
                print(
                    "In case of this error: TypeError: CreateDataArray argument 1: an integer is required"
                )
                print(
                    "Just make sure to use the --bfdtd option, until auto-detection arrives."
                )
                raise
            vtk_data = numpy_to_vtk(scalar)

            # vtk_data = vtkScalarArray()
            vtk_data.SetName(key)
            # vtk_data.SetNumberOfTuples(Nx*Ny*Nz)
            dataset_dict[key] = (HDF5_file_object[key], vtk_data, scalar)

        last_info_time = time.time()

        print("Starting loops")
        counter = 0
        # fill the vtkPoints and vtkScalarArray
        for k in range(Nz):
            for j in range(Ny):
                for i in range(Nx):
                    offset = i + j * Nx + k * Nx * Ny

                    # old system:
                    #   coord = (i/(Nx-1) - 0.5)*a1 + (j/(Ny-1) - 0.5)*a2 + (k/(Nz-1) - 0.5)*a3
                    # new system:
                    coord = xmesh[i] * a1 + ymesh[j] * a2 + zmesh[k] * a3

                    points.SetPoint(offset, coord)
                    # for key in dataset_dict.keys():
                    # dataset_dict[key][1].SetTuple1(offset, dataset_dict[key][0][i,j,k])

                    # InsertTuples
                    # virtual void vtkAbstractArray::InsertTuples 	( 	vtkIdList *  	dstIds,
                    # vtkIdList *  	srcIds,
                    # vtkAbstractArray *  	source
                    # ) 		[pure virtual]

                    if time.time() - last_info_time > 5:
                        print(f"{100*offset/(Nx*Ny*Nz-1)} %")
                        last_info_time = time.time()

                    if verbosity > 1:
                        counter += 1
                        progress_str = f"Progress: {counter}/{Nx*Ny*Nz}"
                        # print(progress_str, end='\r')
                        print(progress_str)
                        # subprocess.call(["printf", progress_str+'\r'])

        print("\nLoops done.")

        # for key in dataset_dict.keys():
        # h5_data = dataset_dict[key][0]
        # vtk_data = dataset_dict[key][1]
        # vtk_data.InsertTuples()
        # .SetTuple1(offset, [i,j,k])

        # create structured grid
        dataset_vts = vtk.vtkStructuredGrid()
        dataset_vts.SetDimensions(Nx, Ny, Nz)
        dataset_vts.SetPoints(points)

        # create vtkImageData
        dataset_vti = vtk.vtkImageData()
        dataset_vti.SetDimensions(Nx, Ny, Nz)
        xmin, xmax, ymin, ymax, zmin, zmax = mylattice.getBounds()
        dataset_vti.SetOrigin([xmin, ymin, zmin])
        dataset_vti.SetSpacing(mylattice.getSpacing())

        # add scalar data to the grids
        for key in dataset_dict:
            dataset_vts.GetPointData().AddArray(dataset_dict[key][1])
            dataset_vti.GetPointData().AddArray(dataset_dict[key][1])

        # Set active scalars:
        # A VTK grid can hold many named arrays, such as epsilon.xx and data.
        # The active scalar array is the one that viewers like ParaView colour by default when you open the file,
        # and that filters such as contour or threshold pick up without being told which array to use.
        # It only changes a default, and all the arrays are still written to the file.
        active_scalars = (
            "data" if "data" in dataset_dict else next(iter(dataset_dict), None)
        )
        if active_scalars is not None:
            dataset_vts.GetPointData().SetActiveScalars(active_scalars)
            dataset_vti.GetPointData().SetActiveScalars(active_scalars)

        # write out .vts file
        writer = configure_xml_writer(vtk.vtkXMLStructuredGridWriter())
        writer.SetInputData(dataset_vts)
        writer.SetFileName(basepath + "." + writer.GetDefaultFileExtension())
        writer.Write()

        # write out .vti file
        writer = configure_xml_writer(vtk.vtkXMLImageDataWriter())
        writer.SetInputData(dataset_vti)
        writer.SetFileName(basepath + "." + writer.GetDefaultFileExtension())
        writer.Write()

        return


def BFDTD_h5_to_vts(
    h5file,
    basepath,
    total_lattice_size=None,
    requested_dataset=[],
    verbosity=0,
    x_relative_range=[0, 1],
    y_relative_range=[0, 1],
    z_relative_range=[0, 1],
    real_units=False,
    dry_run=False,
):
    """
    Converts BFDTD h5 files to VTS files.

    .. todo:: when selecting a smaller mesh region for speed, we also need to change the size of the VTS grid (but keep coords correct)...
    """

    requested_arrays = ["material", "E", "electric_energy_density"]
    # requested_arrays = []
    # x_relative_range = [1/3, 2/3]
    # y_relative_range = [1/3, 2/3]
    # z_relative_range = [1/3, 2/3]
    print(f"x_relative_range: {x_relative_range}")
    print(f"y_relative_range: {y_relative_range}")
    print(f"z_relative_range: {z_relative_range}")

    print(f"{h5file} -> {basepath}.vts")

    # read in .h5 file
    with h5py.File(h5file, "r") as HDF5_file_object:
        print("Reading from " + h5file)

        mylattice, complete_dataset_list = h5_setupLattice(
            HDF5_file_object, total_lattice_size, requested_dataset
        )
        Nx, Ny, Nz = mylattice.getResolution()
        a1, a2, a3 = mylattice.getLatticeVectors()
        xmesh, ymesh, zmesh = mylattice.getMesh()
        Npoints = Nx * Ny * Nz

        # create the vtkPoints structure for the coordinates
        # points = vtk.vtkPoints()
        # points.SetNumberOfPoints(Npoints)

        if requested_dataset:
            dataset_list = requested_dataset
        else:
            dataset_list = complete_dataset_list

        material_data = None
        for dataset_name in dataset_list:
            current_data = HDF5_file_object[dataset_name]
            if "material" in current_data.dtype.names:
                material_data = current_data
                break

        if material_data:
            print(f"Found material data in: {material_data.name}")
        else:
            print(
                "Warning: No material data found. No electric energy density data can be calculated."
            )

        for dataset_name in dataset_list:
            data = HDF5_file_object[dataset_name]

            # create VTK data arrays
            print("Creating VTK data arrays...")
            available_arrays = []

            if data.dtype.names == ("E", "H", "Pow", "material"):
                print("time snapshot mode")
                if "E" in requested_arrays:
                    E_array = createvtkArray("E", Npoints, ("x", "y", "z"))
                    available_arrays.append(E_array)
                if "H" in requested_arrays:
                    H_array = createvtkArray("H", Npoints, ("x", "y", "z"))
                    available_arrays.append(H_array)
                if "Pow" in requested_arrays:
                    Pow_array = createvtkArray("Pow", Npoints, ("Pow",))
                    available_arrays.append(Pow_array)
                if "material" in requested_arrays:
                    material_array = createvtkArray("material", Npoints, ("material",))
                    available_arrays.append(material_array)
                # available_arrays = (E_array, H_array, Pow_array, material_array)

            elif data.dtype.names == ("E", "H"):
                print("frequency snapshot mode")
                if "E" in requested_arrays:
                    E_re_array, E_im_array, E_mod_array, E_phase_array = (
                        createComplexArrays("E", Npoints)
                    )
                    available_arrays.extend(
                        [E_re_array, E_im_array, E_mod_array, E_phase_array]
                    )
                if "H" in requested_arrays:
                    H_re_array, H_im_array, H_mod_array, H_phase_array = (
                        createComplexArrays("H", Npoints)
                    )
                    available_arrays.extend(
                        [H_re_array, H_im_array, H_mod_array, H_phase_array]
                    )
                if "S" in requested_arrays:
                    S_re_array, S_im_array, S_mod_array, S_phase_array = (
                        createComplexArrays("S", Npoints)
                    )
                    available_arrays.extend(
                        [S_re_array, S_im_array, S_mod_array, S_phase_array]
                    )
                # available_arrays = [E_re_array, E_im_array, E_mod_array, E_phase_array,
                # H_re_array, H_im_array, H_mod_array, H_phase_array,
                # S_re_array, S_im_array, S_mod_array, S_phase_array]
                if material_data:
                    if "electric_energy_density" in requested_arrays:
                        electric_energy_density_array = createvtkArray(
                            "electric_energy_density",
                            Npoints,
                            ("electric_energy_density",),
                        )
                        available_arrays.append(electric_energy_density_array)
                    if "magnetic_energy_density" in requested_arrays:
                        magnetic_energy_density_array = createvtkArray(
                            "magnetic_energy_density",
                            Npoints,
                            ("magnetic_energy_density",),
                        )
                        available_arrays.append(magnetic_energy_density_array)

            else:
                raise Exception("Unsupported data type.")

            print("...done")

            last_info_time = time.time()

            x_range = range(
                int(round(x_relative_range[0] * Nx)),
                int(round(x_relative_range[1] * Nx)),
            )
            y_range = range(
                int(round(y_relative_range[0] * Ny)),
                int(round(y_relative_range[1] * Ny)),
            )
            z_range = range(
                int(round(z_relative_range[0] * Nz)),
                int(round(z_relative_range[1] * Nz)),
            )
            Nx_partial = len(x_range)
            Ny_partial = len(y_range)
            Nz_partial = len(z_range)
            Npoints_partial = Nx_partial * Ny_partial * Nz_partial

            print("Range to fill:")
            print(f"x: {(x_range[0], x_range[-1])} -> size={Nx_partial}/{Nx}")
            print(f"y: {(y_range[0], y_range[-1])} -> size={Ny_partial}/{Ny}")
            print(f"z: {(z_range[0], z_range[-1])} -> size={Nz_partial}/{Nz}")
            print(f"total points to fill: {Npoints_partial}/{Npoints}")

            if dry_run:
                return

            print("Starting loops")
            # fill the vtkPoints and vtkScalarArray
            for k in z_range:  # range(Nz):
                for j in y_range:  # range(Ny):
                    for i in x_range:  # range(Nx):
                        # for k in range(Nz):
                        # for j in range(Ny):
                        # for i in range(Nx):

                        offset = i + j * Nx + k * Nx * Ny
                        # coord = xmesh[i]*a1 + ymesh[j]*a2 + zmesh[k]*a3
                        # points.SetPoint(offset, coord)

                        if "E" in data.dtype.names:
                            E = data[i, j, k]["E"]
                        if "H" in data.dtype.names:
                            H = data[i, j, k]["H"]
                        if "Pow" in data.dtype.names:
                            if "Pow" in requested_arrays:
                                Pow_array.SetTuple1(offset, data[i, j, k]["Pow"])
                        if "material" in data.dtype.names:
                            if "material" in requested_arrays:
                                material_array.SetTuple1(
                                    offset, data[i, j, k]["material"]
                                )

                        if data.dtype.names == ("E", "H", "Pow", "material"):
                            if "E" in requested_arrays:
                                E_array.SetTuple3(offset, *E)
                            if "H" in requested_arrays:
                                H_array.SetTuple3(offset, *H)

                        elif data.dtype.names == ("E", "H"):
                            S = numpy.cross(E, numpy.conj(H))

                            if "E" in requested_arrays:
                                E_mod = setTupleComplex(
                                    offset,
                                    E,
                                    E_re_array,
                                    E_im_array,
                                    E_mod_array,
                                    E_phase_array,
                                )
                            if "H" in requested_arrays:
                                H_mod = setTupleComplex(
                                    offset,
                                    H,
                                    H_re_array,
                                    H_im_array,
                                    H_mod_array,
                                    H_phase_array,
                                )
                            if "S" in requested_arrays:
                                S_mod = setTupleComplex(
                                    offset,
                                    S,
                                    S_re_array,
                                    S_im_array,
                                    S_mod_array,
                                    S_phase_array,
                                )

                            if material_data:
                                # We could use numpy.vdot(a,a) for the conjugate dot product with real/absolute, but since we use absolute() before anyway, we may as well use the resulting |Ei| values.
                                if "electric_energy_density" in requested_arrays:
                                    if real_units:
                                        epsilon = material_data[i, j, k][
                                            "material"
                                        ] * constants.physcon.value("elec-const")
                                    else:
                                        epsilon = material_data[i, j, k]["material"]
                                    electric_energy_density = epsilon * numpy.dot(
                                        E_mod, E_mod
                                    )
                                    electric_energy_density_array.SetTuple1(
                                        offset, electric_energy_density
                                    )
                                if "magnetic_energy_density" in requested_arrays:
                                    if real_units:
                                        mu = constants.physcon.value("magn-const")
                                    else:
                                        mu = 1
                                    magnetic_energy_density = mu * numpy.dot(
                                        H_mod, H_mod
                                    )
                                    magnetic_energy_density_array.SetTuple1(
                                        offset, magnetic_energy_density
                                    )

                        else:
                            raise Exception("Unsupported data type.")

                        if time.time() - last_info_time > 5 or verbosity > 1:
                            # print('Progress: {}/{} = {} %'.format(offset+1, Npoints, 100*(offset+1)/Npoints))
                            offset_partial = (
                                (i - x_range[0])
                                + (j - y_range[0]) * Nx_partial
                                + (k - z_range[0]) * Nx_partial * Ny_partial
                            )
                            print(
                                f"Progress: {offset_partial+1}/{Npoints_partial} = {100*(offset_partial+1)/Npoints_partial} %"
                            )
                            last_info_time = time.time()

            print("Loops done.")

            # create structured grid
            # dataset_vts = vtk.vtkStructuredGrid()
            # dataset_vts.SetDimensions(Nx, Ny, Nz)
            # dataset_vts.SetPoints(points)

            # create rectilinear grid
            xCoords = vtkScalarArray()
            for i in range(len(xmesh)):
                xCoords.InsertNextValue(xmesh[i])

            yCoords = vtkScalarArray()
            for i in range(len(ymesh)):
                yCoords.InsertNextValue(ymesh[i])

            zCoords = vtkScalarArray()
            for i in range(len(zmesh)):
                zCoords.InsertNextValue(zmesh[i])

            dataset_vtr = vtk.vtkRectilinearGrid()
            dataset_vtr.SetDimensions(len(xmesh), len(ymesh), len(zmesh))
            dataset_vtr.SetXCoordinates(xCoords)
            dataset_vtr.SetYCoordinates(yCoords)
            dataset_vtr.SetZCoordinates(zCoords)

            for A in available_arrays:
                dataset_vtr.GetPointData().AddArray(A)

            # write out VTK file(s)
            basepath_snapshot = basepath + data.name.replace("/", "_")

            # writer_vts = vtk.vtkXMLStructuredGridWriter()
            # writer_vts.SetFileName(basepath_snapshot + '.' + writer_vts.GetDefaultFileExtension())
            # writer_vts.SetInputData(dataset_vts)
            # writer_vts.Write()

            writer_vtr = configure_xml_writer(vtk.vtkXMLRectilinearGridWriter())
            writer_vtr.SetFileName(
                basepath_snapshot + "." + writer_vtr.GetDefaultFileExtension()
            )
            writer_vtr.SetInputData(dataset_vtr)
            writer_vtr.Write()

            print(f"{data.name} -> {writer_vtr.GetFileName()}")

        return


def setTupleComplex(offset, value, A_re_array, A_im_array, A_mod_array, A_phase_array):
    A_re_array.SetTuple3(offset, *numpy.real(value))
    A_im_array.SetTuple3(offset, *numpy.imag(value))
    A_mod = numpy.absolute(value)
    A_mod_array.SetTuple3(offset, *A_mod)
    A_phase_array.SetTuple3(offset, *numpy.angle(value))
    return A_mod


def createvtkArray(name, number_of_tuples, component_names):
    """
    vtkScalarArray constructor wrapper.

    It creates a vtkScalarArray named **name**, with **number_of_tuples** tuples and the given component names **component_names**.
    The returned array is filled with zeros.

    Example usage::

      >>> import h5utils.h5utils as h
      >>> A=h.createvtkArray('myname', 4, ['Ex', 'Ey', 'value_of_interest'])
      >>> print(A)
      vtkFloatArray (0x238d300)
        Debug: Off
        Modified Time: 68
        Reference Count: 1
        Registered Events: (none)
        Name: myname
        Data type: float
        Size: 12
        MaxId: 11
        NumberOfComponents: 3
        ComponentNames:
          0 : 0x2d7ed00
          1 : 0x2d7b510
          2 : 0x2d7ed50
        Information: 0
        Name: myname
        Number Of Components: 3
        Number Of Tuples: 4
        Size: 12
        MaxId: 11
        LookupTable: (none)


    .. todo:: Check if vtkScalarArray does not already allow this...
    """
    A = vtkScalarArray()
    A.SetName(name)
    A.SetNumberOfComponents(len(component_names))
    A.SetNumberOfTuples(number_of_tuples)  # must be done after SetNumberOfComponents
    for idx, s in enumerate(component_names):
        A.SetComponentName(idx, s)
        A.FillComponent(idx, 0)
    return A


def createComplexArrays(name, number_of_tuples):
    """
    Creates and returns 4 vtkScalarArray arrays, named *(name+'_re', name+'_im', name+'_mod', name+'_phase')*, with *number_of_tuples* tuples in each.
    The returned arrays are meant to represent the real, imaginary, modulus and phase values of a given complex field.


    :param str name: Base name to use for the generated arrays. Example: name='E' -> 'E_re', 'E_im', 'E_mod', 'E_phase'
    :param int number_of_tuples: number of tuples
    :return: (A_re, A_im, A_mod, A_phase)
    """
    # A_re = createvtkArray(name+'_re', number_of_tuples, (name+'_re_x', name+'_re_y', name+'_re_z'))
    # A_im = createvtkArray(name+'_im', number_of_tuples, (name+'_im_x', name+'_im_y', name+'_im_z'))
    # A_mod = createvtkArray(name+'_mod', number_of_tuples, (name+'_mod_x', name+'_mod_y', name+'_mod_z'))
    # A_phase = createvtkArray(name+'_phase', number_of_tuples, (name+'_phase_x', name+'_phase_y', name+'_phase_z'))
    A_re = createvtkArray(name + "_re", number_of_tuples, ("x", "y", "z"))
    A_im = createvtkArray(name + "_im", number_of_tuples, ("x", "y", "z"))
    A_mod = createvtkArray(name + "_mod", number_of_tuples, ("x", "y", "z"))
    A_phase = createvtkArray(name + "_phase", number_of_tuples, ("x", "y", "z"))
    return (A_re, A_im, A_mod, A_phase)


def stltoh5(
    stlfile, basepath, epsilon_inside, epsilon_outside, lattice=Lattice(), verbosity=0
):
    """
    Converts an STL file into an HDF5 file.

    It creates an array based on **lattice** and fills it with **epsilon_inside** for points inside the geometry defined by the STL file and with **epsilon_outside** for points outside of it.
    """

    if not os.path.exists(stlfile):
        raise FileNotFoundError(f"No such file or directory: {stlfile}")  # py3

    print("--> timer start")
    time_start = time.time()

    # read in .stl file
    reader = vtk.vtkSTLReader()
    reader.SetFileName(stlfile)
    reader.Update()
    polydata = reader.GetOutput()

    # write .vtp file
    writer = vtk.vtkXMLPolyDataWriter()
    writer.SetInputData(polydata)
    writer.SetFileName(basepath + "." + writer.GetDefaultFileExtension())
    writer.Write()

    # set up implicit_function
    implicit_function = vtk.vtkImplicitPolyDataDistance()
    implicit_function.SetInput(polydata)

    print("--> Elapsed time: %.4f sec" % (time.time() - time_start))

    stl_to_vts_and_h5(
        implicit_function, basepath, lattice, epsilon_inside, epsilon_outside
    )
    print("--> Elapsed time: %.4f sec" % (time.time() - time_start))


def stl_to_vts_and_h5(
    implicit_function, outfile_basename, lattice, epsilon_inside, epsilon_outside
):
    Nx, Ny, Nz = lattice.getResolution()
    a1, a2, a3 = lattice.getLatticeVectors()

    points = vtk.vtkPoints()
    points.SetNumberOfPoints(Nx * Ny * Nz)

    scalars_vtk = vtkScalarArray()
    scalars_vtk.SetNumberOfTuples(Nx * Ny * Nz)
    scalars_numpy = zeros([Nx, Ny, Nz])

    print("=== dims ===")
    print(scalars_numpy.shape)

    last_info_time = time.time()

    print("=== Loop start ===")
    for k in range(Nz):
        for j in range(Ny):
            for i in range(Nx):
                coord = (
                    (i / (Nx - 1) - 0.5) * a1
                    + (j / (Ny - 1) - 0.5) * a2
                    + (k / (Nz - 1) - 0.5) * a3
                )
                offset = i + j * Nx + k * Nx * Ny
                points.SetPoint(offset, coord)
                if implicit_function.FunctionValue(coord) <= 0:
                    value = epsilon_inside
                else:
                    value = epsilon_outside
                scalars_vtk.SetTuple1(offset, value)
                scalars_numpy[i, j, k] = value

                if time.time() - last_info_time > 5:
                    print(f"{100*offset/(Nx*Ny*Nz-1)} %")
                    last_info_time = time.time()

    print("=== Loop end ===")

    dataset = vtk.vtkStructuredGrid()
    dataset.SetDimensions(Nx, Ny, Nz)
    dataset.SetPoints(points)
    dataset.GetPointData().SetScalars(scalars_vtk)

    writer = vtk.vtkXMLStructuredGridWriter()
    writer.SetInputData(dataset)
    writer.SetFileName(outfile_basename + "." + writer.GetDefaultFileExtension())
    writer.Write()

    h5file = outfile_basename + ".h5"
    with h5py.File(h5file, "w") as HDF5_file_object:
        print("writing to " + h5file)

        dset = HDF5_file_object.create_dataset(
            "/data", scalars_numpy.shape, dtype=numpy.float64
        )
        dset[...] = scalars_numpy

        dset = HDF5_file_object.create_dataset("description", (), dtype="S29")
        dset[...] = "dielectric function, epsilon"

        lattice_vectors = numpy.array([a1, a2, a3])
        print(lattice_vectors)

        dset = HDF5_file_object.create_dataset(
            "/lattice vectors", lattice_vectors.shape, dtype=numpy.float64
        )
        dset[...] = lattice_vectors

        # TODO: Add these fields:
        # epsilon.xx               Dataset {100, 100, 100}
        # epsilon.xy               Dataset {100, 100, 100}
        # epsilon.xz               Dataset {100, 100, 100}
        # epsilon.yy               Dataset {100, 100, 100}
        # epsilon.yz               Dataset {100, 100, 100}
        # epsilon.zz               Dataset {100, 100, 100}
        # epsilon_inverse.xx       Dataset {100, 100, 100}
        # epsilon_inverse.xy       Dataset {100, 100, 100}
        # epsilon_inverse.xz       Dataset {100, 100, 100}
        # epsilon_inverse.yy       Dataset {100, 100, 100}
        # epsilon_inverse.yz       Dataset {100, 100, 100}
        # epsilon_inverse.zz       Dataset {100, 100, 100}


if __name__ == "__main__":
    pass
