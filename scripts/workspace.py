"""Own per-image .tmp runs; publish verified transparent PNGs beside the source.

Only owned, marked run directories can be cleaned; remove .tmp itself only empty.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == '__main__':
    from bootstrap import entrypoint
    entrypoint('basic')

from PIL import Image, ImageChops

MARKER = ".solid-background-run.json"
SCHEMA = "solid-background-extractor-run-v1"
PREFIX = "solid-background-"


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def check_path(path: Path) -> None:
    """Reject symlinks/junctions in every existing path component."""
    for part in (*reversed(path.parents), path):
        if os.path.lexists(part) and is_link(part):
            raise ValueError(f"Symlink/junction path is not an owned local workspace: {part}")


def source_paths(source: Path) -> tuple[Path, Path, Path]:
    source = Path(os.path.abspath(source))
    check_path(source)
    source = source.resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"Source is not a regular file: {source}")
    parent = source.parent
    if parent == Path(parent.anchor) or parent == Path.home().resolve():
        raise ValueError("Source must be in a specific image folder, not a drive root or user home.")
    temp = parent / ".tmp"
    check_path(temp)
    final = parent / (source.stem + "transparent.png")
    if final == source:
        raise ValueError("Final output resolves to the source image.")
    return source, temp, final


def final_available(path: Path) -> None:
    if os.path.lexists(path):
        raise FileExistsError(f"Output already exists; it was left intact: {path}")


def prepare(source: Path, candidate_only: bool = False) -> dict:
    source, temp, final = source_paths(source)
    if not candidate_only:
        final_available(final)
    temp.mkdir(exist_ok=True)
    token = uuid.uuid4().hex
    run = temp / (PREFIX + token)
    run.mkdir(exist_ok=False)
    record = {"schema": SCHEMA, "token": token, "source": str(source),
              "source_sha256": digest(source), "run": str(run), "final": str(final)}
    (run / MARKER).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    scripts = run / "scripts"
    scripts.mkdir()
    # Fixed skill resources remain installed. Copies and any per-image edits live
    # entirely in the assigned run so parallel agents never patch shared code.
    for name in ("extract.py", "workspace.py", "bootstrap.py", "runtime_manager.py", "layers.py", "fur_matte.py", "workflow.py"):
        shutil.copy2(Path(__file__).resolve().parent / name, scripts / name)
    runtime_temp = run / "runtime-temp"
    runtime_temp.mkdir()
    return {**record, "working_directory": str(source.parent), "candidate": str(run / "subject.png"),
            "copied_engine": str(scripts / "extract.py"),
            "environment": {"TMP": str(runtime_temp), "TEMP": str(runtime_temp),
                            "TMPDIR": str(runtime_temp), "PYTHONDONTWRITEBYTECODE": "1",
                            "PYTHONPYCACHEPREFIX": str(run / "pycache"),
                            "SBE_SKILL_ROOT": str(Path(__file__).resolve().parent.parent)}}


def validate_run(source: Path, run: Path) -> tuple[Path, Path, Path, dict]:
    source, temp, final = source_paths(source)
    run = Path(os.path.abspath(run))
    check_path(run)
    run = run.resolve(strict=True)
    # Accept one exact UUID leaf, not .tmp itself or any broad parent directory.
    if run.parent != temp or not run.name.startswith(PREFIX) or not run.is_dir():
        raise ValueError(f"Not a per-image owned .tmp run: {run}")
    suffix = run.name[len(PREFIX):]
    if len(suffix) != 32 or any(c not in "0123456789abcdef" for c in suffix):
        raise ValueError("Invalid workspace token.")
    marker = run / MARKER
    check_path(marker)
    record = json.loads(marker.read_text(encoding="utf-8"))
    expected = dict(schema=SCHEMA, token=suffix, source=str(source), run=str(run), final=str(final))
    if any(record.get(k) != v for k, v in expected.items()):
        raise ValueError(f"Ownership marker does not match this source/run: {run}")
    return source, run, final, record


def inside_run(run: Path, target: Path) -> Path:
    target = target if target.is_absolute() else run / target
    target = Path(os.path.abspath(target))
    check_path(target)
    target = target.resolve()
    if not target.is_relative_to(run) or target == run:
        raise ValueError(f"Artifact must be inside the assigned run: {target}")
    return target


def extraction_directory(source: Path, output: Path | None) -> tuple[Path, dict | None]:
    if output is None:
        info = prepare(source)
        return Path(info["run"]), info
    source, temp, _ = source_paths(source)
    target = Path(os.path.abspath(output))
    check_path(target)
    if not target.is_relative_to(temp):
        raise ValueError("--out must be the assigned run or a revision inside source-parent/.tmp.")
    relative = target.relative_to(temp)
    if not relative.parts:
        raise ValueError("Use a unique owned run, never write artifacts directly into .tmp.")
    run = temp / relative.parts[0]
    _, run, _, _ = validate_run(source, run)
    target = inside_run(run, target) if target != run else run
    if target.exists():
        if not target.is_dir():
            raise ValueError("Output path is not a directory.")
        # A prepared run has helper copies, but no image-processing artifacts.
        allowed = {MARKER, "scripts", "runtime-temp", "pycache"} if target == run else set()
        if any(item.name not in allowed for item in target.iterdir()):
            raise ValueError(f"Output contains artifacts; use a new revision below the run: {target}")
    return target, None


def cleanup(source: Path, run: Path) -> dict:
    _, run, _, _ = validate_run(source, run)
    # Walk without following links. Refuse any reparse point, including files,
    # rather than letting recursive removal operate on an unchecked target.
    for folder, directories, files in os.walk(run, followlinks=False):
        for name in (*directories, *files):
            path = Path(folder) / name
            if is_link(path):
                raise ValueError(f"Cleanup refused linked/reparse artifact: {path}")
    shutil.rmtree(run)
    temp = run.parent
    # A nonrecursive rmdir is the final empty check, including when another
    # worker creates a run between inspection and removal. Never purge peers.
    temp_error = None
    try:
        check_path(temp)
        temp.rmdir()
    except FileNotFoundError:
        pass  # Another finishing worker already removed the empty directory.
    except (OSError, ValueError) as exc:
        temp_error = str(exc)
    removed = not os.path.lexists(temp)
    remaining = []
    inspected = False
    if not removed:
        try:
            check_path(temp)
            remaining = sorted(p.name for p in temp.iterdir())
            inspected = True
        except FileNotFoundError:
            removed = True
        except (OSError, ValueError) as exc:
            temp_error = str(exc)
    result = {"cleaned_run": str(run), "tmp_directory": str(temp),
              "tmp_empty": removed or (inspected and not remaining),
              "tmp_removed": removed, "remaining_unowned_or_active_entries": remaining}
    if temp_error and not removed and not remaining:
        result["tmp_cleanup_error"] = temp_error
    return result


def publish(source: Path, run: Path, candidate: Path, reviewed: bool, output_name: str | None = None) -> dict:
    if not reviewed:
        raise ValueError("Inspect light/dark/color composites and alpha, then pass --reviewed.")
    source, run, final, record = validate_run(source, run)
    if output_name is not None:
        name = Path(output_name)
        if name.name != output_name or name.suffix.lower() != '.png' or ':' in output_name:
            raise ValueError('--output-name must be one PNG filename, directly beside the source.')
        final = source.parent / name
        check_path(final)
        if final == source:
            raise ValueError('Output cannot overwrite the source.')
    candidate = inside_run(run, candidate)
    if not candidate.is_file():
        raise ValueError(f"Candidate is not a regular file: {candidate}")
    if digest(source) != record["source_sha256"]:
        raise ValueError("Source changed during processing; publication stopped.")
    pipeline_report = candidate.parent / 'pipeline_report.json'
    if pipeline_report.exists():
        report = json.loads(pipeline_report.read_text(encoding='utf-8'))
        review_path = candidate.parent / 'vl_review.json'
        if report.get('errors') or not review_path.exists():
            raise ValueError('Layered candidate requires error-free numerical QA and a recorded VL review.')
        review = json.loads(review_path.read_text(encoding='utf-8'))
        if review.get('decision') != 'pass' or review.get('candidate_sha256') != digest(candidate):
            raise ValueError('VL review does not approve the exact current candidate.')
    final_available(final)
    staged_path = candidate
    with Image.open(candidate) as image:
        if image.format != "PNG" or image.mode != "RGBA":
            raise ValueError("Publish candidate must be an RGBA PNG.")
        image.load()
        alpha = image.getchannel("A")
        if alpha.getextrema()[0] == 255:
            raise ValueError("Candidate has no transparent pixels; inspect it before publication.")
        bounds = alpha.getbbox()
        if bounds is None:
            raise ValueError("Candidate is fully transparent; there is no foreground to publish.")
        with Image.open(source) as original:
            from PIL import ImageOps
            if image.size != ImageOps.exif_transpose(original).size:
                raise ValueError("Review candidate must use the full oriented source canvas; publication trims it automatically.")
        original_size = image.size
        trimmed = bounds != (0, 0, image.width, image.height)
        if trimmed:
            # Preserve the exact reviewed candidate/hash. Derive the deliverable
            # without resampling or thresholding; even alpha=1 remains content.
            expected = image.crop(bounds)
            staged_path = run / ("publication-" + uuid.uuid4().hex + ".png")
            with staged_path.open("xb") as handle:
                expected.save(handle, format="PNG", optimize=True)
            with Image.open(staged_path) as staged:
                staged.load()
                if staged.mode != expected.mode or staged.size != expected.size or any(
                        extrema != (0, 0) for extrema in ImageChops.difference(staged, expected).getextrema()):
                    raise RuntimeError("Trimmed publication PNG changed reviewed pixels.")
    # On the same volume, a hard link publishes the complete file atomically and
    # fails if the final name exists. Cleanup later removes only the staged name.
    # Filesystems lacking hard links fall back to exclusive creation (not atomic).
    try:
        os.link(staged_path, final)
        atomic = True
    except FileExistsError:
        raise
    except OSError:
        with final.open("xb") as destination, staged_path.open("rb") as incoming:
            shutil.copyfileobj(incoming, destination)
        atomic = False
    with Image.open(final) as saved, Image.open(staged_path) as staged:
        saved.load()
        if saved.mode != staged.mode or saved.size != staged.size or any(
                ImageChops.difference(saved, staged).getextrema()[i] != (0, 0) for i in range(4)):
            raise RuntimeError(f"Published PNG verification failed; inspect {final}")
    result = {"output": str(final), "size": list(saved.size), "sha256": digest(final),
              "original_size": list(original_size), "crop_box": list(bounds), "trimmed": trimmed,
              "atomic_publication": atomic,
              "source_unchanged": digest(source) == record["source_sha256"]}
    # Defer cleanup to the parent coordinator; workers never erase another job.
    result["cleanup_command"] = {"action": "cleanup", "source": str(source), "run": str(run)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("input", type=Path)
    p.add_argument("--candidate-only", action="store_true", help="Allow an existing default final during revision experiments; publishing still refuses any existing target.")
    for action in ("publish", "cleanup"):
        p = sub.add_parser(action)
        p.add_argument("input", type=Path)
        p.add_argument("--run", required=True, type=Path)
        if action == "publish":
            p.add_argument("--candidate", type=Path, default=Path("subject.png"))
            p.add_argument("--reviewed", action="store_true")
            p.add_argument("--output-name", help="Explicit alternate PNG filename for a requested comparison/revision; default naming is unchanged.")
    args = parser.parse_args()
    if args.action == "prepare":
        result = prepare(args.input, args.candidate_only)
    elif args.action == "publish":
        result = publish(args.input, args.run, args.candidate, args.reviewed, args.output_name)
    else:
        result = cleanup(args.input, args.run)
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)
