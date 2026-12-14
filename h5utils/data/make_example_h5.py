#!/usr/bin/env python3
"""
Write two synthetic MPB-style example files used to test --cartesian-cell / --unit-cell:

* fcc_spheres-epsilon.h5      : FCC lattice a1=(0,.5,.5), a2=(.5,0,.5), a3=(.5,.5,0), spheres of
                                radius 0.15 (epsilon 12) on every lattice point, epsilon 1 elsewhere.
* skewed_function-epsilon.h5  : skewed lattice a1=(0,1,1.5), a2=(.5,0,1.5), a3=(.5,1,0), with the periodic function
                                f = cos(2 pi u1) + 0.5 sin(2 pi u2) + 0.25 cos(2 pi u3), u = A^-1 P (lattice coordinates).

Both use the MPB grid convention: the lattice origin is on grid index N//2, i.e. grid point i is at the
lattice coordinate (i - N//2)/N, and the endpoint is not duplicated.
Datasets: "data" and "lattice vectors" (rows = a1, a2, a3), like the files MPB writes.
"""

import itertools

import h5py
import numpy as np


def mpb_grid(N):
    """Lattice coordinates (N, N, N, 3) of the MPB grid points."""
    u = (np.arange(N) - N // 2) / N
    return np.stack(np.meshgrid(u, u, u, indexing="ij"), axis=-1)


def write(filename, R, f, N):
    # P = A f, A has the lattice vectors as columns -> f @ R with R rows
    P = mpb_grid(N) @ R
    with h5py.File(filename, "w") as h:
        h.create_dataset("data", data=f(P))
        h.create_dataset("lattice vectors", data=R)
    print(f"wrote {filename}: data {N}x{N}x{N}, lattice vectors\n{R}")


def fcc_spheres(N=48, radius=0.15, eps_in=12.0, eps_out=1.0):
    R = np.array([[0, 0.5, 0.5], [0.5, 0, 0.5], [0.5, 0.5, 0]])
    shifts = np.array(list(itertools.product(range(-3, 4), repeat=3))) @ R

    def f(P):  # periodic: distance to the nearest lattice point
        flat = P.reshape(-1, 3)
        out = np.empty(len(flat))
        for i in range(0, len(flat), 20000):
            c = flat[i : i + 20000]
            d = np.min(np.linalg.norm(c[:, None, :] - shifts, axis=-1), axis=-1)
            out[i : i + 20000] = np.where(d < radius, eps_in, eps_out)
        return out.reshape(P.shape[:-1])

    write("fcc_spheres-epsilon.h5", R, f, N)


def skewed_function(N=48):
    R = np.array([[0, 1, 1.5], [0.5, 0, 1.5], [0.5, 1, 0]])

    def f(P):
        u = P @ np.linalg.inv(R.T).T  # lattice coordinates A^-1 P
        return (
            np.cos(2 * np.pi * u[..., 0])
            + 0.5 * np.sin(2 * np.pi * u[..., 1])
            + 0.25 * np.cos(2 * np.pi * u[..., 2])
        )

    write("skewed_function-epsilon.h5", R, f, N)


if __name__ == "__main__":
    fcc_spheres()
    skewed_function()
