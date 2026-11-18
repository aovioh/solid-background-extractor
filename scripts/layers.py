"""VL-planned MobileSAM regions, background topology, color separation and QA.

The tool does not perform the VL review. It records it and supplies evidence.
MobileSAM produces a region prior, never a physical alpha or hidden PSD layers.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import gc
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import uuid
import zipfile
import zlib

sys.path.insert(0,str(Path(__file__).resolve().parent))
from bootstrap import activate_paths,entrypoint
if __name__=='__main__':entrypoint('layered')
else:activate_paths()

import numpy as np
from PIL import Image,ImageDraw,ImageOps
from scipy import ndimage as nd

import extract as color_engine
from workspace import digest,inside_run,validate_run
from bootstrap import skill_root,bundle_check
from fur_matte import matte as fur_matte, ALGORITHM_VERSION as FUR_ALGORITHM_VERSION

KINDS={'ink','opaque_subject','panel','glow','fur','remove'}


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def binary_image(path,mask):Image.fromarray(mask.astype(np.uint8)*255).save(path,optimize=True)


def point_mask_value(mask,points):
    return [bool(mask[int(round(y)),int(round(x))]) for x,y in points]


def points(value,shape):
    result=[];h,w=shape
    for p in value:
        if len(p)!=2 or not np.isfinite(p).all():raise ValueError('Points need finite [x,y] coordinates.')
        x,y=map(float,p)
        if not 0<=round(x)<w or not 0<=round(y)<h:raise ValueError(f'Point outside oriented source: {p}')
        result.append([x,y])
    return result


def validate_plan(plan,source,shape):
    h,w=shape
    if plan.get('schema_version')!=1:raise ValueError('Use layer plan schema_version=1.')
    if plan.get('source_sha256')!=digest(source) or plan.get('oriented_size')!=[w,h]:
        raise ValueError('Plan source hash/EXIF-oriented dimensions do not match source.')
    vl=plan.get('vl_review',{})
    if vl.get('inspected') is not True or vl.get('branch') not in ('A','B') or not vl.get('reason'):
        raise ValueError('Agent must actually view the source and record vl_review inspected, branch A/B, reason.')
    if vl.get('background_kind')!='solid':
        raise ValueError('This renderer currently supports a sampled solid matte only; patterned/gradient background needs local-matte calibration, not a global RGB guess.')
    if plan.get('iteration',0) not in (0,1,2):raise ValueError('At most two local revisions after iteration 0.')
    bg=plan.get('background',{})
    color_engine.color(bg.get('rgb'))
    bg['known_points']=points(bg.get('known_points',[]),shape)
    ids=[]
    for region in plan.get('regions',[]):
        identifier=region.get('id','')
        if not re.fullmatch('[a-z][a-z0-9_-]{0,47}',identifier) or identifier in ids:raise ValueError('Each region needs a unique simple id.')
        ids.append(identifier)
        if region.get('kind') not in KINDS:raise ValueError(f'Unknown region kind: {region.get("kind")}')
        selector=region.get('selector',{})
        if selector.get('backend')=='mobilesam':
            targets=selector.get('targets',[])
            if not targets:raise ValueError(f'{identifier}: MobileSAM requires target boxes/points.')
            if selector.get('expected_instances',len(targets))!=len(targets):raise ValueError('expected_instances must equal assigned targets; no silent missing instances.')
            for target in targets:
                if 'box' in target:
                    b=target['box']
                    if len(b)!=4 or not np.isfinite(b).all():raise ValueError('Box needs finite [x0,y0,x1,y1].')
                    x0,y0,x1,y1=b
                    if not 0<=x0<x1<=w or not 0<=y0<y1<=h:raise ValueError(f'{identifier}: invalid original-coordinate box.')
                elif not target.get('positive'):raise ValueError('A target needs a box or a positive point.')
                target['positive']=points(target.get('positive',[]),shape)
                target['negative']=points(target.get('negative',[]),shape)
        elif selector.get('backend') not in ('box','mask','all','adjacent',None):raise ValueError('Unknown selector backend.')
        if region['kind'] in ('opaque_subject','fur') and selector.get('backend')!='mobilesam':
            raise ValueError('Opaque subjects/fur use bundled MobileSAM, not hand-guessed broad protection.')
    if plan['vl_review']['branch']=='A' and not plan.get('regions'):raise ValueError('Layered branch A must declare processing regions.')
    for r in plan.get('regions',[]):
        if r.get('around') and r['around'] not in ids:raise ValueError('glow around must reference a declared region.')


@contextmanager
def inference_slot(root):
    """Limit heavy inference across up to eight planning workers to one process."""
    folder=root/'.runtime';folder.mkdir(exist_ok=True);lock=folder/'mobilesam-inference.lock'
    token=uuid.uuid4().hex;deadline=time.monotonic()+180
    while True:
        try:
            with lock.open('x',encoding='utf-8') as f:json.dump({'pid':os.getpid(),'token':token},f)
            break
        except FileExistsError:
            if time.monotonic()>deadline:raise ValueError('MobileSAM inference slot busy/stale. Coordinator must check the owning PID; do not spawn extra model copies.')
            time.sleep(.15)
    try:yield
    finally:
        if lock.exists() and json.loads(lock.read_text(encoding='utf-8')).get('token')==token:lock.unlink()


SAM_CACHE_SCHEMA=1
SAM_CACHE_ALGORITHM='prompt-predictions-v1'


def sam_cache_context(plan,manifest,region,target,target_index,shape):
    """All prompt, selection and source inputs; scoped to the owned image run."""
    selector={k:v for k,v in region.get('selector',{}).items() if k!='targets'}
    return {'schema':SAM_CACHE_SCHEMA,'algorithm':SAM_CACHE_ALGORITHM,
            'source_sha256':plan['source_sha256'],
            'checkpoint_sha256':manifest['checkpoint_sha256'],
            'shape':list(shape),'region_id':region['id'],
            'region_kind':region['kind'],'selector':selector,
            'target_index':int(target_index),'target':target,
            'background':plan.get('background',{})}


def sam_cache_path(cache,context):
    encoded=json.dumps(context,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf-8')
    # Keep filenames short for image folders near Windows' legacy MAX_PATH.
    # Full provenance remains in the archive and is compared on every load;
    # a truncated-name collision can only cause a miss, never a wrong reuse.
    return cache/(hashlib.sha256(encoded).hexdigest()[:24]+'.npz')


def sam_prediction_digest(masks,scores):
    value=hashlib.sha256()
    for array in (masks,scores):
        value.update(str(array.dtype).encode('ascii'))
        value.update(str(array.shape).encode('ascii'))
        value.update(np.ascontiguousarray(array).tobytes())
    return value.hexdigest()


def load_sam_prediction(path,context,shape):
    """Corrupt or stale prediction evidence is a miss, never a cached pass."""
    try:
        with path.open('rb') as handle:
            with np.load(handle,allow_pickle=False) as state:
                metadata=json.loads(str(state['metadata'].item()))
                masks=np.asarray(state['masks']);scores=np.asarray(state['scores'])
                stored_digest=str(state['prediction_sha256'].item())
        if metadata!=context or masks.dtype!=np.bool_ or masks.shape!=(3,*shape):return None
        if scores.shape!=(3,) or scores.dtype.kind!='f' or not np.isfinite(scores).all():return None
        if stored_digest!=sam_prediction_digest(masks,scores):return None
        return masks,scores
    except (OSError,KeyError,TypeError,ValueError,IndexError,EOFError,zipfile.BadZipFile,zlib.error):
        return None


def save_sam_prediction(path,context,masks,scores):
    path.parent.mkdir(exist_ok=True)
    temporary=path.with_name(path.stem+'.p'+uuid.uuid4().hex[:8]+'.npz')
    try:
        np.savez_compressed(temporary,metadata=np.array(json.dumps(context,sort_keys=True,separators=(',',':'),ensure_ascii=False)),
                            masks=masks,scores=scores,
                            prediction_sha256=np.array(sam_prediction_digest(masks,scores)))
        os.replace(temporary,path)
    finally:
        if temporary.exists():temporary.unlink()


def infer_mobile_targets(rgb,plan,run,root,manifest,pending):
    """Load one model only if at least one region prompt lacks valid evidence."""
    from bootstrap import dependencies
    root=dependencies()
    with inference_slot(root):
        import torch
        torch.set_num_threads(4)
        sys.path.insert(0,str(root/'vendor/MobileSAM'))
        from mobile_sam import sam_model_registry,SamPredictor
        model=sam_model_registry['vit_t'](checkpoint=None)
        model.load_state_dict(torch.load(root/'vendor/MobileSAM/weights/mobile_sam.pt',map_location='cpu',weights_only=True))
        model.eval().to('cpu');predictor=SamPredictor(model)
        cache=run/'model_cache';cache.mkdir(exist_ok=True)
        key=hashlib.sha256((plan['source_sha256']+manifest['checkpoint_sha256']).encode()).hexdigest()
        path=cache/(key+'.pt')
        with torch.inference_mode():
            if path.exists():
                state=torch.load(path,map_location='cpu',weights_only=True)
                if state['source_sha256']!=plan['source_sha256']:raise ValueError('Embedding source mismatch.')
                predictor.features=state['features'];predictor.original_size=tuple(state['original_size']);predictor.input_size=tuple(state['input_size']);predictor.is_image_set=True
            else:
                predictor.set_image(rgb)
                torch.save({'source_sha256':plan['source_sha256'],'features':predictor.features.cpu(),
                            'original_size':list(predictor.original_size),'input_size':list(predictor.input_size)},path)
            for region,index,target,context,cache_path in pending:
                positive=target['positive'];negative=target['negative']+plan['background'].get('known_points',[])
                coords=np.array(positive+negative) if positive or negative else None
                labels=np.array([1]*len(positive)+[0]*len(negative)) if coords is not None else None
                masks,scores,_=predictor.predict(box=np.asarray(target['box']) if 'box' in target else None,
                    point_coords=coords,point_labels=labels,multimask_output=True)
                save_sam_prediction(cache_path,context,masks,scores)
        del predictor,model;gc.collect()


def mobile_regions(rgb,plan,run):
    selected={};reports={}
    requested=[r for r in plan.get('regions',[]) if r.get('selector',{}).get('backend')=='mobilesam']
    if not requested:return selected,reports
    # Cache lookup stays before binary dependency imports, inference locking and
    # model construction. Raw predictions, not pass flags, are reused: every
    # candidate/point/box/area/CT/duplicate check below runs on hits too.
    root=skill_root();manifest=bundle_check(root);cache=run/'sam_cache';cache.mkdir(exist_ok=True)
    prediction_paths={};pending=[]
    for region in requested:
        for index,target in enumerate(region['selector']['targets']):
            context=sam_cache_context(plan,manifest,region,target,index,rgb.shape[:2]);path=sam_cache_path(cache,context)
            cached=load_sam_prediction(path,context,rgb.shape[:2]) if path.exists() else None
            if cached is None:pending.append((region,index,target,context,path))
            prediction_paths[(region['id'],index)]=(path,context)
            # CT pages can have many targets. Do not keep three full-size
            # predictions per target resident while inspecting other targets.
            del cached
    if pending:infer_mobile_targets(rgb,plan,run,root,manifest,pending)
    for region in requested:
        union=np.zeros(rgb.shape[:2],bool);target_reports=[]
        for target_index,target in enumerate(region['selector']['targets']):
            positive=target['positive'];negative=target['negative']+plan['background'].get('known_points',[])
            cache_path,context=prediction_paths[(region['id'],target_index)]
            cached=load_sam_prediction(cache_path,context,rgb.shape[:2])
            if cached is None:raise ValueError('MobileSAM prediction evidence changed during processing; retry the local render.')
            masks,scores=cached
            candidates=[]
            for i,raw in enumerate(masks):
                mask=nd.binary_fill_holes(raw) if region['selector'].get('fill_holes',False) else raw.copy()
                area=float(mask.mean());valid=area>region['selector'].get('min_fraction',.00001) and area<region['selector'].get('max_fraction',.93)
                positive_ok=all(point_mask_value(mask,positive))
                negative_ok=not any(point_mask_value(mask,negative))
                extra=0.
                if 'box' in target:
                    x0,y0,x1,y1=map(int,target['box']);inside=mask[y0:y1,x0:x1].sum();extra=float((mask.sum()-inside)/max(mask.sum(),1))
                    valid &= extra<=region['selector'].get('max_outside_box_fraction',.20)
                valid &= positive_ok and negative_ok
                candidates.append({'index':i,'valid':bool(valid),'model_score':float(scores[i]),
                    'area_fraction':area,'positive_ok':positive_ok,'negative_ok':negative_ok,'outside_box_fraction':extra,
                    'ranking':float(scores[i])-extra})
            feasible=[c for c in candidates if c['valid']]
            if not feasible:
                reports[region['id']]={'error':'No candidate passes point/area/background/box constraints. Refine this target with explicit positive/negative points.', 'candidates':candidates}
                break
            chosen=max(feasible,key=lambda c:c['ranking']);mask=masks[chosen['index']]
            if region['selector'].get('fill_holes',False):mask=nd.binary_fill_holes(mask)
            if region['selector'].get('refine_outline')=='contrast_component':
                # SAM supplies the semantic search domain; source contrast
                # supplies the actual CT/skull outline at original pixels.
                contrast=np.max(abs(rgb.astype(np.float32)-np.asarray(plan['background']['rgb'])),axis=2)
                domain=nd.binary_dilation(mask,iterations=3)
                if 'box' in target:
                    bmask=np.zeros(mask.shape,bool);x0,y0,x1,y1=map(int,target['box']);bmask[y0:y1,x0:x1]=True;domain&=bmask
                labels_cc,n=nd.label((contrast>region['selector'].get('contrast_threshold',30))&domain)
                overlap=np.bincount(labels_cc[mask].ravel(),minlength=n+1);overlap[0]=0
                if not overlap.any():
                    reports[region['id']]={'error':'No contrast component inside the SAM object; do not manufacture a convex hull.'};break
                component=labels_cc==int(overlap.argmax());mask=nd.binary_fill_holes(component)
                if not all(point_mask_value(mask,positive)) or any(point_mask_value(mask,negative)):
                    reports[region['id']]={'error':'Contrast refinement lost foreground points or crossed background points.'};break
            # Different targets must correspond to distinct object regions.
            if union.any() and (mask&union).sum()/max(mask.sum(),1)>.85:
                reports[region['id']]={'error':'Target duplicates a previous instance; refine separate target boxes.'};break
            union|=mask;target_reports.append({'selected':chosen,'candidates':candidates})
        else:
            selected[region['id']]=union
            reports[region['id']]={'target_count':len(target_reports),'targets':target_reports,
                                  'raw_area':int(union.sum()),'checkpoint_sha256':manifest['checkpoint_sha256']}
    return selected,reports


def selector_mask(region,shape,base_dir,background_exterior=None):
    selector=region.get('selector',{});backend=selector.get('backend','all');h,w=shape
    if backend=='all':return np.ones(shape,bool)
    if backend=='mask':
        return color_engine.load_mask((base_dir/selector['path']).resolve(strict=True),shape)>.5
    if backend=='box':
        values=selector.get('box');x0,y0,x1,y1=map(int,values)
        if not 0<=x0<x1<=w or not 0<=y0<y1<=h:raise ValueError('Region box outside source.')
        result=np.zeros(shape,bool);result[y0:y1,x0:x1]=True;return result
    if backend=='adjacent':
        if background_exterior is None:raise ValueError('Adjacent selector requires background topology.')
        radius=int(selector.get('radius',2))
        if not 0<=radius<=64:raise ValueError('Adjacent selector radius must be 0..64.')
        result=nd.binary_dilation(background_exterior,iterations=radius) if radius else background_exterior.copy()
        if selector.get('box'):
            x0,y0,x1,y1=map(int,selector['box']);clip=np.zeros(shape,bool);clip[y0:y1,x0:x1]=True;result&=clip
        if selector.get('exclude_subject_ids'):
            raise ValueError('Adjacent selector cannot exclude semantic subjects without an explicit remove mask.')
        return result
    raise ValueError('Selector could not be resolved.')


def background_topology(rgb,old_alpha,plan):
    bg=np.asarray(plan['background']['rgb'],dtype=np.float32)
    tolerance=plan['background'].get('tolerance',16)
    possible=np.max(abs(rgb.astype(np.float32)-bg),axis=2)<=tolerance
    possible|=old_alpha==0
    seed=np.zeros(possible.shape,bool);seed[0]=possible[0];seed[-1]=possible[-1];seed[:,0]=possible[:,0];seed[:,-1]=possible[:,-1]
    for x,y in plan['background'].get('known_points',[]):
        seed[round(y),round(x)]=possible[round(y),round(x)]
    connected=nd.binary_propagation(seed,mask=possible)
    return possible,connected,possible&~connected


def local_matte(rgb,old_alpha,mask,bg,width,outward=1):
    """Conservative interior + nearest interior color in narrow unknown boundary.

    Not a learned fur matting model. The exact core is retained; output evidence
    exposes approximation errors rather than calling confidence an alpha.
    """
    width=int(width);outward=int(outward)
    if not 1<=width<=128 or not 0<=outward<=128:raise ValueError('Boundary width/outward must be 1..128 / 0..128 source pixels.')
    core=nd.binary_erosion(mask,iterations=width)
    if not core.any():raise ValueError('Empty confident core after erosion; reduce width or refine subject selection.')
    support=nd.binary_dilation(mask,iterations=outward) if outward else mask.copy()
    ys,xs=np.where(support);margin=width+3
    box=(max(0,int(xs.min())-margin),max(0,int(ys.min())-margin),min(mask.shape[1],int(xs.max())+1+margin),min(mask.shape[0],int(ys.max())+1+margin))
    x0,y0,x1,y1=box;local=rgb[y0:y1,x0:x1].astype(np.float32);c=core[y0:y1,x0:x1];s=support[y0:y1,x0:x1]
    nearest_index=nd.distance_transform_edt(~c,return_distances=False,return_indices=True)
    nearby=local[nearest_index[0],nearest_index[1]];v=nearby-bg
    a=np.clip(np.sum((local-bg)*v,axis=2)/np.maximum(np.sum(v*v,axis=2),1),0,1)
    a[a<.02]=0;a[c]=1;a[~s]=0
    color=(local-(1-a[...,None])*bg)/np.maximum(a[...,None],.02)
    blend=np.clip((a-.25)/.5,0,1)[...,None]
    color=nearby*(1-blend)+np.clip(color,0,255)*blend;color[c]=local[c]
    a=np.minimum(a,old_alpha[y0:y1,x0:x1]/255.)
    result=np.zeros((*mask.shape,4),dtype=np.uint8)
    result[y0:y1,x0:x1,:3]=np.rint(np.clip(color,0,255)).astype(np.uint8)
    result[y0:y1,x0:x1,3]=np.rint(a*255).astype(np.uint8)
    return result,core,support


def compose_patch(result,patch,support,core,rgb,old_alpha,replace=False):
    # All regions derive from the SAME flattened observation. Alpha-over would
    # duplicate the edge coverage and brighten/thicken text. Choose ownership.
    # A fur matte owns its unknown band, including newly transparent gaps.
    # Keeping the more opaque old estimate would undo the matting operation.
    use=support if replace else support&(patch[...,3]>=result[...,3])
    result[use]=patch[use]
    result[core,:3]=rgb[core];result[core,3]=old_alpha[core]


def layer_cache_key(region,plan,selected,dependency,algorithm):
    # A source/background seed edit can change SAM selection or an adjacent
    # topology selector without changing the region JSON. Include the resolved
    # prior and full matte context so an old patch cannot undo the new choice.
    prior=selected.get(region['id'])
    context={'region':region,'background':plan['background'],
             'source_sha256':plan['source_sha256'],'dependency':dependency,
             'selected_mask_sha256':None if prior is None else hashlib.sha256(np.packbits(prior).tobytes()).hexdigest(),
             'algorithm':algorithm}
    return hashlib.sha256(json.dumps(context,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf-8')).hexdigest()


def immutable_evidence_link(source,destination):
    """Expose one immutable cached PNG without re-encoding its pixels.

    Hard links are ordinary files, not symlinks/reparse points. Nothing in the
    renderer writes to these revision paths after linking them. Exclusive-copy
    fallback preserves no-overwrite behavior on filesystems without hard links.
    """
    try:
        os.link(source,destination)
    except FileExistsError:
        raise
    except OSError:
        with destination.open('xb') as outgoing,source.open('rb') as incoming:
            shutil.copyfileobj(incoming,outgoing)


def cached_evidence_png(path,array):
    """Encode each diagnostic at its original size once per layer cache key."""
    if path.exists():return
    temporary=path.with_name(path.stem+'.p'+uuid.uuid4().hex[:8]+'.png')
    try:
        Image.fromarray(array).save(temporary,optimize=True)
        # A complete file replaces its temporary name atomically. Layer caches
        # are owned by one image worker; no revision reader sees partial bytes.
        os.replace(temporary,path)
    finally:
        if temporary.exists():temporary.unlink()


def layer_evidence(layer,out,identifier,mask,core,support,exterior):
    """Reuse immutable mask/core/trimap/adjacency/patch evidence across retries."""
    cached_evidence_png(layer/'mask.png',mask.astype(np.uint8)*255)
    cached_evidence_png(layer/'core.png',core.astype(np.uint8)*255)
    if not (layer/'trimap.png').exists():
        trimap=np.zeros(mask.shape,np.uint8);trimap[support]=128;trimap[core]=255
        cached_evidence_png(layer/'trimap.png',trimap)
    if not (layer/'adjacency.png').exists():
        adjacency=nd.binary_dilation(exterior,iterations=2)&support
        cached_evidence_png(layer/'adjacency.png',adjacency.astype(np.uint8)*255)
    for suffix,cached in (('mask','mask.png'),('core','core.png'),('trimap','trimap.png'),
                          ('background_adjacency','adjacency.png'),('candidate','patch.png')):
        immutable_evidence_link(layer/cached,out/(identifier+'_'+suffix+'.png'))


def render(source,run,plan_path,output_name):
    source,run,_,record=validate_run(source,run)
    plan_path=inside_run(run,plan_path);plan=json.loads(plan_path.read_text(encoding='utf-8'))
    rgb,old_alpha,notes=color_engine.read_image(source);validate_plan(plan,source,old_alpha.shape)
    if plan.get('iteration',0)>0:
        if not plan.get('previous_report'):raise ValueError('Local revision requires previous_report.')
        previous_path=inside_run(run,Path(plan['previous_report']))
        previous=json.loads(previous_path.read_text(encoding='utf-8'))
        previous_plan=json.loads((previous_path.parent/'plan.json').read_text(encoding='utf-8'))
        previous_review=json.loads((previous_path.parent/'vl_review.json').read_text(encoding='utf-8'))
        if previous_review.get('decision')!='revise' or plan['iteration']!=previous['iteration']+1:
            raise ValueError('Revision must follow an actual VL revise decision and increment iteration once.')
        failed=set(previous_review.get('failed_regions',[]))
        prior={r['id']:r for r in previous_plan.get('regions',[])}
        now={r['id']:r for r in plan.get('regions',[])}
        if set(prior)!=set(now):raise ValueError('Local retry cannot add/remove region IDs; fix the failed regions or create a separately explained new plan.')
        if plan['base']!=previous_plan['base'] or plan['background']!=previous_plan['background']:
            if 'base' not in failed and 'background' not in failed:
                raise ValueError('Base/background was not marked failed; freeze unchanged settings.')
        for identifier in prior:
            if identifier not in failed and now[identifier]!=prior[identifier]:
                raise ValueError(f'Unfailed region {identifier} changed in a local retry.')
    out=inside_run(run,Path(output_name))
    if out.exists():raise ValueError('Revision already exists; create a fresh revision directory.')
    out.mkdir();write(out/'plan.json',plan)
    possible,exterior,pockets=background_topology(rgb,old_alpha,plan)
    binary_image(out/'background_exterior.png',exterior);binary_image(out/'background_enclosed_candidates.png',pockets)
    bg=np.asarray(plan['background']['rgb'],np.float32)
    config=dict(color_engine.DEFAULTS);config.update(plan.get('base',{}))
    if config['method']=='transparent':
        result=np.zeros((*old_alpha.shape,4),np.uint8);metrics={'method':'transparent'}
    elif config['method']=='inks':
        color_engine.validate_config(config)
        result,metrics=color_engine.ink_cutout(rgb,old_alpha,bg,config.get('inks',[]),config)
    elif config['method']=='connected':
        color_engine.validate_config(config)
        result,metrics=color_engine.connected_cutout(rgb,old_alpha,bg,config)
    else:raise ValueError('VL plan must explicitly choose base method transparent, inks or connected; no numeric auto override.')
    if any(r['kind']=='fur' for r in plan.get('regions',[])) and config['method']!='transparent':
        raise ValueError('Fur requires a transparent base. Declare any neighboring text as scoped ink regions; a global base can restore background or override the hair matte.')
    selected,sam_reports=mobile_regions(rgb,plan,run)
    errors=[];warnings=list(notes);regions_report={};cores={};cache=run/'layer_cache';cache.mkdir(exist_ok=True)
    for r in plan.get('regions',[]):
        if r['id'] in sam_reports and sam_reports[r['id']].get('error'):errors.append({'region':r['id'],**sam_reports[r['id']]})
    for region in sorted(plan.get('regions',[]),key=lambda r:r.get('priority',10)):
        identifier=region['id'];kind=region['kind']
        if any(e.get('region')==identifier for e in errors):continue
        if region.get('around') and region['around'] not in selected:
            errors.append({'region':identifier,'error':'Referenced subject was not segmented.'});continue
        try:
            dependency=''
            if region.get('around'):
                ref=next(r for r in plan['regions'] if r['id']==region['around'])
                dependency=hashlib.sha256(np.packbits(selected[region['around']]).tobytes()+json.dumps(ref,sort_keys=True).encode()).hexdigest()
            algorithm=FUR_ALGORITHM_VERSION if kind=='fur' else 'local-v1'
            key=layer_cache_key(region,plan,selected,dependency,algorithm)
            layer=cache/(identifier+'-'+key[:16]);reused=layer.exists()
            if reused:
                patch=np.array(Image.open(layer/'patch.png'));state=np.load(layer/'state.npz');core=state['core'];support=state['support'];m=state['mask']
                warnings.extend(json.loads((layer/'warnings.json').read_text(encoding='utf-8')))
                matting_stats=json.loads((layer/'matting.json').read_text(encoding='utf-8')) if (layer/'matting.json').exists() else None
            else:
                m=selected[identifier] if identifier in selected else selector_mask(region,old_alpha.shape,plan_path.parent,exterior)
                core=np.zeros(old_alpha.shape,bool);support=m.copy();regional_warnings=[];matting_stats=None
                if kind=='fur':
                    if region.get('edge'):
                        raise ValueError('Fur uses matting settings, not the hard-edge width/outward fields. See references/fur_matting.md.')
                    patch,core,support,matting_stats=fur_matte(rgb,old_alpha,m,bg,region.get('matting',{}))
                    if any(not level['converged'] for level in matting_stats['levels']):
                        regional_warnings.append(identifier+': fur solver reached its iteration cap; inspect residuals and light/color edge details before approval.')
                    if any(level['relative_residual']>.01 for level in matting_stats['levels']):
                        raise ValueError('Fur matting did not converge adequately; revise the local recipe instead of publishing a fallback silhouette.')
                    regional_warnings.append(identifier+': known-matte hair estimate, not recovered original alpha; inspect fine strands, dark gaps, and the approach to the opaque interior.')
                elif kind in ('opaque_subject','panel'):
                    edge=region.get('edge',{});width=edge.get('width',3);outer=edge.get('outward',1)
                    patch,core,support=local_matte(rgb,old_alpha,m,bg,width,outer)
                elif kind=='glow':
                    if region.get('around'):
                        m=selected[region['around']]
                        radius=int(region.get('radius',35));inner=int(region.get('inner_width',5))
                        if not 1<=radius<=128 or not 1<=inner<=128:raise ValueError('glow radius/inner_width must be 1..128 source pixels.')
                        support=nd.binary_dilation(m,iterations=radius)&~nd.binary_erosion(m,iterations=inner)
                        if region['around'] in cores:support&=~cores[region['around']]
                    chroma=rgb.max(2).astype(np.int16)-rgb.min(2).astype(np.int16)
                    support&=chroma>=region.get('min_chroma',6)
                    positive=np.maximum(rgb.astype(np.float32)-bg,0)/np.maximum(255-bg,1)
                    negative=np.maximum(bg-rgb.astype(np.float32),0)/np.maximum(bg,1)
                    a=np.max(np.maximum(positive,negative),axis=2);a=np.clip((a-region.get('noise_floor',.01))/(1-region.get('noise_floor',.01)),0,1)
                    fg=(rgb-(1-a[...,None])*bg)/np.maximum(a[...,None],.01)
                    patch=np.dstack([np.rint(np.clip(fg,0,255)).astype(np.uint8),np.rint(np.minimum(a,old_alpha/255.)*255).astype(np.uint8)])
                    patch[~support,3]=0
                    regional_warnings.append(identifier+': glow uses a known-matte color estimate, not recovered original layers; inspect dark fringes and text overlap.')
                elif kind=='ink':
                    cfg=dict(color_engine.DEFAULTS);cfg.update(region.get('settings',{}));cfg['preserve_unmodeled']=False
                    patch,_=color_engine.ink_cutout(rgb,old_alpha,bg,region['inks'],cfg)
                    patch[~support,3]=0
                elif kind=='remove':
                    patch=np.zeros((*old_alpha.shape,4),np.uint8)
                    if not region.get('reason'):raise ValueError('Explicit remove needs a VL semantic reason.')
                layer.mkdir();Image.fromarray(patch).save(layer/'patch.png',optimize=True)
                np.savez_compressed(layer/'state.npz',core=core,support=support,mask=m)
                write(layer/'warnings.json',regional_warnings);warnings.extend(regional_warnings)
                if matting_stats is not None:write(layer/'matting.json',matting_stats)
            if kind=='remove':result[support,3]=0
            elif kind=='ink':result[support]=patch[support]
            else:compose_patch(result,patch,support,core,rgb,old_alpha,replace=kind=='fur')
            # Patch alone is inspection evidence, not a recovered editable PSD.
            # Cache immutable evidence once, then link/copy exact bytes into
            # every revision instead of compressing unchanged full-size PNGs.
            layer_evidence(layer,out,identifier,m,core,support,exterior)
            stats={'kind':kind,'raw_mask_pixels':int(m.sum()),'core_pixels':int(core.sum()),
                   'unknown_pixels':int((support&~core).sum()),'reused_unchanged_layer':reused,
                   'core_rgb_unchanged':bool(np.array_equal(result[core,:3],rgb[core])),
                   'core_alpha_unchanged':bool(np.array_equal(result[core,3],old_alpha[core])),
                   'core_overlap_with_exterior_candidate_fraction':float(exterior[core].mean()) if core.any() else 0.,
                   'sam':sam_reports.get(identifier),'matting':matting_stats}
            for x,y in plan['background'].get('known_points',[]):
                if core[round(y),round(x)]:errors.append({'region':identifier,'error':'Confident foreground includes an explicit background point.'})
            regions_report[identifier]=stats
            if core.any():cores[identifier]=core
        except ValueError as exc:errors.append({'region':identifier,'error':str(exc)})
    # Source-preservation is only execution evidence; it does not establish mask correctness.
    for x,y in plan['background'].get('known_points',[]):
        if result[round(y),round(x),3]>32:errors.append({'region':'composite','error':f'Known background point {x,y} remains opaque.'})
    for identifier,core in cores.items():
        if not np.array_equal(result[core,:3],rgb[core]) or not np.array_equal(result[core,3],old_alpha[core]):
            errors.append({'region':identifier,'error':'A later overlapping region changed a protected core. Adjust priority/support, not alpha-over stacking.'})
    if not np.any(result[...,3]):errors.append({'region':'composite','error':'Output is fully transparent.'})
    if plan.get('previous_report'):
        previous=json.loads(inside_run(run,Path(plan['previous_report'])).read_text(encoding='utf-8'))
        for identifier,stat in regions_report.items():
            old=previous.get('regions',{}).get(identifier)
            if old and old.get('core_pixels',0)>0 and stat['core_pixels']>0:
                ratio=stat['core_pixels']/old['core_pixels']
                if not .65<=ratio<=1.5:errors.append({'region':identifier,'error':'Confident-core area changed implausibly; inspect/resolve semantic selection before publication.','area_ratio':ratio})
    Image.fromarray(result).save(out/'subject.png',optimize=True);Image.fromarray(result[...,3]).save(out/'alpha.png',optimize=True)
    color_engine.inspection_images(rgb,result,out,plan.get('detail_crop'))
    overlay=rgb.astype(np.float32)
    for i,identifier in enumerate(regions_report):
        m=np.array(Image.open(out/(identifier+'_core.png')))>0
        tint=np.array([[220,60,180],[50,200,130],[60,120,250],[240,180,30]][i%4])
        overlay[m]=overlay[m]*.55+tint*.45
    ImageOps.contain(Image.fromarray(overlay.astype(np.uint8)),(1000,1200)).save(out/'region_overlay.jpg',quality=94)
    report={'schema_version':1,'source':str(source),'source_sha256':record['source_sha256'],'branch':plan['vl_review']['branch'],
            'iteration':plan.get('iteration',0),'candidate':str(out/'subject.png'),'candidate_sha256':digest(out/'subject.png'),
            'errors':errors,'warnings':warnings,'regions':regions_report,
            'background':{'rgb':bg.tolist(),'exterior_pixels':int(exterior.sum()),'enclosed_candidates_pixels':int(pockets.sum())},
            'visual_review_required':True,'base_metrics':metrics,'scope':'Processing regions from one flattened source; not recovered hidden layers.'}
    write(out/'pipeline_report.json',report);print(json.dumps(report,ensure_ascii=True,indent=2))
    if errors:return 3
    return 0


def review(source,run,revision,review_path):
    source,run,_,_=validate_run(source,run);folder=inside_run(run,revision);review_path=inside_run(run,review_path)
    evidence=json.loads(review_path.read_text(encoding='utf-8'));report=json.loads((folder/'pipeline_report.json').read_text(encoding='utf-8'))
    if evidence.get('decision') not in ('pass','revise','blocked'):raise ValueError('VL decision must be pass/revise/blocked.')
    required={'light','dark','color','alpha','region_overlay','edge_detail'}
    if not required.issubset(set(evidence.get('viewed',[]))):raise ValueError('Actual VL review must cover all composites, alpha, overlay and enlarged edge detail.')
    if not evidence.get('notes'):raise ValueError('Record a concrete visual observation, not a bare pass flag.')
    if evidence.get('candidate_sha256')!=digest(folder/'subject.png'):raise ValueError('Review must name the exact candidate hash.')
    if evidence['decision']=='pass' and report['errors']:raise ValueError('Cannot approve a candidate with numerical QA errors.')
    if evidence['decision']=='revise' and not evidence.get('failed_regions'):raise ValueError('Revision must identify failing region ids.')
    if evidence['decision']=='revise' and report['iteration']>=2:raise ValueError('Two local retries exhausted; record blocked or a concrete partial result, not another blind retry.')
    write(folder/'vl_review.json',evidence)
    print(json.dumps({'recorded':str(folder/'vl_review.json'),'decision':evidence['decision']},ensure_ascii=True))


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=['render','review'])
    parser.add_argument('input',type=Path);parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--plan',type=Path);parser.add_argument('--revision',type=Path,default=Path('v1'))
    parser.add_argument('--evidence',type=Path);args=parser.parse_args()
    if args.action=='render':
        if not args.plan:raise ValueError('render requires --plan.')
        return render(args.input,args.run,args.plan,str(args.revision))
    if not args.evidence:raise ValueError('review requires --evidence with actual VL observations.')
    review(args.input,args.run,args.revision,args.evidence);return 0


if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,OSError,KeyError) as exc:
        print(f'Error: {exc}',file=sys.stderr);sys.exit(2)
