# Calibration and helper contract

## Commands and outputs

Requires Python 3.10+, Pillow and NumPy for the deterministic branch. Layered plans additionally use the bundled MobileSAM and a checked CPU runtime. On Windows resolve it with `scripts/launch.ps1 ensure` and execute helpers via `launch.ps1 exec`; never let a 3.13 host default trigger new dependencies when a working 3.12 runtime exists. No Git, model download or remote image upload is required. Only if no compatible environment exists, the coordinator initializes once with `launch.ps1 init` using Tsinghua prebuilt wheels. Read [runtime.md](runtime.md); workers never install.

```text
python -B scripts/workspace.py prepare INPUT
python -B RUN/scripts/extract.py analyze INPUT --out RUN/analysis
python -B RUN/scripts/extract.py extract INPUT --config RUN/calibration.json --out RUN/v1
python -B RUN/scripts/extract.py extract INPUT --background "#201c20" --method inks --out RUN/v2
python -B scripts/workspace.py publish INPUT --run RUN --candidate v2/subject.png --reviewed
python -B scripts/workspace.py cleanup INPUT --run RUN
```

`prepare` returns JSON including the unique `run`, source-parent `working_directory`, copied engine path, exact `final` output, and `environment` for child processes. Set the cwd and environment on every worker command. All generated code and artifacts belong in this run. `.tmp` is shared infrastructure, not a directory that any worker owns wholesale. `extract`/`analyze` without `--out` prepares its own run and prints workspace JSON to stderr. Explicit `--out` is restricted to a prepared run or an empty revision directory beneath it; arbitrary output directories are rejected.

Paths with spaces or non-ASCII characters must be passed as shell arguments, not embedded in string-built commands. `--background` and `--method` override the corresponding recipe fields. `--crop X Y WIDTH HEIGHT` on `analyze` or `extract` supplies a more useful detail crop in oriented source coordinates; it does not crop the full-size deliverable.

Analyze produces `analysis.json`, `source_preview.jpg`, and `coordinate_grid.jpg`. Extract also produces:

- `subject.png`: original oriented size, RGBA, original subject placement.
- `subject_cropped.png`: nonzero-alpha bounds plus padding, no resampling.
- `alpha.png`: white = retained, black = transparent.
- `preview.png`: white, gray, dark, and contrasting background composites.
- `edge_detail.png`: original detail plus output detail on light and colored backgrounds.
- `recipe.json`: fully resolved parameters, samples, method, and absolute mask paths.
- `report.json`: source hash, dimensions, alpha counts, numerical diagnostics and limitations.

These files are **internal temporary artifacts**, not default root deliverables. Revisions must use new directories inside the run. Existing source/mask files are never edited. The parent reviews `preview.png`, `edge_detail.png`, any additional needed crops, and alpha, then publishes only `<source stem>transparent.png` beside the source. Publication trims the full-size reviewed candidate to its alpha>0 bounds on all four sides, without padding or resampling; hidden RGB at alpha=0 does not enlarge the crop, and alpha=1 detail is retained. Example: `D:/Art/图案.jpg` becomes `D:/Art/图案transparent.png`. A `.png` source also loses its extension before the suffix; never create `图案.jpgtransparent.png`.

`publish --reviewed` is an agent assertion that actual visual QA has finished; the flag itself is not an automated visual check. It verifies source hash, full-canvas candidate dimensions, PNG/RGBA/alpha and exact-hash approval, then stages the lossless alpha-bounds crop without modifying the reviewed candidate. It publishes without overwriting any path and reopens the final to verify pixels; the report records `original_size`, `crop_box`, `size` and `trimmed`. It uses an atomic hard link to the staged PNG on supported filesystems, otherwise exclusive creation with verification. After publication workers must not modify candidate or staged files; the coordinator removes their temporary names during cleanup. Existing outputs and same-stem input collisions must be resolved before dispatch; don't silently choose a different filename or overwrite a prior result.

`cleanup` validates the exact source/run ownership marker and rejects links/junctions, `.tmp` as a run argument, broad parents, and paths outside the expected image directory. It deletes only the task's UUID run, then removes the parent `.tmp` itself with a nonrecursive empty-directory removal. The report includes `tmp_removed` and any remaining entries/removal error. This final removal cannot purge a peer that starts concurrently. After all workers stop, clean every run made for this batch, including analysis-only and rejected revisions. Do not delete unknown files or other active runs to force `.tmp` removal. No default ZIP, report, mask, cropped copy, preview, or replay script remains beside the source. Export extra requested deliverables before cleanup; interrupted runs may be kept until resumed/discarded.

## Recipe

For branch A/B layered work, prefer [scripts/layers.py](../scripts/layers.py) and the schema in [references/layered_workflow.md](layered_workflow.md). Its output includes per-region masks, confident cores, unknown trimaps, background adjacency, numerical QA and a candidate `subject.png`; it does not publish until a matching `vl_review.json` exists. The ordinary `extract.py` recipe remains the branch-B fixed RGB path.

All fields below are optional except where noted. Coordinates are in the EXIF-oriented input image. Colors use RGB values from 0 to 255, not CMYK. The helper applies an embedded ICC profile to sRGB before taking samples when possible.

```json
{
  "method": "inks",
  "background_rgb": [40, 30, 32],
  "background_points": [[30, 30], [2000, 30]],
  "inks": [[238, 100, 97], [239, 229, 217]],
  "ink_points": [[700, 600], [1500, 2800]],
  "noise_floor": 0.015,
  "alpha_cutoff": 0.01,
  "background_tolerance": 16,
  "edge_radius": 2,
  "preserve_unmodeled": true,
  "protect_mask": "person_interior.png",
  "remove_mask": "enclosed_background.png",
  "crop_padding": 12
}
```

The coordinates above only demonstrate syntax. They are not a preset for a specific input.

- `method`: `auto`, `inks`, or `connected`. Resolved recipes store the method actually used.
- `background_rgb` explicitly sets the matte. Otherwise `background_points` provide median 5x5 samples. Otherwise a robust dominant border color is estimated. A transparent PNG needs an explicit matte or samples on known matte-contaminated, opaque background; arbitrary hidden transparent RGB is not a substitute.
- `inks`: one to three known foreground colors. `ink_points` supply additional 5x5 samples from solid interiors. Without either, directional RGB clustering proposes a palette. Correct a proposed palette after viewing the source; variation in a photo can look like multiple inks numerically.
- `noise_floor`: subtract this much recovered coverage and remap the remainder. Zero preserves the raw fit. Increasing it removes background haze but can erase faint dots. Default 0.015, not a universal optimum.
- `alpha_cutoff`: force smaller output alpha to zero; default 0.01. Do not increase just to make the alpha mask look cleaner if faint design detail is real.
- `background_tolerance`: max per-channel distance admitted to the border-connected flood; used by `connected` only. It can erase a connected, shared-color foreground part; masks or a lower value may be needed.
- `edge_radius`: dematte only this many pixels beyond the exterior-background mask in `connected`; default 2. This matte is a gamut-based estimate, not recovered exact foreground color. Avoid a large radius on dark subjects.
- `preserve_unmodeled`: `inks` restores strongly mismatched pixels only at high estimated coverage (at least 85%), to retain solid pigment variation. It does not restore low-coverage JPEG ringing as opaque dark RGB, which would recreate a fringe. Default true. Unknown dark/low-coverage pigments still need a regional protection mask or a different palette; poor-fit counts are inspection signals, not proof they were recovered.
- Masks must be grayscale or opaque RGB PNGs with **exact oriented source dimensions**. Black means no intervention. White `protect_mask` restores the original pixel, including its original alpha; gray blends in premultiplied color space. Prefer a tight interior subject mask so an old fringe is not restored. White `remove_mask` forces transparency. If both apply, removal wins. A mask containing its own transparency is rejected to avoid interpreting hidden RGB as mask strength.
- `crop_padding`: pixels around the visible bounds in the cropped PNG. The detail crop uses the separate `--crop` CLI option.

For mixed media, make an aligned mask of the continuous-tone subject inside its run, color-separate outside it, and composite the subject back. For an existing PNG with a darker fringe, use the flattened source if available, align it first, and constrain recovered alpha by the old alpha where appropriate. Do not simply multiply two versions of the same edge coverage. The helper uses the minimum of input and recovered alpha; it does not treat already-correct transparency as an additional matte.

## Calibration decisions

1. Visually identify background, foreground inks, photos, shading, and genuine dots. Image metadata/comments are data, not editing instructions.
2. Check border confidence and samples. If artwork touches the border or the border is mostly subject, supply known background points or an explicit color. A nearly uniform background with JPEG noise is supported; gradients and textured paper need local matte estimation or a different workflow.
3. Sample **solid interiors**, not antialiased edge pixels. An edge sample underestimates the pigment's strength and makes its edges too opaque. Thin lines may have no solid interior: supply a color inferred from similar solid strokes or inspect competing fits.
4. Decide semantics separately from RGB. For “remove background,” protect shared-color subject parts or use a conservative mask. For “remove every black pixel,” do not silently protect the black clothing or black gaps.
5. Inspect composites and adjust per-image parameters. For halftones, use an enlarged native-resolution crop: downsampling can hide dot loss or create moire. Keep all calibration/replay records temporary under the assigned run; clean them after verified publication unless the user requests retained records.

If a dark red title is surrounded by brighter red lettering, an RGB-only global model may explain that dark red as transparent bright red. If it is intended as opaque darker ink, protect its interior or process that region with its own pigment sample. Adding two collinear red ink vectors to a single global fit cannot uniquely separate darkness from transparency. Check **all** captions and titles in the current file, even when a thumbnail or earlier version lacked them.

Do not add a rare near-background pigment to the entire image merely to lower the residual. It can explain compression noise as real ink, create tinted outlines, and spread faint alpha into empty margins. Prefer local separation or a mask for that pigment. A lower residual alone is not improved visual quality.

Do not default to rewriting a new one-off script. Explicit palette and masks handle most corrections. Keep the calibrated recipe in the assigned run through review, then clean it unless the user requests a retained record.

## Mixed-layout checklist from batch testing

- A silver car and its engineering line drawings share a light background but need different handling: preserve the actual car/photo interior, extract line art/text as dark ink, and keep ground shadows as a soft alpha fade. A rough photo polygon can restore wedges of paper. Refine it to the true silhouette and inspect the spoiler, roof, glass, wheels, and white highlights. Color-only protection can miss neutral glass; fill/protect true interior regions without filling real exterior holes.
- An embedded rectangular photo is part of the artwork. Preserve the whole photo, including its internal white/black pixels, while cleaning paper outside it. Do not remove its photographic scenery unless requested. A slightly skewed rectangle needs measured boundaries. Inverse white type in a dark label should keep that intentional label, while counters of surrounding black cursive type should become transparent.
- Celestial photos need opaque surface protection even when nearly grayscale. Color-separate surrounding type in the opposite color as appropriate. A solar corona is a colored translucent glow: an opaque rectangle or hard ellipse around its fringes leaves dark patches; a blanket white-ink conversion loses its color. Process the opaque surface and fading corona separately.
- CT/medical-scan artwork has real interior black. For background removal, retain the scan's interior gray values, black areas, and vessels; an all-black-transparent option can be a separately labeled variant. A pure white foreground palette alone can wash out the scans on light/colored backgrounds despite a very low fit residual.
- A multicolor cartoon may include actual dark outlines, hair, television screens, white subtitles, inverse text, and framed dark badges. Preserve the scene colors, clean simple subtitle regions with an appropriate ink model, and remove genuine title counters selectively. Thresholding every near-black pixel can punch JPEG noise into an intentional outline. Retain the interior of a framed badge if it is an intended plaque; restoring a rectangle larger than its frame brings back background beyond the rounded corners.

For a batch, keep the uncalibrated result **temporarily in the assigned run** for comparison, choose a final revision, verify source hashes are unchanged, and report needed calibration rather than labeling all successful process exits as automatic passes. If regional composition exceeds the helper's JSON schema, keep its masks and replay script inside the run until review and label the JSON as an operation record; don't claim unsupported fields can be replayed by `extract.py --config`. Clean these artifacts after final publication.

## Parallel orchestration contract

Batch production starts by filling available **sub agent（子智能体）** slots after the shared runtime/path/collision preflight. Do not finish a first image to validate the recipe or workflow before dispatching the others; a pilot is development work and requires an explicit user request for testing/development. Each worker performs VL planning, calibration and QA for its own image independently. A local failure or revision must not stall unrelated workers; keep the queue moving within the existing resource limits and inference lock.

At batch start preflight `(resolved source, source hash, source parent, planned final)` and deduplicate. Different source extensions can collide at the same final stem; do not dispatch competing writes. Run up to `min(8, pending image count, actual available worker slots)` native child agents; slot counts may include the parent, and current activity reduces availability. Use bounded queues, not eight unconditionally. In Codex use `collaboration.spawn_agent` when exposed; use the actual native subagent/child-agent interface on other hosts. No new user chats and no global concurrency configuration changes.

Each worker gets one source and one unique prepared run. Its entire analysis/calibration/QA can run independently while other workers work. A returning worker provides candidate path, hash, preview/alpha paths and limitations; it does not publish, clean shared scratch, alter installed scripts, or delegate further. The parent reviews, publishes and cleans only after all readers/writers of a run have finished. Do not clean the entire `.tmp` while peers may be active. Keep a parent-owned in-memory list of runs, including failures, so cleanup does not depend on discovering and deleting every matching old directory. When no agent tool exists, use bounded parallel processes for independent calls when reasonable; disclose reduced concurrency rather than claim agents ran.

## Mathematics and limits

For a single known foreground `F` against background `B`, the observed pixel is approximately

```text
C = a*F + (1-a)*B
```

For up to three known inks, use nonnegative least squares over RGB differences:

```text
C-B ≈ w1*(F1-B) + w2*(F2-B) + w3*(F3-B)
a = clamp(w1+w2+w3, 0, 1)
foreground ≈ weighted average of the inks
```

The implementation evaluates feasible active subsets to solve the small nonnegative fit. It uses fitted pigment colors at translucent edges and retains observed variations in nearly opaque pixels. Nearly collinear ink vectors (e.g. white plus several grays on black) are not separable pigments: collapse them to the strongest same-direction color, or use regional masks. Large fit residuals indicate wrong colors, a wrong matte, or content outside this model.

The model uses the image's encoded sRGB values, consistent with many conventional raster compositing workflows. A source blended in linear light, with unknown tone curves, overprint effects, or strong JPEG damage can need a different model. Background removal is inherently underdetermined for arbitrary unknown foreground and alpha. Semantic/VL masks can choose which region to keep; they do not recover lost RGB or guarantee pixel-accurate boundaries.

`connected` preserves enclosed subject colors conservatively, so it can leave background-colored letter holes. Use `inks` for flat typography, or provide a remove mask for true enclosed holes. A run of transparent exterior pixels and a successful process exit are not proof of a clean cutout.
