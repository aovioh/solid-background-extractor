---
name: solid-background-extractor
description: "Remove solid or nearly solid backgrounds from raster artwork, logos, lettering, halftone prints, and mixed layouts. Use for 去背景、抠图、去黑底、去白底、清理文字黑边 when the background is a single color. VL-planned regions and bundled MobileSAM can provide subject priors; RGB separation and edge review preserve smooth alpha. Complex photographic backgrounds need a different segmentation workflow."
---

# Solid Background Extractor

Produce a transparent PNG with clean, smooth edges by estimating background coverage and removing its color from edge RGB. Do not replace the artwork with a generated interpretation or trace/retype it unless requested.

## Intent and automatic execution

For “帮我把这张图的背景去掉,” inspect the image, calibrate, process, visually check, and deliver the PNG. Choose routine settings yourself; do not make the user learn channels or supply a parameter recipe. Keep automatic skill selection enabled.

## Workspace, filenames, and cleanup

Use **each source image's containing directory** as the working directory; a batch spanning folders has one root per source, not a new batch folder. All per-image scripts, copied helpers, masks, calibration JSON, revisions, logs, previews, dependency scratch, and other temporary artifacts belong under that root's **`.tmp/`**. The installed reusable skill files stay in the skill directory.

The only default deliverable is the original-size RGBA PNG directly beside the source, named **`<source stem>transparent.png`**: `图案.jpg` becomes `图案transparent.png`. Drop the source extension, append literal `transparent`, and use `.png`; do not add `_transparent`, create a result folder, or generate extra ZIP/cropped/preview/report deliverables unless requested. Never overwrite a source or an existing deliverable silently. Preflight duplicate sources and final-name collisions, including `a.jpg` and `a.png` in the same folder.

Use [scripts/workspace.py](scripts/workspace.py) to prepare unique owned `.tmp/solid-background-<id>/` runs, publish a visually reviewed PNG, and clean only those runs. It copies the helpers into the run, reports the image-parent working directory and temporary environment variables, and records the source hash. Set those environment variables on child processes; use `-B` when launching Python to prevent bytecode beside shared skill files. New per-image code must be written inside its assigned run. Read the command contract in [references/calibration.md](references/calibration.md).

Inspect all previews and resolve adjustments **before** publishing. The coordinator verifies the final PNG, then cleans every run it created, including failed/rejected revisions, after all users of that run have stopped. Leave `.tmp` empty when it contains only this task's artifacts. Never purge preexisting unknown files or another active run; leave them intact and mention remaining unrelated entries if necessary. Reject symlinks/junctions or ownership/path mismatches during cleanup. Interrupted work can retain its owned scratch until resumed or explicitly discarded. User-requested audit/replay artifacts must be exported to an explicitly agreed destination before cleanup; do not leave them in the image root by default.

## Parallel batches across agent hosts

**批量任务直接并行，不先串行试跑首张。** 完成一次共享运行时检查、路径去重和成品命名冲突检查后，立即向可用的 **sub agent（子智能体）** 分发独立图片，尽量填满允许的并发槽位。不得以“先跑通一张、确认配方或流程、再分发其余图片”为默认前置步骤；这属于开发验证，只有用户明确要求测试或开发 Skill 时才执行。每个子智能体独立完成自己图片的 VL 分析、配方选择、处理与验收，不需要等待首张结果，也不要求所有图片共用首张配方。某张图失败或需要局部调整时，只处理该图，其他图片继续执行。共享运行时的必要首次初始化、现有模型推理锁和实际资源限制仍按原规则执行，不构成首张图片试运行。

Use native **sub agent（子智能体）** / child agents for independent images when available; this skill explicitly authorizes delegation within the user's image-processing request. In WorkBuddy, explicitly request **子智能体** when dispatching work so the host recognizes the delegation intent. The concurrency cap is **at most 8 sub agent（子智能体） workers across this batch**, further limited by pending images, actual available agent slots, and memory. Do not change host/global settings to reach eight. In this Codex environment the native entry point is `collaboration.spawn_agent`; Claude Code, WorkBuddy, or another host must use the sub agent（子智能体） interface actually exposed there, with its native tool name. Do not invent tool names or use new user-owned chats as a substitute.

The parent/coordinator deduplicates paths, checks final-name conflicts, prepares and assigns disjoint per-image runs, and queues excess images. Each worker reads the source, calibrates, produces candidate RGBA and inspection evidence, and visually reviews its image. Give it the exact source, image-parent cwd, assigned run, requested removal semantics, skill path, and expected report. Workers may edit their own copied/per-image scripts; they must not modify shared skill files, publish final root files, clean `.tmp`, or spawn further agents. Workers return the selected candidate path, source hash, inspection paths, and limitations. The parent reviews returned evidence, publishes using the helper, and performs cleanup. Keep workers busy by reusing freed slots for queued images. If native delegation is unavailable or repeatedly fails, use bounded parallel tool processes where possible and report the fallback honestly; quality checks still apply. Single images ordinarily do not need multiple workers.

Distinguish these intents:

- **Remove the background**: retain colors belonging to the subject, including subject areas identical to the background. Protect them with a tight mask when necessary. A rectangular subject bounding box is not a sufficient mask.
- **Remove all black/white/a specified color**, including halftone gaps: color separation throughout the image is appropriate. Shared-color shadows will become transparent; say so briefly in the delivery.
- **Clean an existing cutout**: preserve existing transparency. Prefer an available flattened original for estimating coverage. Align it by measured pixel correspondence, not assumed crop offsets. Do not blindly multiply old alpha by recovered alpha, which can thin edges twice.

If intent changes a material part of the image and cannot be inferred, ask one focused question while analyzing. If uncertain, provide a subject-preserving primary result and a labeled all-color-removed alternative when useful.

## Reusable engine, image-specific calibration

Use [scripts/layers.py](scripts/layers.py) for layered plans and [scripts/extract.py](scripts/extract.py) for fixed RGB calculation. MobileSAM source, Apache-2.0 license, provenance and checkpoint are bundled under [vendor/MobileSAM](vendor/MobileSAM). **Do not install Git, clone SAM, download model weights, or pip-install packages during ordinary image work.**

On Windows use [scripts/launch.ps1](scripts/launch.ps1), which works without a preinstalled Python. `ensure` selects and records an existing compatible interpreter plus shared dependencies without network access. A host's default Python 3.13 must reuse a working registered Python 3.12 rather than create another Torch environment. `exec` runs every helper through that selected interpreter; pass the installed script name or an absolute copied-script path. The parent resolves once per batch and gives workers the returned runtime/environment; workers never initialize dependencies. Direct Python calls to the main helpers also redirect before importing binary packages.

Only when `ensure` reports that **no compatible runtime exists**, the coordinator runs `launch.ps1 init` once. It first rechecks reuse, provisions portable Python 3.12 only if needed, and installs prebuilt Windows wheels from Tsinghua into the shared skill `.runtime`, with an installation lock and persistent download cache. It never compiles from source, uses Git, fetches SAM, upgrades a working runtime, or silently switches to a foreign index. An incomplete existing runtime is preserved and diagnosed instead of repeatedly reinstalled. Read [references/runtime.md](references/runtime.md) for first setup, interpreter registration, copied skills and offline use.

Codex is not required. On a WorkBuddy-only Windows machine without Python, `launch.ps1 init` runs under Windows PowerShell, installs a skill-owned portable interpreter at `.runtime/python312/python.exe`, then its packages at `.runtime/cpu-py312`. `cpu-py312` alone is a dependency folder, not an interpreter. When exporting this skill, omit machine-specific runtime registrations/caches rather than requiring the author's Codex paths.

```text
powershell -NoProfile -ExecutionPolicy Bypass -File <skill-dir>/scripts/launch.ps1 ensure
powershell -NoProfile -ExecutionPolicy Bypass -File <skill-dir>/scripts/launch.ps1 exec workspace.py prepare input.jpg
powershell -NoProfile -ExecutionPolicy Bypass -File <skill-dir>/scripts/launch.ps1 exec <run>/scripts/extract.py analyze input.jpg --out <run>/analysis
powershell -NoProfile -ExecutionPolicy Bypass -File <skill-dir>/scripts/launch.ps1 exec <run>/scripts/extract.py extract input.jpg --config <run>/recipe.json --out <run>/v1
powershell -NoProfile -ExecutionPolicy Bypass -File <skill-dir>/scripts/launch.ps1 exec workspace.py publish input.jpg --run <run> --candidate v1/subject.png --reviewed
powershell -NoProfile -ExecutionPolicy Bypass -File <skill-dir>/scripts/launch.ps1 exec workspace.py cleanup input.jpg --run <run>
```

`analyze` estimates the border color, dominant ink colors, and model fit, and writes a coordinate grid preview. Inspect the image itself as well as these statistics. `extract` can analyze automatically; it saves a resolved recipe and candidate outputs inside the run. Revision directories must be new or empty. Without `--out`, the engine prepares a new owned run automatically, prints its location to stderr, and leaves it for visual review; extraction never publishes or cleans itself.

## The layered loop

The workflow is intentionally cyclical:

1. **VL review first.** The agent must inspect the source and record `vl_review.inspected=true`, whether the image uses branch `A` (layered: several processing regions) or branch `B` (one subject/background strategy), the background kind, removal intent, and a concrete reason. This is semantic planning, not a claim that the renderer can infer hidden PSD layers.
2. **Choose the recipe.** VL records background RGB and known background points, then declares regions. Typical region kinds are `ink` (text/flat marks), `opaque_subject` (photo/solid interior), `panel` (a deliberately retained plaque/QR/label), `glow` (sun corona/smoke), `fur` (hair/fur boundary), and `remove` (an explicitly justified hole). Each region has an original-oriented coordinate selector or a MobileSAM target box/points.
3. **Generate topology.** The renderer propagates the known solid background from image borders/known points, records exterior-connected pixels and enclosed candidates, and computes which region pixels touch that topology. Topology identifies where edge math matters; it does not decide whether a closed black area is a letter counter, a mouth, a plaque, or shadow.
4. **Run the region methods.** MobileSAM gives a subject prior only. It is not an alpha channel. `opaque_subject` and `panel` preserve a confident eroded core pixel-for-pixel and leave a narrow unknown band for local color/alpha estimation. `fur` uses the bundled CPU closed-form matting solver in [scripts/fur_matte.py](scripts/fur_matte.py): the prior supplies only foreground/background constraints, a multiscale Laplacian solves the unknown band, and original-resolution RGB is dematted using the solved coverage. It is still an estimate from one flattened known matte, but it does not use a hard eroded silhouette or nearest-core colour for the whole hair boundary. Fur plans must use `base.method=transparent`; scoped lettering/marks can be added as `ink` regions. `glow` never restores its entire original RGB as opaque; it estimates a fading alpha. `ink` uses the existing nonnegative RGB separation. Region ownership and priority prevent double alpha-over brightening; fur owns its support so an older opaque base cannot reintroduce the seam.
5. **Numerical QA.** Fail a plan if a required MobileSAM region has no valid candidate, wrong positive/negative points, excessive outside-box area, duplicate instances, an empty mask, a confident core touching a known background point, or a declared CT instance count that is not met. Fail if a requested subject core disappears or its area changes implausibly between revisions. A model score alone cannot approve a region.
6. **VL review of the candidate.** The agent must view light, dark, and contrasting composites, alpha, region overlay, and enlarged edge detail. It writes `vl_review.json` naming the exact candidate hash, decision (`pass`, `revise`, or `blocked`), concrete notes, and failed region IDs. `workspace.py publish` refuses a numerical error or a missing/mismatched review. A `revise` may change only its failed regions and is limited to two iterations; it must not silently re-run the whole image with broader morphology.
7. **Publish and clean.** Only after review does the coordinator publish `<source stem>transparent.png`, reopen it, verify pixels and source hash, then clean all owned `.tmp` runs. Failed candidates remain temporary and are cleaned after the loop. A failed/blocked case is reported rather than converted into a guessed full-image result.

This plan separates semantic choices from pixel calculations: VL chooses the recipe, MobileSAM proposes regions, topology finds background contact, RGB math removes a known matte, and VL checks the final appearance. It does not promise exact recovery of hidden layers from a flattened image.

Read [references/layered_workflow.md](references/layered_workflow.md) for the plan schema and solar/CT region contracts. When the boundary contains hair/fur, also read [references/fur_matting.md](references/fur_matting.md) for its distinct CPU solver, transparent-base recipe, settings, and failure checks. Hard-edge `edge.width/outward` settings do not apply to fur.

Choose the method from the actual artwork:

| Content | Approach |
| --- | --- |
| Flat text, logo, vector-like shapes, limited-color print | `inks`: recover coverage of one to three foreground colors against the sampled background; remove that background contribution from edge RGB. Include genuine letter counters/shape holes. |
| Halftone dots, stipple, faint print texture | `inks`, with low noise thresholds; preserve the actual dot pattern. Do not erode, binarize, blur, or despeckle it globally. |
| Continuous-tone subject on a solid background | `connected`: conservatively remove border-connected background, with local edge dematting. Add masks for enclosed background holes and shared-color subject parts. This is an initial cutout, not a guarantee of semantic segmentation. For visible hair/fur, declare a `fur` region, use a transparent base, and let the bundled multiscale solver own its edge support. |
| Mixed photo/illustration and text | Separate regional processing or protect the continuous-tone subject, then color-separate text. Recombine masks and premultiplied colors correctly. |

`auto` routes limited-color artwork to `inks` only if the sampled colors fit adequately; otherwise it uses conservative `connected`. This decision is numerical, not recognition of people, letters, or materials. Treat low background confidence, poor color fit, source transparency, and background-sharing subject colors as reasons to inspect or supply masks, not to declare success.

Layered plans must choose `transparent`, `inks` or `connected` explicitly in `base`; they do not use a numeric `auto` route to override the VL branch. `transparent` is mandatory for fur and is useful when all other content is covered by scoped regions. Do not pass a SAM confidence score into alpha. Do not use a MobileSAM mask as a final transparent PNG without an unknown edge band, topology QA, and VL review.

A grayscale photograph (moon, CT slice, silver car) can fit a single-ink model extremely well and still need opaque interior preservation. Visual content takes precedence over the numeric route. Conversely, connected removal often leaves enclosed counters in cursive text, circles, and logos. For a mixed layout, treat exterior typography, photos, and intentional dark/white plaques as separate regions. See the mixed-layout checklist in [references/calibration.md](references/calibration.md). A successful bare `auto` command is only an initial result, not completion of this skill.

For an existing transparent PNG, hidden RGB in fully transparent pixels is arbitrary. It is not reliable evidence of the former matte. Supply an identified background explicitly or use the aligned flattened source. Never apply stored coordinates, sampled colors, or thresholds from a previous image without rechecking them. A fur region must not inherit a full-image `inks` result: sparse dark background noise can otherwise survive outside the subject and an opaque old result can win back the hair gaps.

Keep the engine general. Save per-image ink samples, noise settings, method, and mask paths in a JSON recipe **inside the assigned run until review is complete**. Adapt the worker's copied script for a demonstrated missing capability, not merely because an image needs a different color or mask. Do not mutate the shared installed engine during an ordinary image batch.

## Inspection and delivery

Do not stop after a successful script exit. View the output composited over light, dark, and contrasting colored backgrounds, plus the alpha mask. Inspect full artwork and enlarged crops of fine text, sharp corners, letter holes, faint dots, and protected subject boundaries. The helper writes `preview.png` and `edge_detail.png`; make additional crops when its automatic crop misses the important region.

Look for dark/light fringes, tinted spill, clipping, lost thin strokes/dots, and unexpected transparent subject areas. Correct sampling, masks, or thresholds and rerun in a fresh output directory when these are material. One-color mattes do not uniquely determine a complex subject's original alpha; do not claim perfect recovery merely because border pixels are transparent or protected pixels are unchanged.

Stage candidates, cropped inspection copies, alpha masks, recipes, and previews inside the assigned run. Publish only `<source stem>transparent.png` beside the source by default, then clean owned temporary artifacts. Cropped/alternative deliverables are opt-in; keep their temporary comparison versions in `.tmp` unless the user requests them. Preserve the source's ivory/off-white or tinted ink unless recoloring is requested. Text files are UTF-8 without BOM.

Lead the delivery with clickable links to the final transparent PNGs and confirm cleanup. Never link to previews already deleted from `.tmp`; display a final PNG itself if helpful, or retain a preview only when explicitly requested. Distinguish inspection backgrounds from actual transparency. Mention any visible or semantic limitation, such as shared-color shadows removed under an all-black-removal request. The user should not need to run the CLI.
