# Layered workflow contract

This is a processing plan for one flattened image, not a promise to recover a hidden PSD. Coordinates are EXIF-oriented original pixels. All paths are inside the owned run under the source parent's `.tmp`.

## Minimal plan

```json
{
  "schema_version": 1,
  "source_sha256": "...",
  "oriented_size": [1152, 1728],
  "vl_review": {
    "inspected": true,
    "branch": "A",
    "background_kind": "solid",
    "removal_intent": "exterior_background",
    "reason": "太阳表面、日冕和白字需要不同处理"
  },
  "background": {
    "rgb": [0, 0, 0],
    "known_points": [[20, 20]],
    "tolerance": 16
  },
  "base": {
    "method": "inks",
    "inks": [[255, 255, 255]],
    "noise_floor": 0.015,
    "alpha_cutoff": 0.01,
    "preserve_unmodeled": false
  },
  "regions": [
    {
      "id": "solar_surface",
      "kind": "opaque_subject",
      "priority": 20,
      "selector": {
        "backend": "mobilesam",
        "expected_instances": 1,
        "fill_holes": true,
        "targets": [{"box": [235, 337, 935, 1055], "positive": [[587, 695]], "negative": []}]
      },
      "edge": {"width": 4, "outward": 2}
    },
    {
      "id": "corona",
      "kind": "glow",
      "around": "solar_surface",
      "priority": 30,
      "radius": 35,
      "inner_width": 5,
      "min_chroma": 6,
      "noise_floor": 0.01
    },
    {
      "id": "white_type",
      "kind": "ink",
      "priority": 10,
      "selector": {"backend": "adjacent", "radius": 2, "box": [100, 100, 1050, 1600]},
      "inks": [[255, 255, 255]],
      "settings": {"noise_floor": 0.012, "alpha_cutoff": 0.008}
    }
  ],
  "iteration": 0
}
```

`branch B` may still contain multiple targets if a page has repeated objects; it simply does not require different region methods. `branch A` is for genuinely different treatment such as text plus opaque subject plus glow.

## Region rules

| Kind | Required behavior |
| --- | --- |
| `ink` | Apply known-color RGB separation. Preserve counters and thin lines; use `adjacent`, a tight box, or a mask to scope it. Never use the entire image as an ink region for a mixed photo. |
| `opaque_subject` | MobileSAM generates candidate masks. Check points, area and box contact. Erode to a confident core, restore source RGB/alpha only in the core, and solve a narrow unknown band. |
| `panel` | Like an opaque subject, but treat a QR, black label, plaque or graphic panel as one intentional layer. A rectangle may not restore paper outside a rounded/skewed panel. |
| `fur` | MobileSAM is only a trimap prior. Use `base.method=transparent` and the bundled multiscale closed-form matting backend; fur replaces its support rather than taking the more opaque of two estimates. See [fur_matting.md](fur_matting.md). |
| `glow` | Derive a fading alpha from color/brightness near a subject. Never restore original RGB as fully opaque throughout the glow. Solar corona and smoke must stay separate from a hard subject core. |
| `remove` | Force transparency only with a concrete VL reason, such as a known external hole. A black area inside a mouth, CT slice or letter is not automatically removable. |

MobileSAM targets are assigned one object each. A candidate is valid only when positive points lie inside, negative/background points lie outside, the candidate stays within its box according to `max_outside_box_fraction`, its area is plausible, and it is not a duplicate of another target. Empty masks, all-zero masks, full-frame masks, candidate duplicates and missing expected instances fail the run.

For CT-like repeated subjects, set `selector.refine_outline` to `contrast_component` and `contrast_threshold` to a source-calibrated value (often near 30 on a black matte). MobileSAM supplies the semantic search domain; original-resolution contrast finds the dominant overlapping contour, then fills its enclosed interior. This avoids restoring coarse SAM black arcs outside the skull. Do not use this option blindly for fur or a silhouette with true open holes. Never combine global `lum_ge/lum_le`, convex hull and broad feathering as a substitute for a selected subject.

`selector.backend=adjacent` uses a configurable pixel radius around the known exterior background, optionally clipped by `selector.box`; it scopes an ink/edge operation, not an automatic semantic remove. Enclosed background candidates are evidence only. They are not all deleted.

The `transparent` base is accepted by `layers.py` only; it is not an `extract.py` method. For revisions when the default final already exists, `workspace.py prepare INPUT --candidate-only` permits scratch work but does not permit overwriting that final. Publish a specifically requested comparison/revised version with `publish ... --output-name <alternate-basename>.png`; the helper checks that it is directly beside the source, differs from the source, and does not already exist. Ordinary runs keep the default `<source-stem>transparent.png` name.

Run commands after `workspace.py prepare`, setting the returned cwd/environment:

```text
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 ensure
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 exec <run>/scripts/layers.py render INPUT --run <run> --plan <run>/plan.json --revision v1
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 exec <run>/scripts/layers.py review INPUT --run <run> --revision v1 --evidence <run>/review_v1.json
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 exec workspace.py publish INPUT --run <run> --candidate v1/subject.png --reviewed
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 exec workspace.py cleanup INPUT --run <run>
```

Normal `ensure`/`exec` calls are offline. If no compatible interpreter/environment exists, only the coordinator runs `launch.ps1 init` once; never list it in every-image steps or delegate it to workers. It first discovers a usable existing interpreter (including a version different from the host default), and only then considers first setup via Tsinghua. A copied skill remaps local dependency directories before stale absolute paths. See [runtime.md](runtime.md). Model source/weights are already bundled: no Git/SAM downloads are part of initialization.

## QA and revision

Before VL review, `layers.py` writes:

- `background_exterior.png` and `background_enclosed_candidates.png`;
- per-region `*_mask.png`, `*_core.png`, `*_trimap.png`, `*_background_adjacency.png` and candidate layers;
- `region_overlay.jpg`, `preview.png`, `edge_detail.png`, `alpha.png`;
- `pipeline_report.json` with errors, warnings, core preservation, adjacency overlap and MobileSAM evidence.

The core equality check proves only that a selected core was restored. It does not prove the core selection is correct. VL must inspect the overlay and enlarged edge on light/dark/colored backgrounds. It records:

```json
{
  "decision": "pass",
  "candidate_sha256": "...",
  "viewed": ["light", "dark", "color", "alpha", "region_overlay", "edge_detail"],
  "notes": "太阳球面保留；日冕不透明度连续；文字无黑边",
  "failed_regions": []
}
```

`revise` must name failed regions and use a new revision. It may adjust target points, boxes, edge width, glow radius or ink scope. It may not turn a `fur`/`glow` region into an opaque restore merely to hide a visual problem. Two revisions are allowed; then report `blocked` with the evidence.

## Why this is not a full layer extractor

Flattening is many-to-one: an opaque dark foreground and a translucent light foreground over a dark matte can produce similar RGB. MobileSAM supplies semantic region candidates; topology supplies contact relationships; RGB equations remove known matte contribution; unknown edge pixels require matting assumptions. The result is a reviewed transparent composition, not guaranteed recovery of the original hidden layers or an editable PSD.
