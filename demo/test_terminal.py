"""Software fixtures for the shared console, identity and responsiveness."""
import io
import threading
import time
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock,patch
from rich.console import Console
from .cli import parser
from .system import server_inventory
from .terminal import TerminalApp,Reader,stage_event
from .ui import snapshot

class TerminalTests(unittest.TestCase):
    def app(self,role='client',width=80):
        args=parser().parse_args(['interactive']);system=Mock();system.namespace='demo';system.context=None
        system.config={'backends':{'corex':{},'mlu':{}},'systemNamespace':'system','results':'/tmp/unused-terminal-test'}
        return TerminalApp(system,args,role,Console(file=io.StringIO(),width=width,height=24))

    def test_five_pages_and_one_enter_to_start(self):
        app=self.app();app.key('right');self.assertEqual(app.backends[app.device],'mlu')
        app.key('down');self.assertEqual(app.task,1)
        with patch.object(app,'submit') as submit:app.key('enter');submit.assert_called_once()
        self.assertEqual(app.page,'home');app.key('2');self.assertEqual(app.page,'jobs')
        app.key('3');self.assertEqual(app.page,'logs');app.key('4');self.assertEqual(app.page,'resources')
        app.key('5');self.assertEqual(app.page,'results');app.key('escape');self.assertEqual(app.page,'home')

    def test_read_only_monitor_cannot_submit(self):
        app=self.app('monitor')
        with patch('demo.terminal.subprocess.Popen') as start:app.key('enter');start.assert_not_called()

    def test_network_read_does_not_block_navigation(self):
        entered=threading.Event();release=threading.Event()
        def slow(_):entered.set();release.wait(2);return []
        reader=Reader(slow);reader.request(None);self.assertTrue(entered.wait(1))
        app=self.app();start=time.monotonic();app.key('2');app.key('3');app.key('q')
        self.assertLess(time.monotonic()-start,.1);self.assertEqual(app.page,'logs')
        release.set();reader.close();reader.thread.join(timeout=1)

    def test_narrow_stale_render_is_not_free(self):
        app=self.app();app.error='connection lost'
        app.resources=[{'source':'platform','backend':'corex','capacity':1,'available':1,'sessions':0,'reserved':0,'health':'Healthy','model':'MR-V100'}]
        with app.console.capture() as stream:app.console.print(app.render())
        self.assertIn('STALE',stream.get());self.assertIn('Unknown',stream.get())

    def test_exit_zero_without_runner_summary_is_not_verified(self):
        app=self.app();app.children=[{'app':'api','backend':'corex','passed':False,'exitCode':0,'runIds':['missing-proof'],'log':Path('/tmp/unused-launcher.log'),'lines':[]}]
        with app.console.capture() as stream:app.console.print(app.activity())
        self.assertNotIn('Verified',stream.get())

    def test_only_structured_progress_is_used(self):
        self.assertIsNone(stage_event(['progress 100% PASS']))
        self.assertEqual(stage_event(['DEMO_EVENT {"stage":"iteration","completed":4,"total":50}'])['completed'],4)

    def test_no_task_means_no_historical_worker_logs(self):
        app=self.app();app.workloads=[{'metadata':{'name':'another-users-job'}}]
        source,lines=app.local_logs();self.assertEqual(lines,[]);self.assertNotIn('another-users-job',source)

    def test_pipeline_requires_observed_events(self):
        app=self.app()
        with app.console.capture() as stream:app.console.print(app.pipeline_panel())
        self.assertIn('Not observed',stream.get());self.assertNotIn('Sync observed',stream.get())

    def test_old_matrix_summary_is_not_a_job(self):
        from .verification import write
        app=self.app()
        with tempfile.TemporaryDirectory() as directory:
            app.system.config['results']=directory
            for name in ('old-matrix','actual-job'):(Path(directory)/name).mkdir()
            write(Path(directory)/'old-matrix/summary.json',[{'result':'PASS'}])
            write(Path(directory)/'actual-job/summary.json',{'result':'PASS'})
            app.poll_local();app.page='results'
            with app.console.capture() as stream:app.console.print(app.render())
            self.assertNotIn('old-matrix',app.summaries);self.assertIn('actual-job',stream.get())

    def test_warm_snapshot_uses_two_kubectl_processes(self):
        app=self.app();app.args.topology_cache=(time.monotonic(),{'pods':[],'services':[],'nodes':[]})
        app.system.get.return_value={'items':[]};app.system.kube.return_value='{"items":[]}'
        snapshot(app.system,app.args)
        self.assertEqual(app.system.get.call_count,1);self.assertEqual(app.system.kube.call_count,1)

    def test_multiple_nodes_are_mapped_from_actual_pods(self):
        system=Mock();system.config={'systemNamespace':'system'}
        endpoints=[{'metadata':{'name':b,'generation':1},'spec':{'address':b+'.system.svc:50051','devices':[{'id':'0'}],'runtime':{'driver':'corex-remote'},'parameters':{'observationPort':'50052'}},'status':{}} for b in ('server-a','server-b')]
        values={'pods':{'items':[{'metadata':{'name':b+'-0','uid':b,'labels':{'app':b}},'spec':{'nodeName':n},'status':{'phase':'Running','podIP':ip}} for b,n,ip in [('server-a','node-a','10.0.0.1'),('server-b','node-b','10.0.1.1')]]},'services':{'items':[{'metadata':{'name':b},'spec':{'selector':{'app':b}}} for b in ('server-a','server-b')]},'nodes':{'items':[{'metadata':{'name':n},'status':{'addresses':[{'type':'InternalIP','address':ip}]}} for n,ip in [('node-a','192.0.2.1'),('node-b','192.0.2.2')]]}}
        system.get.side_effect=lambda resource,**kwargs:values[resource]
        self.assertEqual([r['node'] for r in server_inventory(system,endpoints)],['node-a','node-b'])

if __name__=='__main__':unittest.main()
