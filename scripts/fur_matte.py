"""CPU, known-background matting for hair/fur, separate from hard-edge dematting.

The SAM mask is only a spatial prior. A multiscale closed-form matting
Laplacian solves the unknown band; local RGB regressions transfer its alpha
back to the original pixels. No learned model or extra dependency is needed.
"""
from __future__ import annotations

import time
import inspect

import numpy as np
from PIL import Image
from scipy import ndimage as nd
from scipy.sparse.linalg import LinearOperator, cg

ALGORITHM_VERSION = "fur-cf-3"


def resize(array, shape, nearest=False):
    resample = Image.Resampling.NEAREST if nearest else Image.Resampling.BILINEAR
    h, w = shape
    if array.ndim == 3:
        return np.stack([resize(array[..., c], shape, nearest) for c in range(array.shape[2])], axis=2)
    return np.asarray(Image.fromarray(array.astype(np.float32)).resize((w, h), resample)).copy()


def smoothstep(value):
    value = np.clip(value, 0, 1)
    return value * value * (3 - 2 * value)


def box_mean(value, radius):
    size = (2 * radius + 1, 2 * radius + 1) + ((1,) if value.ndim == 3 else ())
    return nd.uniform_filter(value, size=size, mode="constant")


def regression(image, radius=1, epsilon=1e-7):
    """Prepare window statistics, including only full windows at the border."""
    image = image.astype(np.float64, copy=False)
    mean = box_mean(image, radius)
    covariance = np.empty((*image.shape[:2], 3, 3), np.float64)
    for c in range(3):
        for d in range(c, 3):
            value = box_mean(image[..., c] * image[..., d], radius) - mean[..., c] * mean[..., d]
            covariance[..., c, d] = value
            covariance[..., d, c] = value
        covariance[..., c, c] += epsilon
    inverse = np.linalg.inv(covariance)
    valid = np.zeros(image.shape[:2], np.float32)
    valid[radius:-radius, radius:-radius] = 1
    return mean, inverse, valid


def coefficients(image, alpha, radius=2, epsilon=1e-5):
    mean, inverse, valid = regression(image, radius, epsilon)
    mean_alpha = box_mean(alpha, radius)
    cross = box_mean(image * alpha[..., None], radius) - mean * mean_alpha[..., None]
    slopes = np.einsum("...ij,...j->...i", inverse, cross, optimize=True)
    intercept = mean_alpha - np.sum(slopes * mean, axis=2)
    weight = np.maximum(box_mean(valid, radius), 1e-6)
    slopes = box_mean(slopes * valid[..., None], radius) / weight[..., None]
    intercept = box_mean(intercept * valid, radius) / weight
    return slopes, intercept


def solve_level(image, foreground, background, initial, max_iterations, tolerance):
    """Solve the Dirichlet matting system without allocating a sparse H*W matrix."""
    image = image.astype(np.float64, copy=False)
    radius = 1
    mean, inverse, valid = regression(image, radius, 1e-7)
    count = box_mean(valid, radius) * 9
    unknown = ~(foreground | background)
    fixed = foreground.astype(np.float64)
    prior_weight = 2e-4

    def laplacian(value):
        mean_value = box_mean(value, radius)
        cross = box_mean(image * value[..., None], radius) - mean * mean_value[..., None]
        slope = np.einsum("...ij,...j->...i", inverse, cross, optimize=True)
        intercept = mean_value - np.sum(slope * mean, axis=2)
        prediction = box_mean(intercept * valid, radius) * 9
        prediction += np.sum(image * (box_mean(slope * valid[..., None], radius) * 9), axis=2)
        return count * value - prediction

    rhs = -laplacian(fixed)[unknown] + prior_weight * initial[unknown]

    def multiply(vector):
        value = np.zeros(unknown.shape, np.float64)
        value[unknown] = vector
        return laplacian(value)[unknown] + prior_weight * vector

    n = int(unknown.sum())
    if not n:
        return fixed, {"unknown_pixels": 0, "iterations": 0, "relative_residual": 0.0, "converged": True}
    operator = LinearOperator((n, n), matvec=multiply, dtype=np.float64)
    iterations = 0

    def progress(_):
        nonlocal iterations
        iterations += 1

    # SciPy 1.11 (allowed by the existing runtime) calls this argument tol;
    # newer SciPy uses rtol. Do not break a previously compatible CPU runtime.
    relative_tolerance = {"rtol" if "rtol" in inspect.signature(cg).parameters else "tol": tolerance}
    solution, info = cg(operator, rhs, x0=initial[unknown], **relative_tolerance, atol=1e-7,
                        maxiter=max_iterations, callback=progress)
    residual = float(np.linalg.norm(multiply(solution) - rhs) / max(float(np.linalg.norm(rhs)), 1e-8))
    if info < 0 or not np.isfinite(solution).all():
        raise ValueError("Fur matting solver failed; do not fall back to an opaque SAM silhouette.")
    result = fixed.copy()
    result[unknown] = np.clip(solution, 0, 1)
    return result, {"unknown_pixels": n, "iterations": iterations,
                    "relative_residual": residual, "converged": info == 0}


def physical_lower_bound(image, background):
    positive = np.maximum(image - background, 0) / np.maximum(1 - background, 1e-6)
    negative = np.maximum(background - image, 0) / np.maximum(background, 1e-6)
    return np.max(np.maximum(positive, negative), axis=2)


def matte(rgb, old_alpha, mask, background_rgb, settings=None):
    """Return RGBA, exact core, spatial support, and solver/edge diagnostics.

    Work is bounded by solve_long_side; original-resolution RGB supplies the
    fine strands at upsampling. Thresholds refer to the 0..255 source scale.
    """
    started = time.perf_counter()
    settings = dict(settings or {})
    allowed = {"inner_width", "outer_width", "solve_long_side", "max_iterations", "solver_tolerance", "background_noise"}
    if set(settings) - allowed:
        raise ValueError("Unknown fur matting setting: " + ", ".join(sorted(set(settings) - allowed)))
    h, w = mask.shape
    short = min(h, w)
    inner = int(settings.get("inner_width", max(24, round(short * .035))))
    outer = int(settings.get("outer_width", max(32, round(short * .07))))
    long_side = int(settings.get("solve_long_side", 960))
    max_iterations = int(settings.get("max_iterations", 180))
    tolerance = float(settings.get("solver_tolerance", 2e-5))
    if not 4 <= inner <= 512 or not 4 <= outer <= 512:
        raise ValueError("fur inner_width/outer_width must be 4..512 original pixels.")
    if not 256 <= long_side <= 1536 or not 10 <= max_iterations <= 500:
        raise ValueError("fur solve_long_side/max_iterations must be 256..1536 / 10..500.")
    if not 1e-7 <= tolerance <= .01:
        raise ValueError("fur solver_tolerance must be 1e-7..0.01.")
    if not mask.any() or mask.all():
        raise ValueError("Fur needs a nonempty subject prior with exterior background.")
    distance_in = nd.distance_transform_edt(mask).astype(np.float32)
    distance_out = nd.distance_transform_edt(~mask).astype(np.float32)
    core = distance_in >= inner
    support = distance_out <= outer
    if not core.any():
        raise ValueError("Fur prior has no deep core; reduce inner_width or refine this subject.")
    bg = np.asarray(background_rgb, np.float32) / 255
    source_coverage = old_alpha.astype(np.float32) / 255
    observation = rgb.astype(np.float32) / 255
    # A partly transparent input contains straight foreground RGB, not a
    # flattened matte observation. Composite it first. Fully transparent
    # hidden RGB then has exactly zero influence on any window statistics.
    observation = observation * source_coverage[..., None] + bg * (1 - source_coverage[..., None])
    # Center on the known matte before local covariance calculations. This
    # makes white-background cancellation as stable as the black-background
    # case instead of subtracting two nearly-one float32 window statistics.
    image = observation - bg
    contrast = np.max(abs(image), axis=2)
    exterior = ~support
    # Other explicitly scoped objects/text may sit outside this fur region.
    # Their RGB cannot be used to estimate noise of the known solid matte.
    # Calibrate only exterior pixels already consistent with that matte;
    # absence of such samples is an error, not permission to erase artwork.
    calibration = exterior & (contrast * 255 <= 8)
    samples = contrast[calibration] * 255
    if not samples.size and "background_noise" not in settings:
        raise ValueError("No reliable exterior matte samples for fur; refine the background or supply measured background_noise.")
    measured = float(np.percentile(samples, 99.5)) if samples.size else 1.0
    noise = float(settings.get("background_noise", max(1.5, measured + .5)))
    if not .1 <= noise <= 16:
        raise ValueError("Fur exterior is not the calibrated solid background; refine support/background instead of raising the noise threshold.")
    # Only the uncertain edge may acquire background seeds; internal black
    # eyes/mouth/shadows in the confident subject never become background.
    known_background = exterior | ((contrast * 255 <= noise) & ~mask) | (old_alpha == 0)
    foreground = core & (old_alpha > 0)
    prior = smoothstep((distance_in - distance_out + outer) / (inner + outer))
    prior[known_background] = 0
    prior[foreground] = 1
    current = prior
    levels = []
    target = min(long_side, max(h, w))
    for side in sorted(set((min(320, target), target))):
        scale = side / max(h, w)
        shape = (max(5, round(h * scale)), max(5, round(w * scale)))
        small = resize(image, shape)
        # Downsample the source before finding noise seeds, so an isolated fine
        # strand is not labeled background from a nearest-neighbor trimap pixel.
        fg = resize(foreground.astype(np.float32), shape) > .999
        outside = resize(exterior.astype(np.float32), shape) > .999
        prior_outside = resize(mask.astype(np.float32), shape) < .001
        background = outside | ((np.max(abs(small), axis=2) * 255 <= noise) & prior_outside)
        current, stats = solve_level(small, fg, background, resize(current, shape), max_iterations, tolerance)
        levels.append({"size": [shape[1], shape[0]], **stats})
    slopes, intercept = coefficients(small, current)
    alpha = resize(intercept, (h, w))
    for channel in range(3):
        alpha += resize(slopes[..., channel], (h, w)) * image[..., channel]
    alpha = np.clip(alpha, 0, 1)
    # A zero-derivative approach to the core avoids a hard restore seam after
    # coefficient upsampling. This is an opacity floor, not a blur of the hair.
    approach = smoothstep(np.clip((distance_in - inner * .65) / (inner * .35), 0, 1))
    alpha = np.maximum(alpha, approach)
    alpha = np.maximum(alpha, physical_lower_bound(observation, bg))
    alpha[known_background] = 0
    alpha[foreground] = 1
    alpha[~support] = 0
    alpha = np.minimum(alpha, old_alpha / 255)
    # Quantize alpha first, then dematte RGB using the stored coverage. This
    # prevents tiny alpha rounding from magnifying edge colors on recomposition.
    stored_alpha = np.rint(alpha * 255).astype(np.uint8)
    coverage = stored_alpha.astype(np.float32) / 255
    color = (observation - (1 - coverage[..., None]) * bg) / np.maximum(coverage[..., None], 1 / 255)
    result = np.dstack((np.rint(np.clip(color, 0, 1) * 255).astype(np.uint8), stored_alpha))
    result[foreground, :3] = rgb[foreground]
    result[stored_alpha == 0, :3] = 0
    reconstructed = result[..., :3].astype(np.float32) * coverage[..., None] + np.asarray(background_rgb) * (1 - coverage[..., None])
    error = np.max(abs(reconstructed - observation * 255), axis=2)
    boundary = support & ~foreground
    report = {"algorithm": ALGORITHM_VERSION, "seconds": time.perf_counter() - started,
              "inner_width": inner, "outer_width": outer, "background_noise": noise,
              "background_calibration_pixels": int(calibration.sum()),
              "levels": levels, "core_pixels": int(foreground.sum()),
              "unknown_pixels": int((support & ~foreground & ~known_background).sum()),
              "exterior_nonzero_alpha": int(np.count_nonzero(stored_alpha[~support])),
              "boundary_reconstruction_p99": float(np.percentile(error[boundary], 99)),
              "boundary_partial_alpha_pixels": int(((stored_alpha > 0) & (stored_alpha < 255) & boundary).sum())}
    return result, foreground, support, report
