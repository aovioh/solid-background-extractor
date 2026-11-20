"""Facade behavior and pixel parity, without downloads or model inference."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from bootstrap import activate_paths
activate_paths()
import numpy as np
from PIL import Image, ImageDraw
import extract
import layers
import workflow as flow
from workspace import prepare, cleanup


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix='sbe-workflow-')
        self.root = Path(self.scratch.name)
        self.source = self.root/'印花 sample.png'
        im = Image.new('RGB', (180, 140), (0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.rectangle((25, 25, 80, 65), fill=(244, 238, 222))
        draw.rectangle((35, 35, 70, 55), fill=(0, 0, 0))
        draw.ellipse((110, 60, 145, 100), fill=(200, 30, 40))
        im.save(self.source)
        self.run = Path(prepare(self.source)['run'])

    def tearDown(self):
        # The temporary test root is owned by this test and contains no user files.
        self.scratch.cleanup()

    def recipe(self, **extra):
        return dict(profile='flat', reason='Viewed: ivory/red flat shapes on black with real counters.', **extra)

    def test_flat_uses_same_ink_pixels_and_no_sam(self):
        recipe = self.recipe()
        with patch('layers.mobile_regions', wraps=layers.mobile_regions) as sam:
            report = flow.process(self.run, recipe, True)
        self.assertEqual(report['status'], 'needs_visual_review')
        sam.assert_not_called()
        plan = flow.read(self.run/'v1'/'plan.json')
        rgb, old_alpha, _ = extract.read_image(self.source)
        cfg = dict(extract.DEFAULTS, **plan['base'])
        expected, _ = extract.ink_cutout(rgb, old_alpha, np.array(plan['background']['rgb']), cfg['inks'], cfg)
        self.assertTrue(np.array_equal(np.array(Image.open(report['candidate'])), expected))
        self.assertFalse((self.root/'印花 sampletransparent.png').exists())

    def test_real_viewing_and_review_are_required_then_finish_cleans(self):
        with self.assertRaises(ValueError):
            flow.process(self.run, self.recipe())
        flow.process(self.run, self.recipe(), True)
        with self.assertRaises(FileNotFoundError):
            flow.finish(self.run)
        with self.assertRaises(ValueError):
            flow.review(self.run, 'pass', 'viewed', ['light'], [])
        flow.review(self.run, 'pass', 'Ivory preserved; counter transparent; red edge no black fringe.', flow.REVIEW_VIEWS, [])
        result = flow.finish(self.run)
        self.assertTrue(Path(result['output']).exists())
        self.assertTrue(result['source_unchanged'])
        self.assertFalse(self.run.exists())
        self.assertTrue(result['trimmed'])
        self.assertTrue(result['cleanup']['tmp_removed'])
        self.assertFalse((self.root/'.tmp').exists())

    def test_approved_status_and_cleanup_retry_preserve_published_result(self):
        flow.process(self.run, self.recipe(), True)
        flow.review(self.run, 'pass', 'Complete visual evidence actually checked.', flow.REVIEW_VIEWS, [])
        self.assertEqual(flow.summary(self.run, 'v1')['status'], 'approved')
        with patch('workflow.cleanup', side_effect=PermissionError('active reader')):
            result = flow.finish(self.run)
        self.assertTrue(result['publication_verified'])
        self.assertIn('cleanup_error', result)
        self.assertTrue(Path(result['output']).exists())
        self.assertTrue(self.run.exists())
        resumed = flow.finish(self.run)
        self.assertEqual(resumed['sha256'], result['sha256'])
        self.assertFalse(self.run.exists())

    def test_failed_attempt_can_be_corrected_without_blind_replan(self):
        flow.process(self.run, self.recipe(), True)
        flow.review(self.run, 'revise', 'One measured base adjustment.', flow.REVIEW_VIEWS, ['base'])
        # Simulates a solver error after the owned attempt directory was created.
        original = flow.render_basic
        def fail_after_mkdir(source, run, plan, revision):
            (run/revision).mkdir()
            raise ValueError('controlled rendering failure')
        with patch('workflow.render_basic', side_effect=fail_after_mkdir):
            with self.assertRaises(ValueError):
                flow.revise(self.run, {'base': {'noise_floor': .02}})
        result = flow.revise(self.run, {'base': {'noise_floor': .02}})
        self.assertEqual(result['revision'], 'v2-a2')
        self.assertEqual(flow.read(self.run/'v2-a2'/'plan.json')['iteration'], 1)

    def test_changed_candidate_cannot_publish(self):
        flow.process(self.run, self.recipe(), True)
        flow.review(self.run, 'pass', 'Actual complete evidence reviewed.', flow.REVIEW_VIEWS, [])
        path = self.run/'v1'/'subject.png'
        im = Image.open(path).copy()
        im.putpixel((0, 0), (123, 0, 0, 10)); im.save(path)
        with self.assertRaises(ValueError):
            flow.finish(self.run)

    def test_only_failed_settings_can_change_and_two_retry_limit(self):
        flow.process(self.run, self.recipe(), True)
        flow.review(self.run, 'revise', 'Base contains faint residual.', flow.REVIEW_VIEWS, ['base'])
        with self.assertRaises(ValueError):
            flow.revise(self.run, {'background': {'rgb': [1, 1, 1]}})
        flow.revise(self.run, {'base': {'noise_floor': .02}})
        self.assertEqual(flow.read(self.run/'v2'/'plan.json')['iteration'], 1)
        flow.review(self.run, 'revise', 'Inspect one further controlled base revision.', flow.REVIEW_VIEWS, ['base'])
        flow.revise(self.run, {'base': {'noise_floor': .018}})
        with self.assertRaises(ValueError):
            flow.review(self.run, 'revise', 'No blind further revision.', flow.REVIEW_VIEWS, ['base'])

    def test_profiles_preserve_scientific_contracts(self):
        for profile in ('subject', 'ct', 'fur'):
            recipe = {'profile': profile, 'reason': 'Viewed actual semantic subject.',
                      'regions': [{'id': 'object', 'box': [20, 20, 90, 80], 'positive': [[30,30]]}]}
            plan = flow.compile_plan(self.source, self.run, recipe)
            self.assertEqual(plan['source_sha256'], flow.digest(self.source))
            self.assertEqual(plan['regions'][0]['selector']['expected_instances'], 1)
            if profile == 'fur':
                self.assertEqual(plan['base']['method'], 'transparent')
                self.assertEqual(plan['regions'][0]['kind'], 'fur')
            if profile == 'ct':
                self.assertEqual(plan['regions'][0]['selector']['refine_outline'], 'contrast_component')
        with self.assertRaises(ValueError):
            flow.compile_plan(self.source, self.run, {'profile': 'fur', 'reason': 'Viewed', 'base': {'method': 'inks'}})
        with self.assertRaises(ValueError):
            flow.compile_plan(self.source, self.run, {'profile': 'glow', 'reason': 'Viewed',
                                                     'regions': [{'id': 'surface', 'box': [20,20,90,80]}]})
        with self.assertRaises(ValueError):
            flow.compile_plan(self.source, self.run, self.recipe(regions=[{'id': 'cut', 'kind': 'remove', 'selector': {'backend': 'all'}, 'reason': 'hole'}]))

    def test_relative_recipe_routes_to_layered_runtime_before_imports(self):
        flow.write(self.run/'recipe.json', {'profile':'fur','reason':'Viewed fur.'})
        self.assertEqual(flow.action_profile(['process','--run',str(self.run),'--recipe','recipe.json']), 'layered')
        flow.write(self.run/'recipe.json', self.recipe())
        self.assertEqual(flow.action_profile(['process','--run',str(self.run),'--recipe','recipe.json']), 'basic')

    def test_interrupted_inspect_can_resume(self):
        (self.run/'analysis').mkdir()
        brief = flow.inspect(self.run)
        self.assertTrue(Path(brief['source_view']).is_file())

    def test_partial_batch_prepare_returns_other_owned_jobs(self):
        other = self.root/'other.png'
        Image.open(self.source).save(other)
        with patch('workflow.prepare', side_effect=[PermissionError('locked'), prepare(other)]):
            result = flow.batch([self.source, other])
        self.assertEqual(len(result['jobs']), 1)
        self.assertEqual(len(result['errors']), 1)

    def test_transparent_input_requires_explicit_matte(self):
        im = Image.open(self.source).convert('RGBA')
        im.putalpha(100); im.save(self.source)
        with self.assertRaises(ValueError):
            flow.compile_plan(self.source, self.run, self.recipe())

    def test_batch_preflight_rejects_collisions_before_creating_runs(self):
        alternate = self.source.with_suffix('.jpg')
        Image.open(self.source).convert('RGB').save(alternate)
        before = set((self.root/'.tmp').iterdir())
        with self.assertRaises(ValueError):
            flow.batch([self.source, alternate])
        self.assertEqual(set((self.root/'.tmp').iterdir()), before)
        result = flow.batch([self.source, self.source])
        self.assertEqual(len(result['jobs']), 1)
        self.assertEqual(result['dispatch'], 'parallel_now')

    def test_source_change_blocks_run_reuse(self):
        Image.new('RGB', (180, 140), 'white').save(self.source)
        with self.assertRaises(ValueError):
            flow.inspect(self.run)
        source, run, _ = flow.owned(self.run, require_unchanged=False)
        cleanup(source, run)
        self.assertFalse(run.exists())


if __name__ == '__main__':
    unittest.main()
