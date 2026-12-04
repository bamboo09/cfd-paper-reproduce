"""Steady 2-D cavity by pseudo-time marching of the vorticity equation."""
import csv
import json
import platform
import sys
from pathlib import Path

import numpy as np


def solve(settings, output):
    n = settings["nodes_per_side"]
    re = settings["reynolds"]
    if not isinstance(n, int) or n < 5 or n % 2 == 0 or re <= 0:
        raise ValueError("expected an odd grid size >= 5 and positive Reynolds number")
    h = 1.0 / (n - 1)
    dt = min(0.2 * re * h**2, 0.3 * h)
    axis = np.linspace(0, 1, n)
    modes = np.arange(1, n - 1)
    sine = np.sqrt(2 / (n - 1)) * np.sin(np.pi * np.outer(modes, modes) / (n - 1))
    lam = 4 * np.sin(np.pi * modes / (2 * (n - 1)))**2 / h**2
    eigenvalues = lam[:, None] + lam[None, :]
    psi = np.zeros((n, n))  # array axes are y, x
    omega = np.zeros_like(psi)
    for step in range(settings["max_steps"] + 1):
        w = omega[1:-1, 1:-1]
        # Solve -Laplacian(psi) = omega with zero streamfunction on all walls.
        psi[1:-1, 1:-1] = sine @ ((sine.T @ w @ sine) / eigenvalues) @ sine.T
        u = (psi[2:, 1:-1] - psi[:-2, 1:-1]) / (2*h)
        v = -(psi[1:-1, 2:] - psi[1:-1, :-2]) / (2*h)
        omega[0, 1:-1] = -2 * psi[1, 1:-1] / h**2
        omega[-1, 1:-1] = -2 * psi[-2, 1:-1] / h**2 - 2/h
        omega[1:-1, 0] = -2 * psi[1:-1, 1] / h**2
        omega[1:-1, -1] = -2 * psi[1:-1, -2] / h**2
        east, west = omega[1:-1, 2:], omega[1:-1, :-2]
        north, south = omega[2:, 1:-1], omega[:-2, 1:-1]
        rhs = ((east + west + north + south - 4*w) / (re*h**2)
               - (u*(east-west) + v*(north-south)) / (2*h))
        residual = float(np.max(np.abs(rhs)))
        if not np.isfinite(residual):
            raise RuntimeError("non-finite vorticity residual")
        if residual < settings["max_abs_vorticity_rhs"]:
            break
        w += dt * rhs
    else:
        raise RuntimeError(f"steady criterion unmet; final residual {residual:.6g}")

    ux = np.zeros_like(psi)
    vy = np.zeros_like(psi)
    ux[1:-1, 1:-1], vy[1:-1, 1:-1] = u, v
    ux[-1, 1:-1] = 1.0  # the two lid corners take the side-wall value
    np.savez_compressed(output / "field.npz", x=axis, y=axis, u=ux, v=vy, psi=psi)
    with (output / "profiles.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "position", "value"])
        for name, samples in [("u_vertical", ux[:, n//2]), ("v_horizontal", vy[n//2, :])]:
            writer.writerows((name, s, val) for s, val in zip(axis, samples))
    print(json.dumps({"nodes": n, "steps": step, "pseudo_dt": dt,
                      "max_abs_vorticity_rhs": residual, "numpy": np.__version__,
                      "python": platform.python_version()}))


if __name__ == "__main__":
    recipe, destination = map(Path, sys.argv[1:])
    solve(json.loads(recipe.read_text())["settings"], destination)
