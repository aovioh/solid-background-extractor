"""Prompt-cache equivalence and fail-closed QA without loading model weights."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import os

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from bootstrap import activate_paths
activate_paths()
import numpy as np
import layers
from PIL import Image


class SegmentationCacheTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.run=Path(self.temp.name)
        self.rgb=np.zeros((32,40,3),np.uint8)
        self.rgb[7:21,8:22]=170
        self.plan={'source_sha256':'a'*64,'background':{'rgb':[0,0,0],'known_points':[[1,1]]},
                   'regions':[{'id':'subject','kind':'opaque_subject','selector':{
                       'backend':'mobilesam','fill_holes':True,'expected_instances':1,
                       'targets':[{'box':[5,4,25,24],'positive':[[12,12]],'negative':[]}]}}]}
        self.manifest={'checkpoint_sha256':'b'*64}
        self.calls=[]
        self.stack=[]
        for name,value in [('skill_root',lambda:self.run),('bundle_check',lambda root:self.manifest)]:
            item=patch.object(layers,name,value);item.start();self.stack.append(item)

    def tearDown(self):
        for item in reversed(self.stack):item.stop()
        self.temp.cleanup()

    def prediction(self,region,target):
        masks=np.zeros((3,*self.rgb.shape[:2]),bool)
        x,y=map(int,target['positive'][0])
        masks[0,y-4:y+5,x-4:x+5]=True
        masks[1,y-6:y+7,x-6:x+7]=True
        masks[2,:,:]=True
        return masks,np.array([.8,.9,.95],np.float32)

    def infer(self,rgb,plan,run,root,manifest,pending):
        self.calls.append([(r['id'],i) for r,i,*_ in pending])
        result={}
        for region,index,target,context,path in pending:
            masks,scores=self.prediction(region,target)
            layers.save_sam_prediction(path,context,masks,scores)
            result[(region['id'],index)]=(masks,scores)
        return result

    def process(self,plan=None):
        with patch.object(layers,'infer_mobile_targets',side_effect=self.infer):
            return layers.mobile_regions(self.rgb,plan or self.plan,self.run)

    def test_full_hit_has_exact_masks_reports_and_no_model_or_dependency_load(self):
        first,first_reports=self.process()
        with (patch.object(layers,'infer_mobile_targets',side_effect=AssertionError('model loaded')),
             patch('bootstrap.dependencies',side_effect=AssertionError('binary packages imported')),
             patch.object(layers,'inference_slot',side_effect=AssertionError('inference lock acquired'))):
            second,second_reports=layers.mobile_regions(self.rgb,self.plan,self.run)
        np.testing.assert_array_equal(first['subject'],second['subject'])
        self.assertEqual(first_reports,second_reports)
        self.assertEqual(first_reports['subject']['targets'][0]['selected']['index'],1)
        self.assertEqual(first_reports['subject']['raw_area'],169)

    def test_influencing_input_changes_invalidate_but_edge_tuning_does_not(self):
        self.process()
        unchanged=deepcopy(self.plan);unchanged['regions'][0]['edge']={'width':7,'outward':2}
        with patch.object(layers,'infer_mobile_targets',side_effect=AssertionError('unneeded inference')):
            layers.mobile_regions(self.rgb,unchanged,self.run)
        variants=[]
        for change in ('source','background','background_point','target_point','target_box','selector','algorithm','checkpoint'):
            current=deepcopy(self.plan)
            if change=='source':current['source_sha256']='c'*64
            elif change=='background':current['background']['rgb']=[1,0,0]
            elif change=='background_point':current['background']['known_points']=[[2,1]]
            elif change=='target_point':current['regions'][0]['selector']['targets'][0]['positive']=[[13,12]]
            elif change=='target_box':current['regions'][0]['selector']['targets'][0]['box']=[4,4,25,24]
            elif change=='selector':current['regions'][0]['selector']['fill_holes']=False
            variants.append((change,current))
        for change,current in variants:
            with self.subTest(change=change):
                before=len(self.calls)
                if change=='algorithm':
                    with patch.object(layers,'SAM_CACHE_ALGORITHM','next-version'):self.process(current)
                elif change=='checkpoint':
                    with patch.dict(self.manifest,checkpoint_sha256='d'*64):self.process(current)
                else:self.process(current)
                self.assertEqual(len(self.calls),before+1)

    def test_mixed_revision_infers_only_changed_target(self):
        extra=deepcopy(self.plan['regions'][0]);extra['id']='other'
        extra['selector']['targets']=[{'box':[23,5,39,26],'positive':[[31,14]],'negative':[]}]
        self.plan['regions'].append(extra)
        self.process()
        revised=deepcopy(self.plan);revised['regions'][1]['selector']['targets'][0]['positive']=[[32,14]]
        self.process(revised)
        self.assertEqual(self.calls,[ [('subject',0),('other',0)], [('other',0)] ])

    def test_corrupt_prediction_data_is_recomputed(self):
        self.process()
        path=next((self.run/'sam_cache').glob('*.npz'))
        for corruption in ('not_npz','bad_zip','wrong_shape','changed_mask','nan_score','wrong_metadata'):
            with self.subTest(corruption=corruption):
                with np.load(path,allow_pickle=False) as state:values={key:state[key].copy() for key in state.files}
                if corruption=='not_npz':path.write_bytes(b'not an array')
                elif corruption=='bad_zip':path.write_bytes(b'PK\x03\x04broken zip')
                else:
                    if corruption=='wrong_shape':values['masks']=values['masks'][:,:-1,:]
                    elif corruption=='changed_mask':values['masks'][0,1,1]=True
                    elif corruption=='nan_score':values['scores'][0]=np.nan
                    else:values['metadata']=np.array('{}')
                    np.savez_compressed(path,**values)
                before=len(self.calls);self.process();self.assertEqual(len(self.calls),before+1)

    def test_invalid_candidate_does_not_become_cached_success(self):
        self.plan['regions'][0]['selector']['targets'][0]['negative']=[[12,12]]
        first,first_reports=self.process()
        self.assertFalse(first)
        self.assertIn('error',first_reports['subject'])
        with patch.object(layers,'infer_mobile_targets',side_effect=AssertionError('unexpected inference')):
            second,second_reports=layers.mobile_regions(self.rgb,self.plan,self.run)
        self.assertFalse(second);self.assertEqual(first_reports,second_reports)

    def test_cached_duplicate_instances_still_fail(self):
        selector=self.plan['regions'][0]['selector'];selector['expected_instances']=2
        selector['targets'].append(deepcopy(selector['targets'][0]))
        first,first_reports=self.process()
        self.assertFalse(first);self.assertIn('duplicates',first_reports['subject']['error'])
        with patch.object(layers,'infer_mobile_targets',side_effect=AssertionError('unexpected inference')):
            second,second_reports=layers.mobile_regions(self.rgb,self.plan,self.run)
        self.assertFalse(second);self.assertEqual(first_reports,second_reports)

    def test_ct_refinement_is_reapplied_and_identical_on_hits(self):
        selector=self.plan['regions'][0]['selector'];selector['refine_outline']='contrast_component'
        selector['contrast_threshold']=30
        first,reports=self.process()
        with patch.object(layers,'infer_mobile_targets',side_effect=AssertionError('unexpected inference')):
            second,cached_reports=layers.mobile_regions(self.rgb,self.plan,self.run)
        np.testing.assert_array_equal(first['subject'],second['subject'])
        self.assertEqual(reports,cached_reports)
        self.assertEqual(int(first['subject'].sum()),193)

    def test_layer_cache_tracks_resolved_masks_and_background_topology_context(self):
        region=self.plan['regions'][0]
        prior=np.zeros(self.rgb.shape[:2],bool);prior[7:20,7:20]=True
        selected={'subject':prior}
        original=layers.layer_cache_key(region,self.plan,selected,'','local-v1')
        self.assertEqual(original,layers.layer_cache_key(deepcopy(region),deepcopy(self.plan),{'subject':prior.copy()},'','local-v1'))
        changed=prior.copy();changed[20,20]=True
        self.assertNotEqual(original,layers.layer_cache_key(region,self.plan,{'subject':changed},'','local-v1'))
        changed_plan=deepcopy(self.plan);changed_plan['background']['known_points']=[[2,2]]
        self.assertNotEqual(original,layers.layer_cache_key(region,changed_plan,selected,'','local-v1'))
        changed_plan=deepcopy(self.plan);changed_plan['background']['tolerance']=7
        self.assertNotEqual(original,layers.layer_cache_key(region,changed_plan,selected,'','local-v1'))
        self.assertNotEqual(original,layers.layer_cache_key(region,self.plan,selected,'changed-parent','local-v1'))

    def test_short_cache_names_preserve_full_provenance_validation(self):
        region=self.plan['regions'][0];target=region['selector']['targets'][0]
        context=layers.sam_cache_context(self.plan,self.manifest,region,target,0,self.rgb.shape[:2])
        cache=self.run/'sam_cache';path=layers.sam_cache_path(cache,context)
        self.assertEqual(len(path.name),28)
        masks,scores=self.prediction(region,target)
        layers.save_sam_prediction(path,context,masks,scores)
        altered=deepcopy(context);altered['source_sha256']='f'*64
        self.assertIsNone(layers.load_sam_prediction(path,altered,self.rgb.shape[:2]))
        loaded=layers.load_sam_prediction(path,context,self.rgb.shape[:2])
        np.testing.assert_array_equal(loaded[0],masks)
        self.assertFalse(list(cache.glob('*.p*.npz')))

    def test_layer_diagnostics_are_exact_and_reused_without_png_reencoding(self):
        layer=self.run/'layer';layer.mkdir();first=self.run/'first';first.mkdir()
        second=self.run/'second';second.mkdir()
        mask=np.zeros((24,32),bool);mask[5:20,6:25]=True
        core=np.zeros_like(mask);core[8:17,9:22]=True
        support=layers.nd.binary_dilation(mask,iterations=2);exterior=~support
        rgba=np.zeros((*mask.shape,4),np.uint8);rgba[mask]=[100,170,220,255]
        Image.fromarray(rgba).save(layer/'patch.png',optimize=True)
        layers.layer_evidence(layer,first,'subject',mask,core,support,exterior)
        trimap=np.zeros(mask.shape,np.uint8);trimap[support]=128;trimap[core]=255
        expected={'mask':mask.astype(np.uint8)*255,'core':core.astype(np.uint8)*255,
                  'trimap':trimap,'candidate':rgba,
                  'background_adjacency':(layers.nd.binary_dilation(exterior,iterations=2)&support).astype(np.uint8)*255}
        with patch.object(Image.Image,'save',side_effect=AssertionError('unchanged evidence encoded twice')):
            layers.layer_evidence(layer,second,'subject',mask,core,support,exterior)
        for suffix,array in expected.items():
            before=first/('subject_'+suffix+'.png');after=second/before.name
            np.testing.assert_array_equal(np.array(Image.open(after)),array)
            self.assertEqual(before.read_bytes(),after.read_bytes())
            self.assertTrue(os.path.samefile(before,after))
            self.assertFalse(before.is_symlink())
            before.unlink()
            self.assertTrue(after.exists())

    def test_layer_diagnostic_copy_fallback_preserves_bytes_and_no_overwrite(self):
        source=self.run/'evidence.png';destination=self.run/'copied.png'
        image=np.arange(15*20,dtype=np.uint8).reshape(15,20)
        Image.fromarray(image).save(source,optimize=True)
        with patch.object(layers.os,'link',side_effect=OSError('hard links unavailable')):
            layers.immutable_evidence_link(source,destination)
            with self.assertRaises(FileExistsError):layers.immutable_evidence_link(source,destination)
        self.assertFalse(os.path.samefile(source,destination))
        self.assertEqual(source.read_bytes(),destination.read_bytes())
        np.testing.assert_array_equal(np.array(Image.open(destination)),image)


if __name__=='__main__':unittest.main()
