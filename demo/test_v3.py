"""Software-only checks for concurrency, task identity and independent batches."""
import copy
import io
import json
from pathlib import Path
import tempfile
import time
import subprocess
import unittest
from unittest.mock import Mock,patch

from rich.console import Console
from .cli import parser
from .event_log import EventLog
from .jobs import cancel,execution_summary,pipeline,read_logs,submit
from .profiles import plan,reference_name
from .system import System
from .terminal import TerminalApp
from .verification import verify_numerical,write


def workload():
    return {'metadata':{'name':'job-a','uid':'uid-a','creationTimestamp':'2026-12-09T00:00:00Z'},
            'spec':{'accelerator':{'containerName':'worker'}},
            'status':{'phase':'Pending','conditions':[{'type':'Selected','status':'False','reason':'Unschedulable','message':'endpoint reserved'}]}}


class JobsTests(unittest.TestCase):
    def system(self):
        s=Mock();s.namespace='demo';s.config={'results':'/tmp/unused-v3-results','systemNamespace':'system','backends':{'corex':{'endpointName':'e'}}}
        return s

    def test_pending_without_pod_explains_scheduler(self):
        s=self.system();s.get.return_value=workload()
        title,text=read_logs(s,'job-a','uid-a')
        self.assertIn('Pending',title);self.assertIn('endpoint reserved',text);s.kube.assert_not_called()

    def test_replacement_does_not_read_another_task_log(self):
        s=self.system();s.get.return_value=workload()
        with self.assertRaisesRegex(ValueError,'UID mismatch'):read_logs(s,'job-a','previous-uid')
        s.kube.assert_not_called()

    def test_replacement_pod_is_rejected(self):
        s=self.system();w=workload();w['status']['podRef']={'name':'pod-a','uid':'original'}
        s.get.side_effect=[w,{'metadata':{'uid':'replacement'}}]
        with self.assertRaisesRegex(ValueError,'Pod replaced'):read_logs(s,'job-a','uid-a')

    def test_cancel_uses_api_uid_precondition(self):
        s=self.system();s.get.return_value=workload();s.kube.return_value='{}'
        with tempfile.TemporaryDirectory() as tmp:
            s.config['results']=tmp;result=cancel(s,'job-a','uid-a')
        self.assertEqual(result['uid'],'uid-a')
        call=s.kube.call_args
        self.assertIn('/namespaces/demo/acceleratorworkloads/job-a',call.args[1]);self.assertEqual(call.kwargs['obj']['preconditions'],{'uid':'uid-a'})

    def test_cancel_refuses_changed_uid(self):
        s=self.system();s.get.return_value=workload()
        with self.assertRaisesRegex(ValueError,'replaced'):cancel(s,'job-a','old')
        s.kube.assert_not_called()

    def test_custom_exit_is_separate_from_numerical_validation(self):
        w=workload();w['status']['phase']='Succeeded'
        pod={'status':{'containerStatuses':[{'name':'worker','state':{'terminated':{'exitCode':0}}}]}}
        result=execution_summary(w,pod,{'status':{'phase':'Released'}})
        self.assertEqual(result['result'],'PASS');self.assertEqual(result['numerical'],'N/A (not configured)')
        self.assertNotEqual(execution_summary(w,pod,{'status':{'phase':'Bound'}})['result'],'PASS')
        pod['status']['containerStatuses'][0]['state']['terminated']['exitCode']=2
        self.assertEqual(execution_summary(w,pod,{'status':{'phase':'Released'}})['result'],'FAIL')

    def test_exit_belongs_to_requested_container(self):
        w=workload();w['status']['phase']='Succeeded'
        pod={'_containerName':'compute','status':{'containerStatuses':[{'name':'worker','state':{'terminated':{'exitCode':0}}},{'name':'compute','state':{'terminated':{'exitCode':5}}}]}}
        self.assertEqual(execution_summary(w,pod,{'status':{'phase':'Released'}})['result'],'FAIL')

    def test_submit_rejects_other_resource_and_namespace(self):
        s=self.system();s.kube.return_value='{"kind":"List"}'
        with self.assertRaisesRegex(ValueError,'one AcceleratorWorkload'):submit(s,Path('job.yaml'))
        w=workload();w.update(apiVersion='accelerator.qcrs.io/v1alpha1',kind='AcceleratorWorkload');w['metadata']['namespace']='other'
        s.kube.return_value=json.dumps(w)
        with self.assertRaisesRegex(ValueError,'namespace differs'):submit(s,Path('job.yaml'))

    def test_pipeline_does_not_infer_execution_from_session_or_pod(self):
        w=workload();w['status'].update(phase='Running',activeSessions=1)
        rows=pipeline(w,'Bound')
        self.assertEqual(next(r[1] for r in rows if r[0]=='Device computation'),'Not observed')
        submitted=pipeline(w,'Bound',[{'stage':'decode_layer_submitted'}])
        self.assertEqual(next(r[1] for r in submitted if r[0]=='Device computation'),'Submitted')
        complete=pipeline(w,'Bound',[{'stage':'step_sync_completed'}])
        self.assertEqual(next(r[1] for r in complete if r[0]=='Device computation'),'Sync observed')

    def test_profile_resolves_per_backend_and_distinct_reference(self):
        c=plan('kmeans','demo','corex');m=plan('kmeans','demo','mlu')
        self.assertEqual(c['profile'],'large');self.assertEqual(m['profile'],'large')
        self.assertNotEqual(reference_name('kmeans',c,1),reference_name('kmeans',c,2))

    def test_legacy_hold_and_operator_entrypoints_remain_supported(self):
        self.assertEqual(plan('hold','smoke','corex')['batches'],1)
        self.assertEqual(plan('operators','large','mlu')['profile'],'large')

    def test_missing_last_batch_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);cfg=plan('image','demo','corex')
            write(folder/'batches.json',dict(backend='corex',config=cfg,batches=[]))
            with self.assertRaisesRegex(ValueError,'incomplete'):verify_numerical(folder,folder/'image-demo','image','demo')

    def test_failed_later_batch_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);cfg={'profile':'smoke','batches':2,'size':64,'seed':42}
            batches=[dict(index=i+1,exitCode=1 if i==1 else 0,seed=42+i,reference='image-smoke') for i in range(2)]
            write(folder/'batches.json',dict(backend='mlu',config=cfg,batches=batches))
            first=folder/'batches/001';first.mkdir(parents=True)
            write(first/'metrics.json',dict(kernelLaunches=6,mismatch=0,result='PASS',checkedElements=4096,maxAbsError=0,dimensions='64x64'))
            (first/'stage_checks.csv').write_text('stage,elements,mismatch\\n'.replace('\\n','\n')+''.join(stage+',4096,0\n' for stage in ('gaussian','difference','sobel','threshold','erosion','opening','tile_counts')))
            for name in ('input.pgm','reference.pgm','mask.pgm','overlay.ppm','regions.csv'):(first/name).write_text('software fixture')
            write(first/'detection.json',{'regions':1})
            with patch('demo.profiles.plan',return_value=cfg):
                with self.assertRaisesRegex(ValueError,'batch identity'):verify_numerical(folder,folder/'image-demo','image','demo')
            self.assertTrue((first/'verification.json').is_file())

    def test_relative_paths_resolve_in_workspace_and_host_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);config=root/'config.json';write(config,dict(namespace='demo',workspaceRoot='.',results='outputs',build='build',backends={'corex':{'serverLogFile':'logs/corex.log'}},hostResults='client01:/data/results'))
            s=System(config)
            self.assertEqual(Path(s.config['results']),root/'outputs')
            self.assertEqual(s.result_location(root/'outputs/run-a'),'client01:/data/results/run-a')

    def test_generated_config_rebases_when_moved_to_delivery_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'config.json';write(source,dict(namespace='demo',workspaceRoot='.',results='results',build='build',backends={'corex':{'serverLogFile':'logs/runtime.log'}}))
            original=System(source);target=root/'delivery/deep/config.json';target.parent.mkdir(parents=True)
            write(target,original.portable_config(target));moved=System(target)
            self.assertEqual(original.workspace,moved.workspace)
            self.assertEqual(original.config['results'],moved.config['results'])
            self.assertEqual(original.config['backends']['corex']['serverLogFile'],moved.config['backends']['corex']['serverLogFile'])

    def test_native_tool_timeout_is_separate_from_http_observation(self):
        from .system import physical_observation
        with patch('demo.system.command',side_effect=subprocess.TimeoutExpired('cnmon',10)):
            row=physical_observation('mlu')
        self.assertEqual(row['state'],'Unknown');self.assertIn('timed out',row['reason'])

    def test_native_tool_permission_error_remains_visible(self):
        from .system import physical_observation
        with patch('demo.system.command',return_value=Mock(returncode=1,stdout='',stderr='Permission denied')):
            row=physical_observation('mlu')
        self.assertEqual(row['state'],'Unknown');self.assertIn('Permission denied',row['reason'])

    def test_event_history_is_not_new_window_activity_and_rotation_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'runtime.log';line='DEMO_SERVER_EVENT {"event":"native_launch","accepted":true}\n'
            p.write_text(line);reader=EventLog();first=reader.read(p)
            self.assertEqual(first['launchAccepted'],1);self.assertEqual(first['windowLaunchAccepted'],0)
            with p.open('a') as f:f.write(line)
            self.assertEqual(reader.read(p)['windowLaunchAccepted'],1)
            p.rename(p.with_suffix('.old'));p.write_text(line)
            self.assertEqual(reader.read(p)['windowLaunchAccepted'],0)


class ConsoleTests(unittest.TestCase):
    def app(self,width=120,role='client'):
        args=parser().parse_args(['interactive']);s=Mock();s.namespace='demo';s.context=None
        s.config={'backends':{'corex':{},'mlu':{}},'results':'/tmp/unused-v3-results','systemNamespace':'system'}
        return TerminalApp(s,args,role,Console(file=io.StringIO(),width=width,height=32))

    def test_second_submit_does_not_wait_for_first(self):
        app=self.app();app.children=[{'id':'first','exitCode':None}]
        with patch.object(app,'start_process') as start:app.submit();start.assert_called_once()

    def test_job_selection_preserves_result_when_task_menu_changes(self):
        app=self.app();app.selected_id='a';app.summaries={'a':{'result':'PASS'},'b':{'result':'FAIL'}}
        app.key('down');self.assertEqual(app.selected_id,'a');self.assertEqual(app.summary()['result'],'PASS')
        app.page='jobs';app.choose_job(1);self.assertEqual(app.selected_id,'b')

    def test_log_switch_does_not_show_previous_job(self):
        app=self.app();app.selected_id='b';app.log_key=('a','application');app.log_text='secret of a'
        self.assertNotIn('secret of a','\\n'.join(app.local_logs()[1]))

    def test_observer_has_no_submit_cancel_or_mode_change(self):
        app=self.app(role='observer');app.key('2');self.assertEqual(app.page,'logs')
        app.key('3');self.assertEqual(app.page,'environment');app.key('1');app.key('m');self.assertEqual(app.mode,'managed')
        with patch.object(app,'start_process') as start:app.key('enter');start.assert_not_called()

    def test_paused_logs_preserve_visible_window_until_follow(self):
        app=self.app();app.page='logs';app.log_key=(None,'application');app.log_text='first line'
        app.key('f');app.log_text='later line'
        self.assertEqual(app.local_logs()[1],['first line'])
        app.key('f');self.assertEqual(app.local_logs()[1],['later line'])

    def test_all_pages_render_in_narrow_and_wide_terminals(self):
        for width in (60,80,120,160):
            app=self.app(width)
            for page in ('home','jobs','logs','resources','results','help'):
                app.page=page
                with app.console.capture() as captured:app.console.print(app.render())
                self.assertIn('Quit',captured.get())

    def test_pending_pvc_export_is_explicit(self):
        app=self.app()
        with tempfile.TemporaryDirectory() as tmp:
            app.system.config['results']=tmp;app.selected_id='a'
            folder=Path(tmp)/'a/execution';folder.mkdir(parents=True)
            write(folder/'state.json',dict(phase='Running',export='Pending export',output='host:/outputs/a'))
            with app.console.capture() as captured:app.console.print(app.activity())
            self.assertIn('Pending export',captured.get())

    def test_custom_without_output_contract_is_not_pending_export(self):
        app=self.app();app.selected_id='job-a';w=workload();w['metadata']['labels']={'accelerator.qcrs.io/console':'custom'};app.workloads=[w]
        with app.console.capture() as captured:app.console.print(app.activity())
        self.assertIn('Not configured',captured.get());self.assertNotIn('Pending export',captured.get())

    def test_current_identity_does_not_follow_submission_menu(self):
        app=self.app()
        with tempfile.TemporaryDirectory() as tmp:
            app.system.config['results']=tmp;app.selected_id='a';folder=Path(tmp)/'a';folder.mkdir()
            write(folder/'request.json',dict(backend='mlu',experiment='image',mode='managed',profile='demo'))
            with app.console.capture() as captured:app.console.print(app.activity())
            self.assertIn('mlu image managed demo',captured.get())

    def test_cancel_uses_created_uid_before_list_refresh(self):
        app=self.app();app.page='jobs';app.selected_id='a'
        with tempfile.TemporaryDirectory() as tmp:
            app.system.config['results']=tmp;folder=Path(tmp)/'a/platform';folder.mkdir(parents=True)
            write(folder/'submitted.json',{'metadata':{'name':'a','uid':'created-uid'}})
            app.key('c');self.assertIsNone(app.cancel_request);self.assertEqual(app.confirmation['uid'],'created-uid')
            app.key('y');self.assertEqual(app.cancel_request,{'name':'a','uid':'created-uid'})


class ReportTests(unittest.TestCase):
    def test_incomplete_matrix_cannot_produce_v3_pass(self):
        from .report import report_v3
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);matrix=root/'matrix';matrix.mkdir();write(matrix/'summary.json',dict(complete=False,result='PASS',rows=[]))
            write(root/'index.json',dict(matrixDirectories=[str(matrix)]))
            with self.assertRaisesRegex(ValueError,'incomplete final'):report_v3(root/'index.json',root/'output')
            self.assertFalse((root/'output/DEMO_VALIDATION_SUMMARY.json').exists())


if __name__=='__main__':unittest.main()
