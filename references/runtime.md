# Shared runtime and network contract

## Normal use

The distributable skill contains **MobileSAM source/checkpoint and scripts, not a dependency on Codex**. A folder named `cpu-py312` contains Python 3.12 binary packages; it is not a Python interpreter. Codex's bundled Python is merely one optional already-installed interpreter on a machine that has Codex. A WorkBuddy-only machine needs neither Codex nor its runtime paths. If no complete compatible environment exists, first setup creates this skill's own `.runtime/python312/python.exe` and `.runtime/cpu-py312`; subsequent tasks use that pair. A skill-owned portable interpreter takes priority over exported external interpreter paths.

`scripts/launch.ps1 ensure` is the Windows coordinator entry point. It does not download or install anything. It chooses a validated interpreter and dependencies, remapping the installed skill's own `.runtime/cpu-pyXY` before stale copied absolute paths, and records the chosen interpreter. Python 3.12 and 3.13 package binaries are never mixed. Starting from 3.13 does not require another Torch installation: the resolver can launch the registered 3.12 interpreter instead.

Run helpers as `launch.ps1 exec layers.py ...` or `launch.ps1 exec <absolute-run>/scripts/extract.py ...`. Copied runs include `bootstrap.py` and `runtime_manager.py`; set the run's `SBE_SKILL_ROOT` and temporary environment as usual. Direct helper invocations also select the proper interpreter before importing Pillow/NumPy/Torch. Advanced callers may run `python -B scripts/bootstrap.py ensure` or `exec` with the same behavior. `check`, `ensure` and `exec` are always offline.

The selected runtime is shared by every image and worker in that installed skill. Resolve once per batch, then pass the returned interpreter and paths to workers; they must not initialize or pip-install anything. Independent-image worker concurrency remains bounded by available agent slots, RAM and the existing MobileSAM inference lock. Additional workers do not create additional dependency environments.

For a batch, pass the `ensure` result's `runtime.python` and `execution_environment` to each worker along with its per-image TMP/TEMP/SBE_SKILL_ROOT. Invoke that exact interpreter on the copied helper. This avoids repeating the heavy import probe for every helper call; the main helper still checks the selected ABI. Do not set these variables using an unvalidated runtime or carry them over to a different Python.

## First setup only

If no usable complete environment exists, run `launch.ps1 init` once. Reuse is checked before any download, including when another Python version is available. If Python 3.12 is needed and absent, the Windows x64 launcher downloads the portable 3.12.10 archive (about 11 MB) from `mirrors.tuna.tsinghua.edu.cn/python/`, verifies the executable's Authenticode signature, and stores it under `.runtime/python312`. There is no system PATH/registry installation. If pip is absent, its wheel is obtained from the Tsinghua index and checked against the index SHA256.

Python packages come only from `https://pypi.tuna.tsinghua.edu.cn/simple`, with a shared `.runtime/pip-cache`, prebuilt wheels only and one setup lock. No Git installation, git clone, SAM download, source compilation, hidden PyTorch/CUDA index, automatic dependency upgrades or alternate mirror fallback is allowed. The initial Windows CPU-compatible Torch/TorchVision pair is pinned; existing working versions are accepted without replacement. A missing mirror wheel is an error to report, not permission to use the VPN for another source.

The portable-Python and package fresh-install branches are network operations. Normal runtime selection does not invoke pip at all. Successful initialization records the actual interpreter, Python ABI, dependency paths and tested versions. `bootstrap.py install` remains compatible with older callers but also resolves reuse first; it returns `installed=false` when an environment already works.

## Copies and failures

`runtime.json` schema 2 retains multiple interpreter records plus one preferred selection; selecting a basic Pillow/NumPy environment does not erase a full layered-runtime record. Old schema-1 registrations are read automatically. A moved/copied skill searches its local dependency directory using a matching interpreter before using the previous installation's absolute path. It does not copy dependencies into image `.tmp`.

An existing partial/incompatible target is retained and causes an actionable error rather than repeated downloads. A setup lock prevents workers racing to install the same environment. Do not delete locks without verifying that the owning installer stopped. Per-image cleanup never removes the reusable runtime or pip cache.

When exporting the skill to a new machine, include scripts/references/agents and `vendor/MobileSAM` but omit machine-specific `.runtime/runtime.json`, locks, `.tmp` and caches. The recipient runs `launch.ps1 init` once if needed. Do not ship the author's Codex interpreter path as a prerequisite. `SBE_PORTABLE_ONLY=1` is a diagnostic mode that disables all external interpreter discovery, including Codex, WorkBuddy and PATH; it is useful to verify a self-contained portable installation.

To register an existing matching interpreter/environment explicitly:

```text
python -B scripts/bootstrap.py register --python <matching-python.exe> --path <shared-dependency-directory>
```

The import/NMS probe must succeed. Never register a 3.12 binary dependency directory under Python 3.13.
