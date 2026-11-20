---
name: solid-background-extractor
description: "Remove solid or nearly solid backgrounds and matte-colored edge fringes from raster artwork, lettering, logos and mixed layouts. Preserves photo interiors, soft glows and fur using regional processing. Use for 去背景、抠图、去黑底、去白底、清理文字黑边 on a uniform background."
---

# Solid Background Extractor

Deliver a transparent PNG with clean RGB and alpha edges, tightly cropped to its nonzero-alpha bounds with no padding or resampling. Internal candidates and review keep the full source canvas; publication automatically trims fully transparent margins on all four sides, retaining even alpha=1 detail. Use the bundled production facade; it assembles plans and manages evidence, revisions and publication. The agent chooses image semantics and actually reviews the pictures.

## Production entry point

On Windows, substitute the installed skill path for `<skill>`:

```text
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 exec --profile basic workflow.py start INPUT
```

This prepares an owned run in the source parent's `.tmp` and returns background/palette proposals plus a coordinate preview. **View the source**, then follow [production.md](references/production.md) to supply a small recipe, process, review and finish. Normal work does not require reading Python source or constructing the full layered schema. Proposals are numerical evidence; grayscale photos may fit white ink and still require interior protection.

| Source content | Profile |
| --- | --- |
| Flat type, logos, limited-color shapes, halftones | `flat`; RGB separation, no MobileSAM |
| Photo/continuous-tone subject | `subject`; scoped opaque interior and edge |
| Photo plus lettering or different treatments | `mixed`; subject protection plus scoped inks |
| Solid surface with corona/smoke/glow | `glow`; separate opaque surface and fading glow |
| Repeated CT-like slices | `ct`; separate targets, retain interior black |
| Fine fur/hair/plush | `fur`; transparent base and dedicated matting |

The compact recipe contains profile, a concrete reason based on actual source viewing, and subject boxes/points or ink scopes when needed. Scripts fill hashes, dimensions, defaults, version links and review metadata. Do not write a one-off script for ordinary color/threshold/box adjustments. Existing direct engine CLIs remain an advanced fallback.

## 选择与修订的方法

先从用户意图确定要保留的颜色、结构和透明过渡，再选择能解释这些像素的处理方法。认识物体或选对 profile 还不足以证明选区、色彩假设和合成方式适用。框只是运算范围，框里可能混有不同成分。

发现异常时，先区分**看见的现象**与**推测的原因**。按 [诊断方法](references/diagnosis.md) 对照原图、实际处理范围和同位置的输出，提出可验证的解释，再做有预期的局部修改。验收同时看症状是否改善、原有细节是否受损；“不好看的东西少了”不能单独证明修好了。简单图可直接通过，无需额外诊断报告；异常图用现有 `reason` / review `notes` 简短记录观察、依据及修改代价。

## Batch dispatch

For multiple images run `workflow.py batch INPUT1 INPUT2 ...` once, then **immediately dispatch independent images to sub agent（子智能体） workers**. No serial first-image pilot in production; testing a pilot requires an explicit development/testing request. Use up to `min(8, pending images, available native slots)`, within RAM and the shared MobileSAM lock. Use the host's actual agent interface; WorkBuddy dispatch must explicitly say **子智能体**. Do not create user chats or change global concurrency.

The coordinator handles one shared runtime check and batch path/name preflight. Pass each worker the source, assigned run, removal intent, skill path and selected runtime/environment. Workers inspect, process and review their own images; return run, decision and exceptions. They do not initialize dependencies, edit shared code, publish, clean or delegate further. Keep the queue moving if another image needs revisions. The coordinator checks returned status/evidence and calls `finish`; revisit uncertain regions rather than repeating every worker's analysis. If native agents are unavailable, use bounded parallel processes where useful and disclose the fallback.

## Quality and output contract

- Distinguish exterior background removal, removal of every occurrence of a color, and repair of an existing cutout. Preserve same-color subject interiors for background removal. An intentional dark plaque/photo is not exterior background. For existing alpha, identify the former matte or use an aligned flattened original; hidden transparent RGB is unreliable.
- MobileSAM supplies a spatial prior, never final alpha. Keep opaque cores, unknown edge bands, topology and RGB dematting. Fur uses a transparent base and its dedicated solver; glow stays translucent. Do not replace them with opaque protection to conceal defects.
- Actually view the source and final light/dark/color composites, alpha/region board and enlarged critical edges. Check every caption, letter counters, faint dots, shared-color subject parts and each protected object's boundary. Generate extra crops if automatic evidence misses an important location. Numerical success alone cannot approve an image.
- Review is attached to the exact candidate hash. A failed numerical check blocks publication. Revise only identified failing regions, at most twice; report unresolved cases honestly. No automatic visual pass.
- All per-image recipes, copied scripts, masks and evidence stay under the source parent's owned `.tmp/solid-background-<id>` run. Final output is directly beside the source: **`<source stem>transparent.png`**, with fully transparent outer margins trimmed automatically. No source edits, silent overwrites, extra default deliverables or unknown-`.tmp` deletion. `finish` verifies publication and cleans that run after all users have stopped; `discard` cleans an owned rejected run. Cleanup removes `.tmp` itself when empty; if other runs/unknown files remain, preserve them and report the remainder. Keep worker runs until the coordinator is ready.
- Deliver clickable final PNG links, cleanup status and material limitations. Do not link temporary previews after cleanup. Text files use UTF-8 without BOM.

## Runtime and conditional references

Normal `ensure`/`exec` is offline. Reuse the shared runtime; workers never install. **No Git, cloning, SAM/model downloads or per-image environments.** Only when no compatible runtime exists, the coordinator runs `launch.ps1 init` once: skill-owned portable Python if needed, Tsinghua prebuilt wheels, shared cache and installation lock. A WorkBuddy-only machine needs no Codex. `cpu-py312` is packages, not an interpreter.

Read only what the current exception needs:

- [production.md](references/production.md): normal commands, compact recipes and local revisions.
- [diagnosis.md](references/diagnosis.md): before revising a visible defect, when regions overlap, or when the method's assumptions are uncertain; reusable source comparison and hypothesis testing, not object-specific recipes.
- [fur_matting.md](references/fur_matting.md): fur diagnostics or parameter adjustment.
- [calibration.md](references/calibration.md): difficult colors, mixed-layout pitfalls, original direct RGB CLI.
- [layered_workflow.md](references/layered_workflow.md): advanced full schema or unsupported regional composition.
- [runtime.md](references/runtime.md): first setup, portability or failed runtime discovery.

Keep pixel solvers unchanged during ordinary image work. This estimates a cutout from a flattened matte; it does not recover a hidden PSD or guarantee lost original alpha.
