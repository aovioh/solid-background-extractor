"""Solid-color matte separation. Requires Pillow and NumPy; no model download."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import itertools
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == '__main__':
    from bootstrap import entrypoint
    entrypoint('basic')

from workspace import extraction_directory

import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageFilter, ImageOps


DEFAULTS = dict(method="auto", noise_floor=0.015, alpha_cutoff=0.01,
                background_tolerance=16, edge_radius=2,
                preserve_unmodeled=True, crop_padding=12)
KEYS = set(DEFAULTS) | {"background_rgb", "background_points", "inks", "ink_points",
                        "protect_mask", "remove_mask"}


def read_image(path: Path) -> tuple[np.ndarray, np.ndarray, list[str]]:
    notes = []
    with Image.open(path) as source:
        im = ImageOps.exif_transpose(source)
        alpha = np.asarray(im.convert("RGBA"))[..., 3].copy()
        rgb_image = im.convert("RGB")
        profile = im.info.get("icc_profile")
        if profile:
            from io import BytesIO
            try:
                # Retain the original mode for CMYK profile conversion.
                color = im if im.mode in ("RGB", "CMYK", "LAB") else rgb_image
                rgb_image = ImageCms.profileToProfile(
                    color, ImageCms.ImageCmsProfile(BytesIO(profile)),
                    ImageCms.createProfile("sRGB"), outputMode="RGB")
            except (ValueError, OSError, ImageCms.PyCMSError) as exc:
                notes.append(f"ICC conversion failed; inspected conversion needed: {exc}")
        return np.array(rgb_image), alpha, notes


def color(value) -> np.ndarray:
    if isinstance(value, str):
        text = value.lstrip("#")
        if len(text) != 6:
            raise ValueError("Colors must be #RRGGBB or an RGB array.")
        value = [int(text[i:i+2], 16) for i in (0, 2, 4)]
    x = np.asarray(value, dtype=np.float32)
    if x.shape != (3,) or not np.isfinite(x).all() or np.any((x < 0) | (x > 255)):
        raise ValueError("RGB color must contain three finite values in 0..255.")
    return x


def sample_points(rgb: np.ndarray, points: list) -> list[np.ndarray]:
    h, w = rgb.shape[:2]
    values = []
    for point in points:
        if len(point) != 2:
            raise ValueError("Each sample point needs [x,y].")
        x, y = map(int, point)
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"Sample {point} falls outside {w}x{h}.")
        patch = rgb[max(0,y-2):y+3, max(0,x-2):x+3]
        values.append(np.median(patch.reshape(-1, 3), axis=0).astype(np.float32))
    return values


def border_background(rgb: np.ndarray, alpha: np.ndarray) -> tuple[np.ndarray, dict]:
    h, w = alpha.shape
    n = max(1, min(h, w)//100)
    pixels = np.concatenate((rgb[:n].reshape(-1,3), rgb[-n:].reshape(-1,3),
                             rgb[:, :n].reshape(-1,3), rgb[:, -n:].reshape(-1,3)))
    opa = np.concatenate((alpha[:n].ravel(), alpha[-n:].ravel(),
                          alpha[:, :n].ravel(), alpha[:, -n:].ravel()))
    pixels = pixels[opa >= 250]
    if len(pixels) < 8:
        return np.zeros(3, np.float32), {"confidence": 0.0, "border_samples": len(pixels),
                                       "spread_p95": None}
    quantized = (pixels.astype(np.int32)//8)
    bins, counts = np.unique(quantized, axis=0, return_counts=True)
    center = bins[counts.argmax()]*8+3.5
    distance = np.max(np.abs(pixels.astype(np.float32)-center), axis=1)
    keep = distance <= 14
    bg = np.median(pixels[keep], axis=0).astype(np.float32)
    spread = np.max(np.abs(pixels.astype(np.float32)-bg), axis=1)
    return bg, {"confidence": round(float(np.mean(spread <= 14)), 4),
                "border_samples": len(pixels),
                "spread_p95": round(float(np.percentile(spread[keep],95)), 3)}


def sample_image(rgb: np.ndarray, alpha: np.ndarray, limit=100000) -> np.ndarray:
    stride = max(1, int(np.ceil(np.sqrt(alpha.size/limit))))
    pixels = rgb[::stride, ::stride].reshape(-1,3)
    opacity = alpha[::stride, ::stride].ravel()
    return pixels[opacity > 240].astype(np.float32)


def propose_inks(pixels: np.ndarray, bg: np.ndarray) -> tuple[list, dict]:
    delta = pixels-bg
    lengths = np.linalg.norm(delta, axis=1)
    keep = lengths > 65
    selected, delta, lengths = pixels[keep], delta[keep], lengths[keep]
    if len(selected) < 8:
        return [], {"clusters": 0, "explanation": "Too few opaque foreground samples."}
    # Quantization reduces the clustering work but includes dominant interior inks.
    bins, counts = np.unique(selected.astype(np.int16)//16, axis=0, return_counts=True)
    order = np.argsort(counts)[::-1][:80]
    directions = []
    for index in order:
        direction = bins[index]*16+7.5-bg
        norm = np.linalg.norm(direction)
        if norm < 40:
            continue
        direction = direction/norm
        if not directions or max(np.dot(d, direction) for d in directions) < .985:
            directions.append(direction)
        if len(directions) >= 10:
            break
    directions = np.asarray(directions)
    unit = delta/lengths[:,None]
    assigned = np.argmax(unit@directions.T, axis=1)
    palette = []
    support = []
    for index in range(len(directions)):
        members = assigned == index
        count = int(members.sum())
        if count < max(8, len(selected)*.025):
            continue
        high = np.percentile(lengths[members], 80)
        solid = members & (lengths >= high)
        palette.append(np.median(selected[solid], axis=0).tolist())
        support.append(count)
    order = np.argsort(support)[::-1]
    all_palette = [palette[i] for i in order]
    return all_palette[:3], {"clusters": len(all_palette),
                              "support": [support[i] for i in order],
                              "candidates_rgb": all_palette}


def fit_inks(delta: np.ndarray, inks: np.ndarray, bg: np.ndarray):
    """Exact small nonnegative least squares by feasible active-set enumeration."""
    vectors = (inks-bg).T
    count = len(inks)
    shape = delta.shape[:-1]
    best_cost = np.sum(delta*delta, axis=-1)
    best = np.zeros((*shape, count), dtype=np.float32)
    for size in range(1, count+1):
        for indices in itertools.combinations(range(count), size):
            matrix = vectors[:, indices]
            if np.linalg.matrix_rank(matrix) < size:
                continue
            weights = delta @ np.linalg.pinv(matrix).T
            feasible = np.all(weights >= -1e-6, axis=-1)
            prediction = weights@matrix.T
            cost = np.sum((prediction-delta)**2, axis=-1)
            good = feasible & (cost < best_cost)
            best_cost[good] = cost[good]
            best[good] = 0
            for j, index in enumerate(indices):
                best[..., index][good] = np.maximum(weights[..., j][good], 0)
    return best, np.sqrt(best_cost/3)


def palette_check(inks: list, bg: np.ndarray):
    if not 1 <= len(inks) <= 3:
        raise ValueError("Supply one to three foreground ink colors.")
    inks = np.asarray([color(c) for c in inks])
    vectors = (inks-bg).T
    if np.linalg.matrix_rank(vectors) < len(inks) or np.linalg.cond(vectors) > 1000:
        raise ValueError("Ink colors are collinear/ill-conditioned against the matte; "
                         "use the strongest same-direction ink or regional masks.")
    if np.any(np.linalg.norm(vectors, axis=0) < 8):
        raise ValueError("An ink is indistinguishable from the background.")
    return inks


def analyze(rgb, alpha, config):
    bg, border = border_background(rgb, alpha)
    explicit = config.get("background_rgb") is not None or bool(config.get("background_points"))
    if config.get("background_rgb") is not None:
        bg = color(config["background_rgb"])
    elif config.get("background_points"):
        bg = np.median(sample_points(rgb, config["background_points"]),axis=0)
    pixels = sample_image(rgb, alpha)
    inks = list(config.get("inks", []))
    inks += [v.tolist() for v in sample_points(rgb, config.get("ink_points", []))]
    palette_stats = {"source": "explicit"}
    if not inks:
        inks, palette_stats = propose_inks(pixels, bg)
    fit_p95 = None
    issue = None
    if inks:
        try:
            validated = palette_check(inks,bg)
            _, residual = fit_inks(pixels-bg, validated,bg)
            visible = np.linalg.norm(pixels-bg,axis=1) > 30
            if visible.any():
                fit_p95 = float(np.percentile(residual[visible],95))
        except ValueError as exc:
            issue = str(exc)
    else:
        issue = "No foreground palette inferred."
    transparent = float(np.mean(alpha < 250))
    warnings = []
    if transparent > .01 and not explicit:
        warnings.append("Existing transparency: identify the former matte explicitly; "
                        "hidden transparent RGB is not evidence of background color.")
    if border["confidence"] < .65 and not explicit:
        warnings.append("Low border confidence: select known background samples before extraction.")
    if palette_stats.get("clusters",0) > 3:
        warnings.append("More than three significant color directions; limited-ink separation may not fit.")
    if issue:
        warnings.append(issue)
    if fit_p95 is not None and fit_p95 > 14:
        warnings.append("Large ink fit residual; inspect photo/gradient regions or correct the palette.")
    method = config["method"]
    if method == "auto":
        method = "inks" if (not issue and fit_p95 is not None and fit_p95 <= 14
                            and palette_stats.get("clusters",0) <= 3) else "connected"
    stats = {"background_rgb": bg.tolist(), "explicit_background": explicit,
             "border": border, "inks": inks, "palette": palette_stats,
             "fit_residual_p95": fit_p95, "existing_transparency_fraction": transparent,
             "proposed_method": method, "warnings": warnings}
    return bg, inks, method, stats


def border_connected(candidate: np.ndarray) -> np.ndarray:
    """Scanline flood of all edge-connected candidates; avoid a per-pixel queue."""
    work = np.pad(candidate,1,constant_values=True)
    seen = np.zeros(work.shape,dtype=bool)
    stack = [(0,0)]
    height, width = work.shape
    while stack:
        y,x = stack.pop()
        if not work[y,x]:
            continue
        blocked_left = np.flatnonzero(~work[y,:x])
        left = int(blocked_left[-1]+1) if len(blocked_left) else 0
        blocked_right = np.flatnonzero(~work[y,x:])
        right = x+int(blocked_right[0]) if len(blocked_right) else width
        work[y,left:right] = False
        seen[y,left:right] = True
        for row in (y-1,y+1):
            if not 0 <= row < height:
                continue
            segment = work[row,left:right]
            starts = np.flatnonzero(segment & ~np.r_[False,segment[:-1]])
            stack.extend((row,left+int(s)) for s in starts)
    return seen[1:-1,1:-1]


def ink_cutout(rgb, original_alpha, bg, inks, config):
    inks = palette_check(inks,bg)
    output = np.empty((*rgb.shape[:2],4),dtype=np.uint8)
    poor_count = 0
    preserved_count = 0
    for row in range(0,rgb.shape[0],192):
        x = rgb[row:row+192].astype(np.float32)
        weights, residual = fit_inks(x-bg,inks,bg)
        coverage = weights.sum(axis=-1)
        alpha = np.clip((coverage-config["noise_floor"])/(1-config["noise_floor"]),0,1)
        alpha[alpha < config["alpha_cutoff"]] = 0
        pigment = (weights@inks)/np.maximum(coverage[...,None],1e-6)
        dematted = (x-(1-alpha[...,None])*bg)/np.maximum(alpha[...,None],1e-6)
        mix = np.clip((alpha-.6)/.4,0,1)[...,None]
        fg = pigment*(1-mix)+np.clip(dematted,0,255)*mix
        poor = (residual>20) & (alpha>.05)
        poor_count += int(poor.sum())
        if config["preserve_unmodeled"]:
            # Opaque pigment variation may fall outside a small palette. Low
            # coverage residuals often come from JPEG ringing and must NOT be
            # restored as opaque original RGB (that recreates a black fringe).
            preserve = poor & (alpha >= .85)
            preserved_count += int(preserve.sum())
            fg[preserve] = x[preserve]
            alpha[preserve] = 1
        alpha = np.minimum(alpha,original_alpha[row:row+192]/255.)
        output[row:row+192,:,:3] = np.rint(np.clip(fg,0,255)).astype(np.uint8)
        output[row:row+192,:,3] = np.rint(alpha*255).astype(np.uint8)
    return output, {"poor_fit_pixels": poor_count,
                    "unmodeled_pixels_preserved": preserved_count}


def connected_cutout(rgb, original_alpha, bg, config):
    delta = rgb.astype(np.float32)-bg
    candidate = np.max(np.abs(delta),axis=-1)<=config["background_tolerance"]
    candidate |= original_alpha==0
    outside = border_connected(candidate)
    alpha = original_alpha.astype(np.float32)/255
    alpha[outside] = 0
    fg = rgb.astype(np.float32).copy()
    radius = int(config["edge_radius"])
    if radius:
        dilated = np.asarray(Image.fromarray(outside.astype(np.uint8)*255).filter(
            ImageFilter.MaxFilter(2*radius+1)))>0
        band = dilated & ~outside
        # Smallest alpha with any in-gamut foreground for this known background.
        positive = np.maximum(delta,0)/np.maximum(255-bg,1e-6)
        negative = np.maximum(-delta,0)/np.maximum(bg,1e-6)
        coverage = np.max(np.maximum(positive,negative),axis=-1)
        coverage = np.clip(coverage,0,1)
        a = np.maximum(coverage[band,None],1e-6)
        fg[band] = (rgb[band]-(1-a)*bg)/a
        alpha[band] = np.minimum(alpha[band],coverage[band])
    return np.dstack((np.rint(np.clip(fg,0,255)).astype(np.uint8),
                     np.rint(alpha*255).astype(np.uint8))), {"border_connected_pixels": int(outside.sum())}


def load_mask(path, shape):
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.size != (shape[1],shape[0]):
            raise ValueError(f"Mask dimensions differ from oriented source: {path}")
        if np.any(np.asarray(im.convert("RGBA"))[...,3] != 255):
            raise ValueError(f"Mask must be opaque grayscale/RGB, not transparent: {path}")
        return np.asarray(im.convert("L"),dtype=np.float32)/255


def apply_masks(rgba, rgb, original_alpha, config):
    result = rgba.copy()
    if config.get("protect_mask"):
        strength = load_mask(config["protect_mask"],original_alpha.shape)
        old_a = original_alpha.astype(np.float32)/255
        new_a = result[...,3].astype(np.float32)/255
        blended_a = new_a*(1-strength)+old_a*strength
        premult = (result[...,:3]*(new_a*(1-strength))[...,None]
                   +rgb*(old_a*strength)[...,None])
        result[...,:3] = np.rint(np.clip(premult/np.maximum(blended_a[...,None],1e-6),0,255)).astype(np.uint8)
        result[...,3] = np.rint(blended_a*255).astype(np.uint8)
        solid = strength==1
        result[solid,:3] = rgb[solid]
        result[solid,3] = original_alpha[solid]
    if config.get("remove_mask"):
        strength = load_mask(config["remove_mask"],original_alpha.shape)
        result[...,3] = np.rint(result[...,3]*(1-strength)).astype(np.uint8)
    return result


def composite(im, bg):
    base = Image.new("RGBA",im.size,tuple(bg)+(255,))
    base.alpha_composite(im)
    return base.convert("RGB")


def fit_preview(im, size):
    return ImageOps.contain(im,size,Image.Resampling.LANCZOS)


def choose_detail(rgb, alpha, user_crop):
    h,w = alpha.shape
    if user_crop:
        x,y,cw,ch = user_crop
        if cw<=0 or ch<=0 or x<0 or y<0 or x+cw>w or y+ch>h:
            raise ValueError("Detail crop falls outside oriented source.")
        return (x,y,x+cw,y+ch)
    # Sample a translucent edge near the top, often text; view other areas too.
    ys,xs = np.where((alpha>8)&(alpha<245))
    if len(ys):
        order = np.argsort(ys,kind="stable")
        index = order[min(len(order)-1,len(order)//12)]
        x,y = int(xs[index]),int(ys[index])
    else:
        x,y = w//2,h//2
    cw,ch = min(w,300),min(h,220)
    left,top = min(max(0,x-cw//2),w-cw), min(max(0,y-ch//2),h-ch)
    return (left,top,left+cw,top+ch)


def inspection_images(rgb, rgba, out, detail):
    im = Image.fromarray(rgba)
    cell_w, cell_h = 600,650
    contact = Image.new("RGB",(cell_w*2,cell_h*2),"#d7dbe0")
    draw = ImageDraw.Draw(contact)
    backgrounds = [(255,255,255),(160,166,176),(28,28,32),(45,105,115)]
    for i,bg in enumerate(backgrounds):
        x,y = (i%2)*cell_w,(i//2)*cell_h
        draw.text((x+10,y+8),f"Output on RGB{bg} (PNG is transparent)",fill="black")
        tile = fit_preview(composite(im,bg),(cell_w-12,cell_h-36))
        contact.paste(tile,(x+(cell_w-tile.width)//2,y+30))
    contact.save(out/"preview.png",optimize=True)
    box = choose_detail(rgb,rgba[...,3],detail)
    cw,ch = box[2]-box[0],box[3]-box[1]
    scale = min(3,900/max(cw,ch))
    size = (round(cw*scale),round(ch*scale))
    canvas = Image.new("RGB",(size[0]*3,size[1]+28),"#d7dbe0")
    draw = ImageDraw.Draw(canvas)
    pieces = [Image.fromarray(rgb).crop(box),composite(im,(235,235,235)).crop(box),
              composite(im,(45,105,115)).crop(box)]
    for i,(piece,label) in enumerate(zip(pieces,["Original","Light background","Color background"])):
        draw.text((i*size[0]+5,7),label,fill="black")
        canvas.paste(piece.resize(size,Image.Resampling.NEAREST),(i*size[0],28))
    canvas.save(out/"edge_detail.png",optimize=True)
    return box


def write_json(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def validate_config(config):
    if config["method"] not in ("auto","inks","connected"):
        raise ValueError("method must be auto, inks, or connected.")
    for key in ("noise_floor","alpha_cutoff"):
        if not 0<=config[key]<.5:
            raise ValueError(f"{key} must be in [0, 0.5).")
    for key,upper in (("edge_radius",15),("crop_padding",10000),("background_tolerance",255)):
        if not isinstance(config[key],(float,int)) or not 0<=config[key]<=upper:
            raise ValueError(f"Invalid {key}.")
    if config.get("inks"):
        for ink in config["inks"]:
            color(ink)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["analyze","extract"])
    parser.add_argument("input",type=Path)
    parser.add_argument("--out",type=Path,help="Assigned owned .tmp run or a revision under it; otherwise prepare one.")
    parser.add_argument("--config",type=Path)
    parser.add_argument("--background",help="#RRGGBB former matte")
    parser.add_argument("--method",choices=["auto","inks","connected"])
    parser.add_argument("--crop",nargs=4,type=int,metavar=("X","Y","WIDTH","HEIGHT"))
    args = parser.parse_args()
    source = Path(os.path.abspath(args.input))
    out, workspace_info = extraction_directory(source, args.out)
    source = source.resolve(strict=True)
    if workspace_info:
        for key, value in workspace_info["environment"].items():
            os.environ[key] = value
        print(json.dumps({"workspace": workspace_info},ensure_ascii=True),file=sys.stderr)
    config = DEFAULTS.copy()
    if args.config:
        raw = json.loads(args.config.read_text(encoding="utf-8"))
        if not isinstance(raw,dict) or set(raw)-KEYS:
            raise ValueError(f"Unknown recipe fields: {set(raw)-KEYS if isinstance(raw,dict) else raw}")
        config.update(raw)
        for key in ("protect_mask","remove_mask"):
            if config.get(key):
                config[key] = str((args.config.resolve().parent/Path(config[key])).resolve(strict=True))
    if args.background:
        config["background_rgb"] = color(args.background).tolist()
    if args.method:
        config["method"] = args.method
    validate_config(config)
    rgb, old_alpha, notes = read_image(source)
    bg, inks, method, analysis = analyze(rgb,old_alpha,config)
    analysis["warnings"].extend(notes)
    out.mkdir(parents=True,exist_ok=True)
    write_json(out/"analysis.json",analysis)
    original = Image.fromarray(rgb)
    fit_preview(original,(1000,1000)).save(out/"source_preview.jpg",quality=94)
    grid = fit_preview(original,(1200,1200))
    draw = ImageDraw.Draw(grid)
    factor = grid.width/original.width
    spacing = max(50,round(max(original.size)/10/50)*50)
    for x in range(0,original.width,spacing):
        at = round(x*factor)
        draw.line((at,0,at,grid.height),fill="#f06060")
        draw.text((at+3,3),str(x),fill="white",stroke_width=1,stroke_fill="black")
    for y in range(spacing,original.height,spacing):
        at = round(y*factor)
        draw.line((0,at,grid.width,at),fill="#f06060")
        draw.text((3,at+3),str(y),fill="white",stroke_width=1,stroke_fill="black")
    grid.save(out/"coordinate_grid.jpg",quality=94)
    if args.action == "analyze":
        print(json.dumps(analysis,ensure_ascii=True,indent=2))
        return
    if not analysis["explicit_background"]:
        if analysis["existing_transparency_fraction"]>.01 or analysis["border"]["confidence"]<.65:
            raise ValueError("Calibration needed. Inspect analysis.json and supply known background "
                             "RGB/points in a recipe; no cutout was written.")
    config.update(background_rgb=bg.tolist(),method=method)
    # Replace sample coordinates with resolved colors to make the run reproducible.
    config.pop("background_points",None)
    config.pop("ink_points",None)
    if method == "inks":
        config["inks"] = inks
        rgba, metrics = ink_cutout(rgb,old_alpha,bg,inks,config)
    else:
        rgba, metrics = connected_cutout(rgb,old_alpha,bg,config)
    rgba = apply_masks(rgba,rgb,old_alpha,config)
    im = Image.fromarray(rgba)
    bounds = im.getbbox()
    if bounds is None:
        raise ValueError("No retained foreground; adjust matte/palette before delivering.")
    im.save(out/"subject.png",optimize=True)
    pad = int(config["crop_padding"])
    box = (max(0,bounds[0]-pad),max(0,bounds[1]-pad),
           min(im.width,bounds[2]+pad),min(im.height,bounds[3]+pad))
    im.crop(box).save(out/"subject_cropped.png",optimize=True)
    Image.fromarray(rgba[...,3]).save(out/"alpha.png",optimize=True)
    detail_box = inspection_images(rgb,rgba,out,args.crop)
    write_json(out/"recipe.json",config)
    with Image.open(out/"subject.png") as check:
        if not np.array_equal(np.asarray(check),rgba):
            raise RuntimeError("Saved PNG did not match computed RGBA.")
    report = {"source": str(source),"sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
              "created_utc": datetime.now(timezone.utc).isoformat(),"size": list(im.size),
              "method":method,"crop_box":list(box),"detail_box":list(detail_box),
              "alpha_counts": {"transparent":int((rgba[...,3]==0).sum()),
                               "translucent":int(((rgba[...,3]>0)&(rgba[...,3]<255)).sum()),
                               "opaque":int((rgba[...,3]==255).sum())},
              "metrics": metrics,"warnings":analysis["warnings"],
              "limitation":"Numerical matte estimate; shared-color subject regions require masks. "
                           "Inspect all backgrounds and critical details before delivery."}
    write_json(out/"report.json",report)
    print(json.dumps(report,ensure_ascii=True,indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError,OSError) as exc:
        print(f"Error: {exc}",file=sys.stderr)
        sys.exit(2)
