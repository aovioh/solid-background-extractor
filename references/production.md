# Production facade

Use `scripts/workflow.py`; no source-code reading is needed. Commands below follow the same Windows prefix:

```text
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/launch.ps1 exec --profile basic workflow.py
```

Append one action below. A coordinator can resolve the shared runtime once with `launch.ps1 ensure` and give workers its returned interpreter/environment; workers then run `SELECTED_PYTHON -B <skill>/scripts/workflow.py ...` directly. Inherit `SBE_RUNTIME_CHILD`, `SBE_RUNTIME_TAG`, `SBE_RUNTIME_PROFILE`, `SBE_RUNTIME_PATHS`, and `SBE_SKILL_ROOT`; these avoid repeated discovery. No per-worker installs. Facade sets the owned run's temporary environment.

## Single image and batch

```text
start INPUT
batch INPUT1 INPUT2 INPUT3
inspect --run RUN
```

`start` prepares and analyzes one image. `batch` preflights duplicate sources and name collisions, prepares independent runs and returns worker jobs; it does not finish or trial-process the first image. Dispatch immediately, then each worker calls `inspect` on its run. Both commands refuse existing final names; `--candidate-only` is available for explicitly requested revisions/comparisons, with a different explicit output name at finish.

`inspect` returns source size, coordinate preview and proposed matte/palette. View the source; confirm photo/text/fur/glow semantics before choosing a profile. Colors are sampled by code; override only when the proposal is unsuitable. Existing alpha or low border confidence requires explicit former-matte RGB or known opaque background points.

## Compact recipe

Write `RUN/recipe.json` as UTF-8 without BOM. Flat example:

```json
{"profile":"flat","reason":"已查看原图：纯黑底上只有米白色平面文字，没有照片或需要保留的黑色主体"}
```

Preserve the source's ivory/tinted pigment; proposed inks can be overridden using `base.inks`. Default intent is `exterior_background`; use `all_background_color` only when every occurrence of that color should be removed, or `clean_cutout` for existing-alpha repair.

In `reason`, briefly identify what must survive and why the method fits the source, rather than only naming the object. Check whether each region's scope also contains pixels needing a different treatment. If scopes overlap or the interpretation is uncertain, read [diagnosis.md](diagnosis.md) before choosing the composition; a region name or priority does not establish semantic pixel ownership. These observations use existing fields, not new recipe keys.

Subject with white type, using illustrative coordinates that must be replaced:

```json
{
  "profile":"mixed",
  "reason":"已查看：照片内部暗部需要保留，外部白字需要独立净边",
  "background":{"known_points":[[12,12]]},
  "regions":[
    {"id":"subject","box":[200,300,900,1200],"positive":[[550,700]]},
    {"id":"title","kind":"ink","box":[80,60,1000,260],"inks":[[245,240,225]]}
  ]
}
```

`subject`/`mixed` default to a conservative `connected` base. Put **all** lettering that needs counters/edge cleaning into scoped ink regions; opaque/panel regions preserve photographic interiors. A rectangle is an ink scope or SAM prompt, not a rectangular opaque restore.

Fur uses a transparent base automatically:

```json
{
  "profile":"fur",
  "reason":"已查看：毛发边缘需要软透明度，眼睛和嘴内部黑色应保留",
  "background":{"rgb":[0,0,0],"known_points":[[10,10]]},
  "regions":[{"id":"bear","box":[150,180,1000,1500],"positive":[[550,800]]}]
}
```

Add nearby lettering as explicit `kind:"ink"` regions. Optional `matting` belongs to the fur region; use [fur_matting.md](fur_matting.md) only when adjusting it.

Other profile recipes:

- `glow`: transparent base, at least one `opaque_subject` surface and one `{"id":"corona","kind":"glow","around":"surface"}`. Surface has its own tight box/points. Optional glow `radius`, `inner_width`, `min_chroma`, `noise_floor` use source-pixel calibration; radius defaults to 10% of the shorter source side, bounded to 35..128 pixels, to avoid truncating large-image coronas; the other defaults are renderer defaults.
- `ct`: transparent base; declare each scan as its own region/box or provide `targets:[{"box":[...],"positive":[...]}]` for a region. Defaults apply `fill_holes:true`, `refine_outline:"contrast_component"`, threshold 30; this threshold is a starting point, not universal. Inspect every slice. Target count must equal expected instances; never silently drop scans.
- `subject`: declare subject boxes/points, usually one region. Internal black/white remain opaque. Continuous edges use existing local dematting.
- `flat`: limited-color typography/halftones, no model call. An opaque darker pigment collinear with a brighter ink needs its own scoped region/palette; adding both to one global fit cannot resolve that ambiguity.

Advanced per-region fields pass through: `selector`, `edge`, `matting`, `settings`, `priority`, `inks`, `reason`. Direct selector supports original-pixel `box`, owned `mask`, `adjacent`, or `mobilesam` targets. Regional ink/remove require explicit scopes. An explicit remove also needs a semantic reason. Full selector schema: [layered_workflow.md](layered_workflow.md). Default IDs are `region_1` etc.; short explicit IDs make failed-region edits easier.

Recipe top-level overrides: `background` (rgb/known_points/tolerance), `base`, `detail_crop:[x,y,width,height]`. Defaults, hashes, dimensions, branch and revision links are generated; do not copy these from another image.

## Process and review

```text
process --run RUN --recipe RUN/recipe.json --source-viewed
status --run RUN
```

`--source-viewed` is an explicit assertion of actual viewing, not permission to skip it. Output is compact: status, errors, warnings, candidate and evidence paths. Evidence names are relative to evidence_directory; join that directory with each name when opening an image. Full renderer diagnostics remain in the run. On any numerical error, inspect its named region before visual approval.

View:

1. `evidence.overview`: light, gray, dark and contrasting composites.
2. `evidence.structure`: source, alpha and region overlay; open `full_alpha` for unclear small features.
3. `edge_detail` plus `region_details`: enlarged original/light/color edges. Automatic object crops cover top/right/bottom/left; also inspect every separate CT instance and any text/hole/strand they miss. Extra crops stay in the run.

After actual inspection:

```text
review --run RUN --decision pass --notes "具体可核对的视觉观察" --viewed light dark color alpha region_overlay edge_detail
review --run RUN --decision revise --notes "标题黑边仍在，主体正确" --viewed light dark color alpha region_overlay edge_detail --failed title
```

Do not write hashes, evidence JSON or pass flags manually. The facade binds the supplied observations to the exact candidate. A new numerical failure or changed candidate invalidates approval. `blocked` records an unresolved case.

The `viewed` list and `--source-viewed` are caller assertions, not proof of inspection. In review `notes`, identify actual preserved features and any remaining defect; after a revision, also state whether the predicted improvement occurred and what source detail changed. Equal hashes, an error-free report, and fewer visible artifacts do not by themselves establish visual correctness. The current tool does not automatically perform these semantic comparisons.

## Local correction

Before changing parameters, use [diagnosis.md](diagnosis.md): localize the symptom, inspect its source counterpart and processing scope, and choose a small change that tests an explanation. Pick the failing region from that diagnosis, not automatically from whichever parameter is easiest to change. If interacting regions caused the defect, review and name the relevant regions together.

Write only the diagnosed changes to `RUN/changes.json`, keyed by IDs from the review. Values must follow the current source and the predicted effect; no universal "cleaner edge" adjustment is implied. Example of the file's structure only:

```json
{"region_id":{"selector":{"box":[100,100,500,400]}}}
```

The sample box is illustrative. Use this edit only for an existing box selector when the evidence identifies an incorrect scope. For MobileSAM prompts, use the target editing form below instead.

```text
revise --run RUN --changes RUN/changes.json
```

For a single SAM target, `{"bear":{"box":[...],"positive":[[...]],"negative":[[...]]}}` updates its prompt. For multiple targets, edit `selector.targets` explicitly. `base`/`background` changes must be named as failed in the review. All unfailed regions stay unchanged; valid cached SAM predictions, image features and layer patches are reused. Changed/invalid caches are recomputed. At most two revisions, each followed by real visual review; no blind whole-image morphology.

Compare the same crop and backgrounds before/after each revision. Keep or revert the change according to evidence, including loss of intended faint detail, color or structure. A smaller retained area is neither automatically better nor automatically wrong. If the first semantic plan was fundamentally wrong (new/missing layer types), explain the failed assumption before starting a new owned run; do not restart merely to evade the two-revision limit. At the limit, report unresolved defects instead of relaxing approval.

## Coordinator publication

Workers return `run`, decision and exceptions; the coordinator checks `status` and review/evidence. Once no worker is reading/writing the run:

```text
finish --run RUN
finish --run RUN --output-name explicit-requested-alternative.png
discard --run RUN
```

`finish` requires recorded exact-hash visual approval and zero numerical errors. The reviewed candidate stays on the full source canvas. Publication derives the final PNG by trimming all four fully transparent outer margins to the alpha>0 bounding box, without padding, resampling or removing faint alpha=1 pixels; it verifies the retained pixels against that exact crop and reports original size/crop box/final size. It then cleans only the owned run and removes the parent `.tmp` directory itself when empty. `discard` uses the same cleanup without publication. Never purge active workers or unknown entries to force `.tmp` removal; report remaining entries or a directory-removal error. Source changes, collisions and linked paths stop publication. Existing low-level CLIs use the same publication behavior.
