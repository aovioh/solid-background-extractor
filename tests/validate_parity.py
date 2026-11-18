"""Developer-only old/new pixel regression on owned copies, using a Git backup.

Runs existing local models only; never installs, downloads or edits source art.
The --root directory must be a newly created child of skill/.tmp, not user data.
"""
from contextlib import redirect_stdout
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from bootstrap import entrypoint, skill_root
entrypoint('layered')
import numpy as np
from PIL import Image, ImageDraw
import workflow as flow
from workspace import prepare, cleanup


def main():
    root = Path(sys.argv[1]).resolve()
    skill = skill_root()
    if root.parent != (skill/'.tmp').resolve() or root.exists():
        raise ValueError('Use a new validation directory directly under skill/.tmp.')
    root.mkdir()
    old = root/'old'; old.mkdir()
    for name in ('layers.py', 'extract.py', 'fur_matte.py', 'workspace.py', 'bootstrap.py', 'runtime_manager.py'):
        content = subprocess.check_output(['git', '-C', str(skill), 'show', 'backup-before-streamline-v1:scripts/'+name])
        (old/name).write_bytes(content)
    # Local artwork and coordinates are supplied explicitly, never shipped as
    # reusable production recipes. Manifest: {name:{source:absolute,recipe:{...}}}.
    cases = flow.read(Path(sys.argv[2])) if len(sys.argv)>2 else {}
    sources = {name: Path(case['source']) for name, case in cases.items()}
    recipes = {name: case['recipe'] for name, case in cases.items()}
    # Synthetic fur has known alpha and fully opaque dark interior; exact
    # baseline parity supplements the known-alpha quality tests.
    from test_fur_matte import scene
    rgb, _, _, _ = scene()
    for name in ('fur', 'flat'):
        folder = root/name; folder.mkdir()
        source = folder/'source.png'
        if name == 'fur':
            Image.fromarray(rgb).save(source)
            recipe = {'profile':'fur','reason':'Regression fixture: translucent fibers and solid dark interior.',
                      'background':{'rgb':[0,0,0]},
                      'regions':[{'id':'fur','box':[55,55,270,270],'positive':[[160,160]],
                                  'matting':{'inner_width':28,'outer_width':40,'solve_long_side':320}}]}
        else:
            im = Image.new('RGB', (640,480), 'black'); draw = ImageDraw.Draw(im)
            draw.text((100,100), 'SMOOTH LETTERING', fill=(245,239,223), font_size=45)
            im.save(source)
            recipe = {'profile':'flat','reason':'Regression fixture: ivory lettering on black.'}
        sources[name] = source
        recipes[name] = recipe
    records = []
    for name in ('flat', *[n for n in cases if n not in ('flat','fur')], 'fur'):
        source = sources[name]
        folder = root/name; folder.mkdir(exist_ok=True)
        if source.parent != folder:
            copy = folder/('source'+source.suffix)
            shutil.copy2(source, copy); source = copy
        run = Path(prepare(source)['run'])
        plan = flow.compile_plan(source, run, recipes[name])
        plan_path = run/'baseline-plan.json'; flow.write(plan_path, plan)
        started = time.perf_counter()
        with (run/'baseline.log').open('w', encoding='utf-8') as log:
            result = subprocess.run([sys.executable,'-B',str(old/'layers.py'),'render',str(source),
                                     '--run',str(run),'--plan',str(plan_path),'--revision','baseline'],
                                    stdout=log,stderr=subprocess.STDOUT)
        old_seconds = time.perf_counter()-started
        if result.returncode not in (0,3):
            raise RuntimeError(f'{name}: old renderer failed; see {run}/baseline.log')
        start = time.perf_counter()
        current = flow.process(run, recipes[name], True)
        new_seconds = time.perf_counter()-start
        first = np.array(Image.open(run/'baseline'/'subject.png'))
        second = np.array(Image.open(current['candidate']))
        record = {'case':name,'identical_rgba':bool(np.array_equal(first,second)),
                  'changed_pixels':int(np.any(first!=second,axis=2).sum()),
                  'baseline_seconds':round(old_seconds,3),'facade_seconds':round(new_seconds,3),
                  'baseline_errors':flow.read(run/'baseline'/'pipeline_report.json')['errors'],
                  'facade_errors':current['errors'],'run':str(run)}
        if name != 'flat' and not current['errors']:
            # Same candidate generated again through local caches; no new model.
            start = time.perf_counter()
            repeated = flow.render_plan(source,run,plan,'cachecheck',recipes[name])
            record['cache_seconds'] = round(time.perf_counter()-start,3)
            record['cached_identical_rgba'] = bool(np.array_equal(second,np.array(Image.open(repeated['candidate']))))
        records.append(record)
        flow.write(root/'results.json', records)
        print(json.dumps(record),flush=True)
    if any(not r['identical_rgba'] or r['baseline_errors'] != r['facade_errors'] or
           not r.get('cached_identical_rgba',True) for r in records):
        raise RuntimeError('Pixel/QA parity failed; inspect records.')
    print('PARITY PASS', root, flush=True)


if __name__ == '__main__':
    main()
