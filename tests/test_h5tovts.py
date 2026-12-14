#!/usr/bin/env python3
import contextlib
import glob
import io
import os
import sys
import tempfile
import unittest

import h5py
import numpy
import vtk

import h5utils.h5tovts
import h5utils.h5utils
import h5utils.unit_cell


class test_h5tovts(unittest.TestCase):
    def test_conversion(self):
        """
        Runs h5tovts on all .h5 files in data.

        Each file is converted in its own subTest, and the test fails at the end
        with an OK/FAILED listing of all files if any conversion failed.
        To also see the listing when everything passes, run:
          pytest -k test_conversion -s
        """
        print("Testing h5tovts conversion:")
        d = os.path.join(os.path.dirname(h5utils.__file__), "data")
        files = sorted(glob.glob(os.path.join(d, "*.h5")))
        print(f"files: {files}")
        self.assertTrue(files, f"No .h5 files found in {d}")

        # Convert each file separately, so that one failing file does not stop
        # the others from being tested, and each gets its own pass/fail result.
        results = {}
        for h5file in files:
            name = os.path.basename(h5file)
            with self.subTest(name):
                try:
                    sys.argv = ["h5tovts", h5file]
                    h5utils.h5tovts.main()
                except BaseException:
                    results[name] = "FAILED"
                    raise
                results[name] = "OK"

        summary = "\n".join(f"  {status:6} {name}" for name, status in results.items())
        print(f"h5tovts conversion summary:\n{summary}")

        failed = [name for name, status in results.items() if status != "OK"]
        if failed:
            self.fail(
                f"h5tovts conversion failed for {len(failed)}/{len(results)} files:\n"
                f"{summary}"
            )

    def test_2D_conversion(self):
        """2D datasets (e.g. shape (Nx, Ny)) are converted as a single-layer 3D grid, see issue #1."""
        Nx, Ny = 21, 7
        ref = numpy.arange(Nx * Ny, dtype="f8").reshape(Nx, Ny)
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "test2d.h5")
            with h5py.File(h5file, "w") as f:
                f.create_group("Time_1").create_dataset("Rho", data=ref)
            h5utils.h5tovts.h5tovts(
                h5utils.h5tovts.h5tovts_parse_args([h5file, "-d", "Time_1/Rho"])
            )
            for reader in (
                vtk.vtkXMLImageDataReader(),
                vtk.vtkXMLStructuredGridReader(),
            ):
                reader.SetFileName(
                    os.path.join(
                        tmpdir,
                        "test2d."
                        + ("vti" if "Image" in reader.GetClassName() else "vts"),
                    )
                )
                reader.Update()
                out = reader.GetOutput()
                self.assertEqual(out.GetNumberOfPoints(), Nx * Ny)
                from vtk.util.numpy_support import vtk_to_numpy

                data = vtk_to_numpy(out.GetPointData().GetArray("Time_1/Rho"))
                self.assertTrue(numpy.allclose(data.reshape(Ny, Nx).T, ref))

    def test_readString_storage_types(self):
        """h5_readString must handle fixed-length and variable-length scalar strings."""
        cases = {
            "fixed_numpy_bytes": (numpy.bytes_("fixed len\0\0\0"), "fixed len"),
            "fixed_S20": (numpy.array(b"fixed2", dtype="S20"), "fixed2"),
            "vlen_utf8": (
                "vlen unicode",
                "vlen unicode",
                h5py.string_dtype("utf-8"),
            ),
            "vlen_ascii": (
                b"dielectric function, epsilon",
                "dielectric function, epsilon",
                h5py.string_dtype("ascii"),
            ),
            # Non-ASCII byte must not raise (this was the original crash).
            "vlen_ascii_nonascii": (
                b"\xb0 degrees",
                "\ufffd degrees",
                h5py.string_dtype("ascii"),
            ),
        }
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            h5py.File(os.path.join(tmpdir, "strings.h5"), "w") as f,
        ):
            for name, case in cases.items():
                data, expected = case[0], case[1]
                dtype = case[2] if len(case) > 2 else None
                f.create_dataset(name, data=data, dtype=dtype)
                with self.subTest(name):
                    self.assertEqual(h5utils.h5utils.h5_readString(f[name]), expected)

    def test_variable_length_description(self):
        """Regression: MPB-style file with a variable-length 'description' dataset
        used to fail with UnicodeDecodeError in h5_setupLattice."""
        N = 4
        ref = numpy.arange(N**3, dtype="f8").reshape(N, N, N)
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "vlen_desc.h5")
            with h5py.File(h5file, "w") as f:
                f.create_dataset(
                    "description",
                    data=b"dielectric function, epsilon",
                    dtype=h5py.string_dtype("ascii"),
                )
                f.create_dataset("lattice vectors", data=numpy.eye(3))
                f.create_dataset("data", data=ref)
            h5utils.h5tovts.h5tovts(h5utils.h5tovts.h5tovts_parse_args([h5file]))
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "vlen_desc.vts")))
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "vlen_desc.vti")))

    def test_getDataSets_skips_metadata(self):
        """Metadata (incl. 1D 'Bloch wavevector') must not be treated as field data."""
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            h5py.File(os.path.join(tmpdir, "meta.h5"), "w") as f,
        ):
            f.create_dataset("Bloch wavevector", data=numpy.array([-1 / 3, 1 / 3, 0.0]))
            f.create_dataset("description", data=numpy.bytes_("e field"))
            f.create_dataset("lattice vectors", data=numpy.eye(3))
            f.create_dataset("some 1D metadata", data=numpy.arange(5.0))
            f.create_dataset("z.i", data=numpy.zeros((4, 4)))
            f.create_dataset("z.r", data=numpy.zeros((4, 4)))
            f.create_dataset("data", data=numpy.zeros((4, 4, 4)))
            self.assertEqual(
                sorted(h5utils.h5utils.h5_getDataSets(f)), ["data", "z.i", "z.r"]
            )

    def test_MPB_2D_field_with_bloch_wavevector(self):
        """Regression: MPB 2D field files (e.g. tri-rods-e.k11.b01.z.tm.h5) contain a
        'Bloch wavevector' dataset of shape (3,) which was used to determine the grid size.
        """
        N = 8
        zr = numpy.arange(N * N, dtype="f8").reshape(N, N)
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "mpb2d.h5")
            with h5py.File(h5file, "w") as f:
                f.create_dataset("Bloch wavevector", data=[-1 / 3, 1 / 3, 0.0])
                f.create_dataset("description", data=numpy.bytes_("e field, kpoint 11"))
                f.create_dataset(
                    "lattice vectors",
                    data=[[0.8660254, 0.5, 0], [0.8660254, -0.5, 0], [0, 0, 1]],
                )
                f.create_dataset("z.r", data=zr)
                f.create_dataset("z.i", data=-zr)
            h5utils.h5tovts.h5tovts(h5utils.h5tovts.h5tovts_parse_args([h5file]))
            reader = vtk.vtkXMLStructuredGridReader()
            reader.SetFileName(os.path.join(tmpdir, "mpb2d.vts"))
            reader.Update()
            out = reader.GetOutput()
            self.assertEqual(out.GetNumberOfPoints(), N * N)
            pd = out.GetPointData()
            names = sorted(pd.GetArrayName(i) for i in range(pd.GetNumberOfArrays()))
            self.assertEqual(names, ["z.i", "z.r"])
            from vtk.util.numpy_support import vtk_to_numpy

            for name, expected in (("z.r", zr), ("z.i", -zr)):
                with self.subTest(name):
                    self.assertTrue(
                        numpy.allclose(
                            vtk_to_numpy(pd.GetArray(name)).reshape(N, N).T, expected
                        )
                    )

    @staticmethod
    def _convert_and_read(h5file, extra_args=()):
        """Convert h5file and return (stdout, {ext: (npoints, {array name: ntuples})})."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            h5utils.h5tovts.h5tovts(
                h5utils.h5tovts.h5tovts_parse_args([h5file, *extra_args])
            )
        result = {}
        for ext, reader in (
            ("vts", vtk.vtkXMLStructuredGridReader()),
            ("vti", vtk.vtkXMLImageDataReader()),
        ):
            reader.SetFileName(os.path.splitext(h5file)[0] + "." + ext)
            reader.Update()
            grid = reader.GetOutput()
            pd = grid.GetPointData()
            arrays = {
                pd.GetArrayName(i): pd.GetArray(i).GetNumberOfTuples()
                for i in range(pd.GetNumberOfArrays())
            }
            result[ext] = (grid.GetNumberOfPoints(), arrays)
        return out.getvalue(), result

    def test_mismatching_shapes_skipped(self):
        """The first dataset defines the grid. Datasets of a different shape are skipped
        with a message instead of producing truncated or invalid VTK files."""
        cases = {
            # name: ({dataset: shape}, expected points, expected datasets, skipped dataset)
            "2D_first": ({"a_2d": (4, 4), "b_3d": (4, 4, 3)}, 16, ["a_2d"], "b_3d"),
            "3D_first": ({"a_3d": (4, 4, 3), "b_2d": (4, 4)}, 48, ["a_3d"], "b_2d"),
            "both_3D": ({"a": (4, 4, 3), "b": (5, 4, 3)}, 48, ["a"], "b"),
        }
        for case, (datasets, npoints, expected, skipped) in cases.items():
            with self.subTest(case), tempfile.TemporaryDirectory() as tmpdir:
                h5file = os.path.join(tmpdir, "mixed.h5")
                with h5py.File(h5file, "w") as f:
                    for name, shape in datasets.items():
                        f.create_dataset(name, data=numpy.zeros(shape))
                stdout, result = self._convert_and_read(h5file)
                self.assertIn(f"Skipping {skipped}", stdout)
                for ext in ("vts", "vti"):
                    self.assertEqual(
                        result[ext], (npoints, dict.fromkeys(expected, npoints))
                    )

    def test_2D_and_single_layer_3D_compatible(self):
        """A 2D dataset (Nx, Ny) and a 3D dataset (Nx, Ny, 1) describe the same grid."""
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "compatible.h5")
            with h5py.File(h5file, "w") as f:
                f.create_dataset("a_2d", data=numpy.zeros((4, 3)))
                f.create_dataset("b_3d", data=numpy.zeros((4, 3, 1)))
            stdout, result = self._convert_and_read(h5file)
            self.assertNotIn("Skipping", stdout)
            for ext in ("vts", "vti"):
                self.assertEqual(result[ext], (12, {"a_2d": 12, "b_3d": 12}))

    def test_requested_mismatching_shapes_raise(self):
        """Explicitly requested datasets with different shapes are an error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "requested.h5")
            with h5py.File(h5file, "w") as f:
                f.create_dataset("a_2d", data=numpy.zeros((4, 4)))
                f.create_dataset("b_3d", data=numpy.zeros((4, 4, 3)))
            args = h5utils.h5tovts.h5tovts_parse_args([h5file, "-d", "a_2d", "b_3d"])
            with self.assertRaisesRegex(ValueError, "b_3d.*does not match"):
                h5utils.h5tovts.h5tovts(args)

    def test_cartesian_cell_skewed_lattice(self):
        """--cartesian-cell gives [-0.5,0.5]^3 in cartesian coordinates for a skewed lattice (MPB periodicity)."""
        R = numpy.array([[0, 1, 1.5], [0.5, 0, 1.5], [0.5, 1, 0]])  # rows = a1, a2, a3
        N = 48

        def f(u):  # periodic in each lattice coordinate
            return (
                numpy.cos(2 * numpy.pi * u[..., 0])
                + 0.5 * numpy.sin(2 * numpy.pi * u[..., 1])
                + 0.25 * numpy.cos(2 * numpy.pi * u[..., 2])
            )

        # MPB grid: lattice origin on index N//2
        # Creates a linspace from -0.5 to +0.5 with N points:
        u1d = (numpy.arange(N) - N // 2) / N
        U = numpy.stack(numpy.meshgrid(u1d, u1d, u1d, indexing="ij"), axis=-1)
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "skewed.h5")
            with h5py.File(h5file, "w") as h:
                h.create_dataset("data", data=f(U))
                h.create_dataset("lattice vectors", data=R)
            h5utils.h5tovts.h5tovts(
                h5utils.h5tovts.h5tovts_parse_args(
                    [h5file, "--cartesian-cell", "--cell-resolution", "9", "11", "13"]
                )
            )
            reader = vtk.vtkXMLImageDataReader()
            reader.SetFileName(os.path.join(tmpdir, "skewed.cell.vti"))
            reader.Update()
            out = reader.GetOutput()
            self.assertEqual(out.GetDimensions(), (9, 11, 13))
            self.assertTrue(
                numpy.allclose(out.GetBounds(), (-0.5, 0.5, -0.5, 0.5, -0.5, 0.5))
            )
            from vtk.util.numpy_support import vtk_to_numpy

            data = vtk_to_numpy(out.GetPointData().GetArray("data")).reshape(
                (13, 11, 9)
            )  # (z, y, x)
            x, y, z = numpy.meshgrid(
                numpy.linspace(-0.5, 0.5, 9),
                numpy.linspace(-0.5, 0.5, 11),
                numpy.linspace(-0.5, 0.5, 13),
                indexing="ij",
            )
            P = numpy.stack([x, y, z], axis=-1)
            expected = f(P @ numpy.linalg.inv(R.T).T)  # f = A^-1 P, A = R.T
            self.assertTrue(
                numpy.allclose(data.transpose(2, 1, 0), expected, atol=1e-2)
            )

    def test_cartesian_cell_default_origin(self):
        """Default cell is centered on the origin; --cell-origin overrides it."""
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file, _ = self._write_skewed_file(tmpdir, N=8)
            res = ["--cell-resolution", "3", "3", "3"]

            def bounds(*extra):
                h5utils.h5tovts.h5tovts(
                    h5utils.h5tovts.h5tovts_parse_args(
                        [h5file, "--cartesian-cell", *res, *extra]
                    )
                )
                reader = vtk.vtkXMLImageDataReader()
                reader.SetFileName(os.path.join(tmpdir, "skewed.cell.vti"))
                reader.Update()
                return reader.GetOutput().GetBounds()

            self.assertTrue(numpy.allclose(bounds(), (-0.5, 0.5) * 3))
            self.assertTrue(
                numpy.allclose(bounds("--cell-size", "2", "2", "2"), (-1, 1) * 3)
            )
            self.assertTrue(
                numpy.allclose(bounds("--cell-origin", "0", "0", "0"), (0, 1) * 3)
            )

    def test_cartesian_cell_equivalent_points(self):
        """P and P + k*a1 + l*a2 + m*a3 give the same value (hexagonal rods example)."""
        d = os.path.join(os.path.dirname(h5utils.__file__), "data")
        with h5py.File(os.path.join(d, "mpb_tri_rods_3D-epsilon.h5"), "r") as h:
            eps = h["data"][...]
            R = h["lattice vectors"][...]
        lat = h5utils.h5utils.Lattice()
        lat.basis1, lat.basis2, lat.basis3 = R
        lat.setSize([numpy.linalg.norm(r) for r in R])
        rod = numpy.array([0, 0, 0.3])
        gap = rod + R[0] / 2  # halfway between two rods
        for k, l, m in [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, -2, 3), (-4, 2, -1)]:
            shift = k * R[0] + l * R[1] + m * R[2]
            val = h5utils.unit_cell.sample_periodic_grid(
                eps, lat.cartesianToFractional(rod + shift)
            )
            self.assertAlmostEqual(val, 12, places=6)
            val = h5utils.unit_cell.sample_periodic_grid(
                eps, lat.cartesianToFractional(gap + shift)
            )
            self.assertAlmostEqual(val, 1, places=6)

    def test_cartesian_cell_2D(self):
        """2D MPB data gives a single cartesian layer z=0."""
        d = os.path.join(os.path.dirname(h5utils.__file__), "data")
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "rods2d.h5")
            import shutil

            shutil.copy(os.path.join(d, "mpb_tri_rods-epsilon.h5"), h5file)
            h5utils.h5tovts.h5tovts(
                h5utils.h5tovts.h5tovts_parse_args(
                    [h5file, "--cartesian-cell", "-d", "data"]
                )
            )
            reader = vtk.vtkXMLImageDataReader()
            reader.SetFileName(os.path.join(tmpdir, "rods2d.cell.vti"))
            reader.Update()
            out = reader.GetOutput()
            self.assertEqual(out.GetDimensions()[2], 1)
            # Centered default cell, but the single layer stays at z=0.
            self.assertTrue(
                numpy.allclose(out.GetBounds(), (-0.5, 0.5, -0.5, 0.5, 0, 0))
            )
            arr = out.GetPointData().GetArray("data")
            origin_id = out.FindPoint(0, 0, 0)
            self.assertTrue(
                numpy.allclose(out.GetPoint(origin_id), (0, 0, 0), atol=1e-6)
            )
            self.assertAlmostEqual(
                arr.GetValue(origin_id), 12, places=6
            )  # rod at the origin

    @staticmethod
    def _write_skewed_file(tmpdir, N=48):
        """MPB-style file with a function that is periodic in the (skewed) lattice coordinates."""
        R = numpy.array([[0, 1, 1.5], [0.5, 0, 1.5], [0.5, 1, 0]])  # rows = a1, a2, a3

        def f(P):  # P cartesian, shape (..., 3)
            u = P @ numpy.linalg.inv(R.T).T  # lattice coordinates A^-1 P
            return (
                numpy.cos(2 * numpy.pi * u[..., 0])
                + 0.5 * numpy.sin(2 * numpy.pi * u[..., 1])
                + 0.25 * numpy.cos(2 * numpy.pi * u[..., 2])
            )

        u1d = (numpy.arange(N) - N // 2) / N  # MPB: lattice origin on index N//2
        U = numpy.stack(numpy.meshgrid(u1d, u1d, u1d, indexing="ij"), axis=-1)
        h5file = os.path.join(tmpdir, "skewed.h5")
        with h5py.File(h5file, "w") as h:
            h.create_dataset("data", data=f(U @ R))  # P = A f -> rows: f @ R
            h.create_dataset("lattice vectors", data=R)
        return h5file, f

    def test_unit_cell_any_origin_and_vectors(self):
        """Rotated/skewed cell vectors and shifted origin -> structured grid (.vts)."""
        from vtk.util.numpy_support import vtk_to_numpy

        origin = numpy.array([0.1, -0.2, 0.3])
        B = numpy.array([[0.3, 0.1, 0], [-0.1, 0.4, 0.1], [0, 0.2, 0.5]])
        res = (7, 8, 9)
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file, f = self._write_skewed_file(tmpdir)
            args = [h5file, "--cartesian-cell", "--cell-resolution", *map(str, res)]
            args += ["--cell-origin", *map(str, origin)]
            args += ["--cell-vectors", *map(str, B.flatten())]
            h5utils.h5tovts.h5tovts(h5utils.h5tovts.h5tovts_parse_args(args))
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "skewed.cell.vti")))
            reader = vtk.vtkXMLStructuredGridReader()
            reader.SetFileName(os.path.join(tmpdir, "skewed.cell.vts"))
            reader.Update()
            out = reader.GetOutput()
            dims = [0, 0, 0]
            out.GetDimensions(dims)
            self.assertEqual(tuple(dims), res)
            # points: P(s,t,u) = O + s*b1 + t*b2 + u*b3
            s_, t_, u_ = numpy.meshgrid(
                *[numpy.linspace(0, 1, n) for n in res], indexing="ij"
            )
            P = (
                origin
                + s_[..., None] * B[0]
                + t_[..., None] * B[1]
                + u_[..., None] * B[2]
            )
            pts = vtk_to_numpy(out.GetPoints().GetData()).reshape(res[::-1] + (3,))
            self.assertTrue(numpy.allclose(pts.transpose(2, 1, 0, 3), P))
            data = vtk_to_numpy(out.GetPointData().GetArray("data")).reshape(res[::-1])
            self.assertTrue(numpy.allclose(data.transpose(2, 1, 0), f(P), atol=1e-2))

    def test_unit_cell_custom_box(self):
        """Axis-aligned cell with another origin/size -> image data (.vti) with matching bounds."""
        from vtk.util.numpy_support import vtk_to_numpy

        with tempfile.TemporaryDirectory() as tmpdir:
            h5file, f = self._write_skewed_file(tmpdir)
            h5utils.h5tovts.h5tovts(
                h5utils.h5tovts.h5tovts_parse_args(
                    [h5file, "--cartesian-cell", "--cell-origin", "-1", "2", "0.5"]
                    + [
                        "--cell-size",
                        "0.5",
                        "2",
                        "1",
                        "--cell-resolution",
                        "6",
                        "7",
                        "8",
                    ]
                )
            )
            reader = vtk.vtkXMLImageDataReader()
            reader.SetFileName(os.path.join(tmpdir, "skewed.cell.vti"))
            reader.Update()
            out = reader.GetOutput()
            self.assertEqual(out.GetDimensions(), (6, 7, 8))
            self.assertTrue(numpy.allclose(out.GetBounds(), (-1, -0.5, 2, 4, 0.5, 1.5)))
            x, y, z = numpy.meshgrid(
                numpy.linspace(-1, -0.5, 6),
                numpy.linspace(2, 4, 7),
                numpy.linspace(0.5, 1.5, 8),
                indexing="ij",
            )
            P = numpy.stack([x, y, z], axis=-1)
            data = vtk_to_numpy(out.GetPointData().GetArray("data")).reshape((8, 7, 6))
            self.assertTrue(numpy.allclose(data.transpose(2, 1, 0), f(P), atol=1e-2))

    def test_unit_cell_equals_lattice_cell(self):
        """Cell vectors = lattice vectors: the output coordinates (s,t,u) are the lattice coordinates."""
        import shutil

        from vtk.util.numpy_support import vtk_to_numpy

        d = os.path.join(os.path.dirname(h5utils.__file__), "data")
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file = os.path.join(tmpdir, "rods3d.h5")
            shutil.copy(os.path.join(d, "mpb_tri_rods_3D-epsilon.h5"), h5file)
            with h5py.File(h5file, "r") as h:
                R = h["lattice vectors"][...]
            h5utils.h5tovts.h5tovts(
                h5utils.h5tovts.h5tovts_parse_args(
                    [h5file, "--unit-cell", "--cell-resolution", "3", "3", "3"]
                    + ["--cell-origin", "0", "0", "0"]
                    + ["--cell-vectors", *map(str, R.flatten())]
                )
            )
            reader = vtk.vtkXMLStructuredGridReader()
            reader.SetFileName(os.path.join(tmpdir, "rods3d.cell.vts"))
            reader.Update()
            out = reader.GetOutput()
            data = vtk_to_numpy(out.GetPointData().GetArray("data")).reshape(3, 3, 3)
            data = data.transpose(2, 1, 0)  # (s, t, u)
            for i in range(3):
                for j in range(3):
                    # rods on the lattice points (s,t in {0,1}), vacuum at s or t = 1/2
                    expected = 12 if (i != 1 and j != 1) else 1
                    self.assertTrue(numpy.allclose(data[i, j, :], expected, atol=1e-6))

    def test_unit_cell_bad_arguments(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            h5file, _ = self._write_skewed_file(tmpdir, N=8)
            parse = h5utils.h5tovts.h5tovts_parse_args
            bad = [
                "--cell-size 1 1 1 --cell-vectors 1 0 0 0 1 0 0 0 1",  # both given
                "--cell-vectors 1 0 0 2 0 0 0 0 1",  # b2 parallel to b1
                "--cell-size 1 0 1",  # zero volume
            ]
            for extra in bad:
                with (
                    self.subTest(extra=extra),
                    contextlib.redirect_stderr(io.StringIO()),
                    self.assertRaises(SystemExit),
                ):
                    parse([h5file, "--cartesian-cell", *extra.split()])

    def test_unit_cell_output_formats(self):
        """Default writes .cell.vts always (plus .cell.vti for a box along x, y, z); --cell-format selects."""
        from vtk.util.numpy_support import vtk_to_numpy

        res = (5, 6, 7)

        def run(extra, name):
            with tempfile.TemporaryDirectory() as tmpdir:
                h5file, _ = self._write_skewed_file(tmpdir, N=16)
                h5utils.h5tovts.h5tovts(
                    h5utils.h5tovts.h5tovts_parse_args(
                        [
                            h5file,
                            "--cartesian-cell",
                            "--cell-resolution",
                            *map(str, res),
                        ]
                        + extra
                    )
                )
                found = sorted(f for f in os.listdir(tmpdir) if ".cell." in f)
                if "skewed.cell.vts" in found and "skewed.cell.vti" in found:
                    a = vtk.vtkXMLStructuredGridReader()
                    a.SetFileName(os.path.join(tmpdir, "skewed.cell.vts"))
                    a.Update()
                    b = vtk.vtkXMLImageDataReader()
                    b.SetFileName(os.path.join(tmpdir, "skewed.cell.vti"))
                    b.Update()
                    # same points and same data in both files
                    for i in (0, 17, a.GetOutput().GetNumberOfPoints() - 1):
                        self.assertTrue(
                            numpy.allclose(
                                a.GetOutput().GetPoint(i), b.GetOutput().GetPoint(i)
                            )
                        )
                    self.assertTrue(
                        numpy.allclose(
                            vtk_to_numpy(a.GetOutput().GetPointData().GetArray("data")),
                            vtk_to_numpy(b.GetOutput().GetPointData().GetArray("data")),
                        )
                    )
                return found

        self.assertEqual(run([], "default"), ["skewed.cell.vti", "skewed.cell.vts"])
        self.assertEqual(run(["--cell-format", "vts"], "vts"), ["skewed.cell.vts"])
        self.assertEqual(run(["--cell-format", "vti"], "vti"), ["skewed.cell.vti"])
        # a rotated cell can only be a structured grid
        rotated = [
            "--cell-vectors",
            "0.7",
            "0.7",
            "0",
            "-0.7",
            "0.7",
            "0",
            "0",
            "0",
            "1",
        ]
        self.assertEqual(run(rotated, "rot"), ["skewed.cell.vts"])
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            run(rotated + ["--cell-format", "vti"], "rot-vti")

    def test_default_output_is_inline_binary(self):
        """By default, inline (non-appended) data files are written, which older ParaView versions can read."""
        h5file = os.path.join(
            os.path.dirname(h5utils.__file__), "data", "lattice-cartesian-epsilon.h5"
        )
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "eps.h5")
            with open(h5file, "rb") as src, open(target, "wb") as dst:
                dst.write(src.read())
            try:
                for extra in ([], ["--cartesian-cell"]):
                    args = h5utils.h5tovts.h5tovts_parse_args([*extra, target])
                    with contextlib.redirect_stdout(io.StringIO()):
                        h5utils.h5tovts.h5tovts(args)
                    for vts in glob.glob(os.path.join(tmp, "*.vts")):
                        self.assertNotIn(b"<AppendedData", open(vts, "rb").read())
                        reader = vtk.vtkXMLStructuredGridReader()
                        reader.SetFileName(vts)
                        reader.Update()
                        self.assertGreater(reader.GetOutput().GetNumberOfPoints(), 0)
            finally:
                # restore module defaults for other tests
                h5utils.h5utils.vtk_xml_writer_options.update(
                    data_mode="binary", compression="default"
                )

    def test_listing(self):
        print("Testing h5tovts listing:")
        d = os.path.join(os.path.dirname(h5utils.__file__), "data")
        f = os.listdir(d)
        f = glob.glob(os.path.join(d, "*.h5"))
        print(f"f: {f}")
        sys.argv = ["h5tovts", "--list"] + f
        h5utils.h5tovts.main()


if __name__ == "__main__":
    print("===direct execution===")
    unittest.main()
