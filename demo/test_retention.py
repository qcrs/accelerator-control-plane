"""Retention correctness with owned fixtures, never production acceptance data."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

from . import retention
from .verification import write


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)/'results';self.root.mkdir()
        self.system=SimpleNamespace(config={'results':str(self.root),'systemNamespace':'system','backends':{}},namespace='demo',workspace=Path(self.temp.name))
        self.snap={'workloads':[],'objects':[],'claims':[]}

    def tearDown(self):self.temp.cleanup()

    def run_folder(self,name,backend='corex',finished=1,complete=True,group=None):
        folder=self.root/name;folder.mkdir()
        write(folder/'request.json',dict(runId=name,backend=backend,experiment='image',mode='managed',demoManaged=True,scenario=group,namespace='demo'))
        if complete:
            write(folder/'summary.json',dict(result='PASS',finishedAt=finished,verification='PASS'))
            write(folder/'completed.json',{'readyForCleanup':True})
        return folder

    def clean(self,execute=True):
        with patch.object(retention,'snapshot',return_value=self.snap),patch.object(retention,'remove_resources'),patch.object(retention,'clean_images',return_value=[]):
            return retention.clean(self.system,execute)

    def test_only_one_latest_per_backend_while_all_active_runs_survive(self):
        self.run_folder('demo-old-corex',finished=1);self.run_folder('demo-latest-corex',finished=3)
        self.run_folder('demo-old-mlu','mlu',1);self.run_folder('demo-latest-mlu','mlu',4)
        self.run_folder('demo-active-corex',complete=False)
        result=self.clean()
        self.assertEqual(set(result['removed']),{'demo-old-corex','demo-old-mlu'})
        self.assertEqual(result['latest'],{'mlu':'demo-latest-mlu','corex':'demo-latest-corex'})
        self.assertEqual(result['active'],['demo-active-corex'])
        self.assertTrue((self.root/'demo-active-corex').is_dir())

    def test_dry_run_is_reviewable_and_does_not_delete_directories(self):
        self.run_folder('demo-old');self.run_folder('demo-new',finished=2)
        result=self.clean(False)
        self.assertEqual(result['delete'],['demo-old']);self.assertTrue((self.root/'demo-old').exists())
        self.assertFalse((self.root/'latest-index.json').exists())

    def test_missing_export_is_retained_even_if_workload_has_exited(self):
        folder=self.run_folder('demo-unexported');(folder/'platform').mkdir()
        write(folder/'platform/submitted.json',{'metadata':{'name':folder.name,'uid':'owned','namespace':'demo'}})
        self.run_folder('demo-new',finished=2)
        result=self.clean()
        self.assertIn(folder.name,result['active']);self.assertTrue(folder.exists())
        self.assertTrue(any('Export incomplete' in r['reason'] for r in result['retained']))

    def test_failed_worker_without_application_output_can_finish_diagnostic_export(self):
        folder=self.run_folder('demo-failed');(folder/'platform').mkdir();(folder/'execution').mkdir()
        write(folder/'platform/submitted.json',{'metadata':{'name':folder.name,'uid':'owned','namespace':'demo'}})
        write(folder/'execution/export.json',dict(completed=True,files=[],collectorUID='actual-collector'))
        self.run_folder('demo-new',finished=2)
        self.assertIn(folder.name,self.clean()['removed'])

    def test_uid_replacement_and_live_lease_are_not_deleted(self):
        folder=self.run_folder('demo-old');(folder/'platform').mkdir()
        write(folder/'platform/submitted.json',{'metadata':{'uid':'old','namespace':'demo'}})
        self.snap['workloads']=[{'metadata':{'name':folder.name,'uid':'new'},'status':{'phase':'Succeeded'}}]
        self.run_folder('demo-new',finished=2)
        self.assertIn(folder.name,self.clean()['active'])
        self.snap['workloads']=[]
        self.snap['objects']=[{'kind':'AcceleratorLease','metadata':{'name':'lease'},'spec':{'owner':{'uid':'old'}},'status':{'phase':'Releasing'}}]
        self.assertIn(folder.name,self.clean()['active'])

    def test_other_namespace_result_is_preserved_when_its_api_objects_are_outside_snapshot(self):
        folder=self.run_folder('demo-foreign')
        request=json.loads((folder/'request.json').read_text());request['namespace']='another-namespace';write(folder/'request.json',request)
        self.snap['namespace']='demo';self.run_folder('demo-new',finished=2)
        self.assertIn(folder.name,self.clean()['active']);self.assertTrue(folder.is_dir())

    def test_active_scene_keeps_early_completed_members_as_one_group(self):
        scene=self.root/'scene-test';scene.mkdir()
        write(scene/'scenario.json',{'process':retention.process_identity()})
        self.run_folder('demo-a',finished=1,group=scene.name)
        self.run_folder('demo-b',complete=False,group=scene.name)
        self.run_folder('demo-new-independent',finished=2)
        result=self.clean()
        self.assertIn('demo-a',result['active']);self.assertTrue((self.root/'demo-a').exists())

    def test_preflight_scene_failure_keeps_only_latest_diagnostics(self):
        import os
        for name,at in [('scene-old',1),('scene-new',2)]:
            scene=self.root/name;scene.mkdir()
            write(scene/'scenario.json',dict(demoManaged=True,backend='corex',members={}))
            write(scene/'completed.json',dict(readyForCleanup=True));os.utime(scene,(at,at))
        self.clean()
        self.assertFalse((self.root/'scene-old').exists());self.assertTrue((self.root/'scene-new').exists())
        self.run_folder('demo-recovered',finished=3)
        self.clean();self.assertFalse((self.root/'scene-new').exists())

    def test_completed_scene_members_remain_together(self):
        self.run_folder('demo-a',finished=1,group='scene-test')
        self.run_folder('demo-b',finished=3,group='scene-test')
        self.run_folder('demo-c','mlu',2,group='scene-test')
        result=self.clean()
        self.assertFalse(result['removed'])
        self.assertEqual(json.loads((self.root/'latest-index.json').read_text())['scenarios'],['scene-test'])

    def test_archiving_scene_preserves_all_members_and_removes_owned_resources(self):
        self.run_folder('demo-a',group='scene-test');self.run_folder('demo-b',finished=2,group='scene-test')
        scene=self.root/'scene-test';scene.mkdir()
        write(scene/'scenario.json',dict(demoManaged=True,members={'A':'demo-a','B':'demo-b'}))
        write(scene/'completed.json',dict(readyForCleanup=True))
        destination=Path(self.temp.name)/'archives'
        with patch.object(retention,'snapshot',return_value=self.snap),patch.object(retention,'remove_resources') as remove:
            result=retention.archive(self.system,['scene-test'],destination)
        self.assertEqual({r['runId'] for r in result},{'scene-test','demo-a','demo-b'})
        self.assertEqual(remove.call_count,2)
        self.assertFalse((self.root/'demo-a').exists())
        self.assertTrue((destination/'scene-test/scenario.json').is_file())

    def test_general_business_unknown_and_archived_data_are_outside_gc(self):
        self.run_folder('demo-old');self.run_folder('demo-new',finished=2)
        unknown=self.root/'someone-else';unknown.mkdir();write(unknown/'request.json',{'experiment':'custom'})
        archived=self.run_folder('demo-formal');write(archived/'archive.json',{'archived':True})
        custom=self.root/'demo-user-job';custom.mkdir();write(custom/'custom-workload.json',{'kind':'AcceleratorWorkload'})
        self.clean()
        self.assertTrue(unknown.exists());self.assertTrue(archived.exists());self.assertTrue(custom.exists())

    def test_api_unavailable_does_not_destroy_managed_outputs(self):
        self.run_folder('demo-old');self.run_folder('demo-new',finished=2)
        with patch.object(retention,'snapshot',side_effect=RuntimeError('API unavailable')),patch.object(retention,'remove_resources') as remove:
            result=retention.clean(self.system,True)
        self.assertTrue((self.root/'demo-old').exists());remove.assert_not_called();self.assertTrue(result['errors'])

    def test_external_symlink_is_not_followed_by_cleanup(self):
        elsewhere=Path(self.temp.name)/'external';elsewhere.mkdir()
        (self.root/'demo-external').symlink_to(elsewhere)
        self.run_folder('demo-old');self.run_folder('demo-new',finished=2)
        self.clean();self.assertTrue(elsewhere.exists());self.assertTrue((self.root/'demo-external').is_symlink())

    def test_cleanup_failure_retains_evidence_for_retry(self):
        old=self.run_folder('demo-old');self.run_folder('demo-new',finished=2)
        with patch.object(retention,'snapshot',return_value=self.snap),patch.object(retention,'remove_resources',side_effect=RuntimeError('finalizer pending')),patch.object(retention,'clean_images',return_value=[]):
            result=retention.clean(self.system,True)
        self.assertTrue(old.exists());self.assertTrue(result['errors'])


if __name__=='__main__':unittest.main()
