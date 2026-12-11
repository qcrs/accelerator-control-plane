import json
from pathlib import Path
import tempfile
import contextlib
import io
import sys
import tarfile
import unittest
from unittest.mock import patch

import lifecycle
from build_workloads import runtime_fingerprint, ensure_import, image_matches
from configure import apply_registry
from package import allowed
import package as offline_package


class LifecycleTests(unittest.TestCase):
    def test_offline_reinstall_package_excludes_machine_identity(self):
        for name in ('source/demo/config.local.json','source/deploy/credentials/operator.json','source/.env','source/bin/demo/observer/native.log','source/bin/demo/venv/bin/python','tools/client.key','source/docs/evidence/raw.json','installation.json'):
            with self.subTest(name=name):self.assertFalse(allowed(Path(name)))
        for name in ('source/demo/deployment.py','source/bin/demo/wheels/rich.whl','source/deploy/vm-lab/vm-config.example.json','tools/bin/k3s'):
            with self.subTest(name=name):self.assertTrue(allowed(Path(name)))

    def test_offline_archive_is_relocatable_and_contains_no_live_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'source';(source/'bin/demo').mkdir(parents=True)
            cfg=dict(namespace='test',backends={'corex':dict(image='app:base',clientImage='client:v1',computeEndpoint='old-host:123',serverLogFile='/old/log')})
            (source/'bin/demo/config.vm-local.json').write_text(json.dumps(cfg))
            (root/'build-summary.json').write_text('{}')
            (root/'targets.json').write_text('{"kind":"List","items":[]}')
            (root/'tools/bin').mkdir(parents=True)
            external=root/'outside-library';external.write_text('portable library bytes')
            (root/'tools/bin/library').symlink_to(external)
            (source/'credentials').mkdir();(source/'credentials/operator.json').write_text('private token')
            with patch.object(offline_package,'ROOT',source),patch.object(offline_package,'PLATFORM',root), \
                 patch.object(sys,'argv',['package.py','--out',str(root/'release')]),contextlib.redirect_stdout(io.StringIO()):
                offline_package.main()
            archive=root/'release/accelerator-platform-arm64-ubuntu22.04.tar.gz'
            with tarfile.open(archive) as tar:
                names=tar.getnames()
                self.assertEqual(len(names),len(set(names)))
                self.assertNotIn('source/credentials/operator.json',names)
                self.assertNotIn('source/bin/demo/config.vm-local.json',names)
                self.assertTrue(tar.getmember('tools/bin/library').isfile())
                self.assertEqual(tar.extractfile('tools/bin/library').read(),b'portable library bytes')
                template=json.load(tar.extractfile('source/demo/config.vm-local.template.json'))
                self.assertNotIn('computeEndpoint',template['backends']['corex'])
                self.assertNotIn('serverLogFile',template['backends']['corex'])
                checks=tar.extractfile('SHA256SUMS').read().decode()
                for line in checks.splitlines():
                    digest,name=line.split('  ',1)
                    import hashlib
                    self.assertEqual(hashlib.sha256(tar.extractfile(name).read()).hexdigest(),digest)

    def test_reconfigure_does_not_change_bound_endpoint_address(self):
        actual={'metadata':{'name':'e'},'spec':{'address':'old:1'}}
        registry={'items':[{'kind':'AcceleratorEndpoint','metadata':{'name':'e'},'spec':{'address':'new:2'}}]}
        reads=[json.dumps({'items':[actual]}),json.dumps({'items':[{'metadata':{'name':'live'},'spec':{'targets':[{'endpointName':'e'}]},'status':{'phase':'Bound'}}]})]
        from unittest.mock import Mock
        kube=Mock(side_effect=reads)
        with self.assertRaisesRegex(ValueError,'active Leases'):apply_registry(registry,{'items':[]},kube)
        self.assertEqual(kube.call_count,2)

    def test_unknown_workload_or_releasing_lease_blocks_uninstall(self):
        rows=[dict(kind=kind,metadata={'name':str(i)},status={'phase':phase}) for i,(kind,phase) in enumerate([
            ('AcceleratorWorkload','Succeeded'),('AcceleratorWorkload','Running'),('AcceleratorWorkload','Unknown'),
            ('AcceleratorLease','Released'),('AcceleratorLease','Releasing')])]
        self.assertEqual([r['name'] for r in lifecycle.active_resources(rows)],['1','2','4'])

    def test_dry_run_never_changes_resources_or_services(self):
        with patch.object(lifecycle,'targets',return_value=['e']),patch.object(lifecycle,'busy',return_value=[]), \
             patch.object(lifecycle,'kube') as kube,patch.object(lifecycle,'verify_units') as owned,patch.object(lifecycle.subprocess,'run') as services:
            self.assertEqual(lifecycle.main(['uninstall','--dry-run']),0)
        kube.assert_not_called();owned.assert_not_called();services.assert_not_called()

    def test_drain_cordons_pool_and_keeps_running_endpoint_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'targets.json.active').write_text(json.dumps({'items':[{'kind':'AcceleratorPool','metadata':{'name':'pool'}}]}))
            with patch.object(lifecycle,'PLATFORM',root),patch.object(lifecycle,'targets',return_value=['e']), \
                 patch.object(lifecycle,'busy',side_effect=[[],[{'name':'running'}]]),patch.object(lifecycle,'kube') as kube, \
                 patch.object(lifecycle.subprocess,'run') as services:
                with self.assertRaisesRegex(RuntimeError,'active work and services retained'):
                    lifecycle.main(['drain','--execute','--timeout','0'])
            self.assertEqual(kube.call_args.args[:3],('patch','acceleratorpool','pool'))
            services.assert_not_called()

    def test_runtime_content_identity_changes_only_with_runtime_inputs(self):
        args=['corex','abi','base-sha','client-sha',{'image':'binary-sha'},'COPY bin/ /opt/demo/bin/']
        baseline=runtime_fingerprint(*args)
        self.assertEqual(baseline,runtime_fingerprint(*args))
        for i,value in [(1,'other-abi'),(2,'other-base'),(3,'other-client'),(4,{'image':'new-binary'}),(5,'changed definition')]:
            changed=list(args);changed[i]=value
            self.assertNotEqual(baseline,runtime_fingerprint(*changed))

    def test_containerd_match_does_not_save_or_import_again(self):
        import build_workloads
        from types import SimpleNamespace
        with patch.object(build_workloads,'command',return_value=SimpleNamespace(stdout=json.dumps({'status':{'id':'sha256:same'}}))), \
             patch.object(build_workloads.subprocess,'Popen') as save:
            self.assertEqual(ensure_import({'image':'app:content','imageID':'sha256:same'},Path('/unused')),'Reused')
        save.assert_not_called()

    def test_docker_import_normalization_requires_identical_layers_and_runtime_config(self):
        runtime=dict(imageID='docker-config-id',executionIdentity=dict(architecture='arm64',os='linux',layers=['layer-sha'],config={'Cmd':['/app'],'User':'65532'}))
        actual=dict(status={'id':'normalized-config-id'},info={'imageSpec':dict(architecture='arm64',os='linux',rootfs={'diff_ids':['layer-sha']},config={'Cmd':['/app'],'User':'65532'})})
        self.assertTrue(image_matches(runtime,actual))
        actual['info']['imageSpec']['rootfs']['diff_ids']=['other-layer']
        self.assertFalse(image_matches(runtime,actual))
        actual['info']['imageSpec']['rootfs']['diff_ids']=['layer-sha']
        actual['info']['imageSpec']['config']['Cmd']=['/different-app']
        self.assertFalse(image_matches(runtime,actual))


if __name__=='__main__':unittest.main()
