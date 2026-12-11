"""Source compilation must succeed before any existing executable is submitted."""
import unittest
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from types import SimpleNamespace

import run_source


class SourceTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.config=self.root/'config.json'
        self.value={'namespace':'test','workspaceRoot':str(self.root),'results':'results','backends':{'corex':{'image':'old:app','clientImage':'client:v1','endpointName':'corex-a'}}}
        self.config.write_text(json.dumps(self.value))
        self.clean_patch=patch('demo.retention.clean',return_value={});self.clean_patch.start()
        self.nodes_patch=patch.object(run_source.System,'get',return_value={'items':[{'metadata':{'name':'client'},'status':{'conditions':[{'type':'Ready','status':'True'}]}}]});self.nodes_patch.start()

    def tearDown(self):self.nodes_patch.stop();self.clean_patch.stop();self.temp.cleanup()

    def test_failed_compilation_never_submits_an_old_image(self):
        with patch.object(run_source, 'record'), \
             patch.object(run_source, 'EVIDENCE', self.root/'evidence'), \
             patch.object(run_source, 'preflight', return_value={'lease':'Not acquired','selectedTarget':{'id':'e'}}), \
             patch.object(run_source, 'build_workloads', side_effect=RuntimeError('compiler failed')), \
             patch.object(run_source, 'run_cli') as submit:
            with self.assertRaisesRegex(RuntimeError, 'compiler failed'):
                run_source.main(['image', '--backend', 'corex', '--config',str(self.config)])
            submit.assert_not_called()

    def test_preflight_precedes_compilation_and_configuration_isolated(self):
        order=[]
        def inspect(*args):order.append('preflight');return {'lease':'Not acquired','selectedTarget':{'id':'e'}}
        def compile_(args):
            order.append('compile')
            snapshot=Path(args[args.index('--config')+1])
            value=json.loads(snapshot.read_text())
            value['backends']['corex'].update(image='new:immutable',applicationHashes={'image':'sha-new'},sourceBuildEvidence=str(snapshot.parent/'corex'))
            snapshot.write_text(json.dumps(value))
        def submit(args):
            order.append('submit')
            value=json.loads(Path(args[args.index('--config')+1]).read_text())
            self.assertEqual(value['backends']['corex']['image'],'new:immutable')
            self.assertFalse(value['sourceBuildEnabled'])
            return 0
        with patch.object(run_source,'EVIDENCE',self.root/'evidence'),patch.object(run_source,'record'), \
             patch.object(run_source,'preflight',side_effect=inspect),patch.object(run_source,'build_workloads',side_effect=compile_),patch.object(run_source,'run_cli',side_effect=submit):
            self.assertEqual(run_source.main(['image','--backend','corex','--config',str(self.config)]),0)
        self.assertEqual(order,['preflight','compile','submit'])
        self.assertEqual(json.loads(self.config.read_text()),self.value)

    def test_unavailable_target_does_not_compile_or_submit(self):
        with patch.object(run_source,'EVIDENCE',self.root/'evidence'),patch.object(run_source,'preflight',side_effect=ValueError('unavailable')), \
             patch.object(run_source,'build_workloads') as build,patch.object(run_source,'run_cli') as submit:
            with self.assertRaisesRegex(ValueError,'unavailable'):
                run_source.main(['image','--backend','corex','--config',str(self.config)])
        build.assert_not_called();submit.assert_not_called()

    def test_client_disk_pressure_stops_before_compilation_and_submission(self):
        nodes={'items':[{'metadata':{'name':'client'},'status':{'conditions':[{'type':'Ready','status':'True'},{'type':'DiskPressure','status':'True'}]}}]}
        with patch.object(run_source.System,'get',return_value=nodes),patch.object(run_source,'build_workloads') as build,patch.object(run_source,'run_cli') as submit:
            with self.assertRaisesRegex(ValueError,'resource pressure'):
                run_source.main(['image','--backend','corex','--config',str(self.config)])
        build.assert_not_called();submit.assert_not_called()

    def test_standalone_selects_healthy_idle_target_without_platform_access(self):
        targets=[dict(id=name,backend='corex',computeEndpoint=name+':1',observationURL='http://'+name) for name in ('busy','free')]
        system=SimpleNamespace(config={'backends':{'corex':{'targets':targets}}})
        args=SimpleNamespace(mode='standalone',endpoint=None,observer_url=None,wait_for_target=False)
        def observe(url):
            return {'data':dict(driver='corex-remote',healthy=True,cleanupErrors=0,capacity=1,activeSessions=1 if url.endswith('busy') else 0)}
        with patch.object(run_source,'observe',side_effect=observe):
            plan=run_source.preflight(system,args,'corex')
        self.assertEqual(plan['selectedTarget']['id'],'free')
        self.assertIn('Not acquired',plan['lease'])

    def test_prebuilt_api_probe_cannot_be_presented_as_source_compilation(self):
        with patch.object(run_source, 'build_workloads') as build, \
             patch.object(run_source, 'run_cli') as submit:
            with self.assertRaisesRegex(SystemExit, 'API probes'):
                run_source.main(['api', '--backend', 'mlu'])
            build.assert_not_called()
            submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
