"""Offline regression checks: ABI changes must not trigger pip or network."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import runtime_manager as manager


class RuntimeReuseTest(unittest.TestCase):
    def test_portable_only_never_discovers_codex_workbuddy_or_path_python(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);portable=root/'.runtime/python312/python.exe'
            portable.parent.mkdir(parents=True);portable.touch()
            config={'selected':{'python':sys.executable,'python_tag':'3.13'}}
            with patch.dict(os.environ,{'SBE_PORTABLE_ONLY':'1','SBE_PYTHON':sys.executable}):
                result=list(manager.interpreter_paths(root,config))
            self.assertEqual(result,[portable.resolve()])

    def test_direct_same_python_keeps_resolver_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);good=root/'registered';good.mkdir()
            local=root/('.runtime/cpu-py'+'%d%d'%sys.version_info[:2]);local.mkdir(parents=True)
            runtime={'python':sys.executable,'python_tag':'%d.%d'%sys.version_info[:2],
                     'paths':[str(good)],'versions':{},'profile':'layered'}
            before=sys.path.copy()
            try:
                with patch.dict(os.environ,clear=False),patch.object(manager,'skill_root',return_value=root), \
                     patch.object(manager,'resolve_runtime',return_value=runtime),patch.object(manager,'save_runtime'):
                    os.environ.pop('SBE_RUNTIME_CHILD',None)
                    manager.entrypoint();manager.activate_paths()
                    self.assertEqual(sys.path[0],str(good))
                    self.assertNotIn(str(local),sys.path)
            finally:sys.path[:]=before

    def test_child_keeps_validated_paths_instead_of_reselecting_partial_local(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);local=root/'.runtime/cpu-py312';local.mkdir(parents=True)
            good=root/'registered';good.mkdir()
            before=sys.path.copy()
            try:
                with patch.object(manager,'skill_root',return_value=root), patch.dict(os.environ,{
                    'SBE_RUNTIME_CHILD':'1','SBE_RUNTIME_TAG':'%d.%d'%sys.version_info[:2],
                    'SBE_RUNTIME_PATHS':json.dumps([str(good)])}):
                    manager.activate_paths()
                    self.assertEqual(sys.path[0],str(good))
                    self.assertNotIn(str(local),sys.path)
            finally:sys.path[:]=before

    def test_313_caller_reuses_registered_312_without_installer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root/'.runtime').mkdir()
            deps = root/'.runtime/cpu-py312'; (deps/'timm').mkdir(parents=True)
            python312 = root/'python312.exe'; python312.touch()
            python313 = root/'python313.exe'; python313.touch()
            config = {'python_tag':'3.12', 'paths':[str(deps)], 'versions':{'python':str(python312)}}
            (root/'.runtime/runtime.json').write_text(json.dumps(config), encoding='utf-8')
            def probe(paths, python=None, profile='layered'):
                self.assertEqual(Path(python), python312)
                self.assertEqual(paths, [str(deps.resolve())])
                return subprocess.CompletedProcess([], 0, json.dumps({'python':str(python312),'python_tag':'3.12'}), '')
            with patch.object(manager, 'interpreter_paths', return_value=iter([python312,python313])), \
                 patch.object(manager, 'python_tag', side_effect=lambda p: '3.12' if p==python312 else '3.13'), \
                 patch.object(manager, 'probe', side_effect=probe), \
                 patch.object(manager, 'pip_runner', side_effect=AssertionError('pip must not be called')), \
                 patch('urllib.request.urlopen', side_effect=AssertionError('network must not be called')):
                runtime, installed = manager.install_runtime(root)
            self.assertFalse(installed)
            self.assertEqual(runtime['python_tag'], '3.12')
            self.assertEqual(manager.read_config(root)['selected']['python'], str(python312))

    def test_local_dependency_copy_beats_stale_absolute_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); local=root/'.runtime/cpu-py312';local.mkdir(parents=True)
            stale=root/'other-host/cpu-py312';stale.mkdir(parents=True)
            cfg={'python_tag':'3.12','paths':[str(stale)]}
            result=list(manager.dependency_sets(root,cfg,'3.12'))
            self.assertEqual(result[0],[str(local.resolve())])
            self.assertNotIn(str(local), str(list(manager.dependency_sets(root,cfg,'3.13'))))

    def test_registry_preserves_both_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            one={'python':'python312','python_tag':'3.12','paths':['deps312'],'versions':{},'profile':'layered'}
            two={'python':'python313','python_tag':'3.13','paths':['deps313'],'versions':{},'profile':'layered'}
            manager.save_runtime(root,one);manager.save_runtime(root,two)
            self.assertEqual({r['python_tag'] for r in manager.read_config(root)['runtimes']},{'3.12','3.13'})

    def test_parallel_initializers_are_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with manager.install_lock(root):
                with self.assertRaises(ValueError):
                    with manager.install_lock(root):pass
            self.assertFalse((root/'.runtime/install.lock').exists())

    def test_exec_preserves_downstream_run_flag(self):
        with patch.object(manager,'skill_root',return_value=Path('skill')), \
             patch.object(manager,'bundle_check',return_value={'checkpoint_sha256':'x'}), \
             patch.object(manager,'resolve_runtime',return_value={'python':'python312'}), \
             patch.object(manager,'save_runtime'), patch.object(manager,'execute',return_value=0) as execute, \
             patch.object(sys,'argv',['bootstrap.py','exec','layers.py','render','x.png','--run','run','--revision','v1']):
            manager.main()
            self.assertEqual(execute.call_args.args[2],['layers.py','render','x.png','--run','run','--revision','v1'])

    def test_fresh_install_uses_mirror_wheels_and_shared_cache_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);python=root/'python312.exe';python.touch()
            checked=subprocess.CompletedProcess([],0,json.dumps({'python_tag':'3.12'}),'')
            with patch.object(manager,'resolve_runtime',return_value=None), \
                 patch.object(manager,'interpreter_paths',return_value=iter([python])), \
                 patch.object(manager,'python_tag',return_value='3.12'), \
                 patch.object(manager,'pip_runner',return_value=[str(python),'-m','pip']), \
                 patch.object(manager,'probe',return_value=checked), \
                 patch.object(manager.subprocess,'run') as run:
                _,installed=manager.install_runtime(root)
            self.assertTrue(installed)
            command=run.call_args.args[0];env=run.call_args.kwargs['env']
            self.assertEqual(command[command.index('--index-url')+1],manager.INDEX)
            self.assertIn('--only-binary=:all:',command)
            self.assertNotIn('--no-cache-dir',command)
            self.assertEqual(env['PIP_EXTRA_INDEX_URL'],'')
            self.assertEqual(env['PIP_FIND_LINKS'],'')
            self.assertEqual(env['PIP_CACHE_DIR'],str(root/'.runtime/pip-cache'))
            self.assertFalse(any('git'==part or 'download.pytorch.org' in part for part in command))


if __name__=='__main__':unittest.main()
