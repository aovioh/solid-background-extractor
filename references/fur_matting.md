# Fur and hair mode

Use this mode when the subject boundary is made of fine strands, plush, bristles, or translucent hair rather than a clean vector edge.

## Recipe

Declare the fur subject as a MobileSAM region with positive points in the solid interior and explicit background points around the outside. Set the plan base to:

```json
{
  "method": "transparent"
}
```

Declare neighboring typography as separate, tightly scoped `ink` regions. Do not start from a full-image ink or connected cutout and ask fur to repair it afterward; that lets old opacity and background noise reappear in the unknown band.

The renderer uses `scripts/fur_matte.py`. It erodes only to obtain reliable foreground seeds, identifies reliable exterior background seeds, solves the unknown band at two CPU resolutions with a closed-form matting Laplacian, and upsamples coefficients to the original image. It then demattes RGB using the quantized alpha that will actually be written to the PNG. The result owns its complete support, including pixels that the old base would have left opaque.

## Tuning

The `matting` object is optional:

```json
{
  "inner_width": 80,
  "outer_width": 164,
  "solve_long_side": 960,
  "max_iterations": 180,
  "solver_tolerance": 0.00002
}
```

`inner_width` is a source-pixel distance used to seed definite interior, not a request to make that many pixels opaque. Its default is 3.5% of the shorter image side (minimum 24 pixels); widening it unnecessarily can make dark, dense fur roots look like gray haze on white. `outer_width` contains uncertain strands, defaulting to 7% of the shorter side (minimum 32). Increase the outer width when the mask is a tight SAM silhouette and the source has long wisps; reduce it when nearby artwork is being included. Keep `solve_long_side` at 960 for normal large artwork; 768 is a reasonable CPU fallback. The solver must report a small residual. A relative residual above 0.01 fails numerical QA. Reaching the iteration cap with a smaller residual is a warning, not an automatic failure; actual enlarged light/color edge review is still required. Do not publish any candidate with numerical errors.

`background_noise` is an optional measured max-channel noise threshold in source 0..255 units (allowed 0.1..16). Automatic calibration uses only exterior pixels consistent with the sampled background; unrelated lettering outside the fur support must not influence it. For an existing RGBA input, the solver first composites straight RGB over the supplied matte so invisible hidden RGB cannot affect the result, and caps the output by the original alpha. Prefer the aligned flattened original when repairing a cutout whose earlier alpha already discarded hairs; this solver cannot recover RGB details that are absent from that cutout.

## Review

View the candidate on white, gray, near-black, and a saturated contrasting background. Enlarge an ear, cheek, wrist/claw edge, and the lowest fur fringe. Check that:

- the solid interior does not acquire a ring where the solver meets it;
- dark eyes, mouth, nostrils, and shadows remain opaque inside the subject;
- fine strands fade continuously instead of turning into a uniform halo;
- known exterior pixels are fully transparent and have RGB zero;
- a colored background does not reveal black matte contamination.

This remains known-matte estimation, not recovery of a hidden original layer. If the source contains hair against a textured or changing background, use a different segmentation/matting workflow instead of widening the background tolerance.
