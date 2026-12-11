"""Software fixtures for the shared console, identity and responsiveness."""
import io
import json
import threading
import time
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock,patch
from rich.console import Console
from .cli import parser
from .system import server_inventory,System
from .terminal import TerminalApp,Reader,Keyboard,stage_event,events
from .ui import snapshot

class TerminalTests(unittest.TestCase):
    def app(self,role='client',width=80):
        args=parser().parse_args(['interactive']);system=Mock();system.namespace='demo';system.context=None
        system.config={'backends':{'corex':{},'mlu':{}},'systemNamespace':'system','results':'/tmp/unused-terminal-test'}
        return TerminalApp(system,args,role,Console(file=io.StringIO(),width=width,height=24))

    def test_recent_source_build_is_visible_before_old_deployment_records(self):
        app=self.app()
        app.console=Console(file=io.StringIO(),width=132,height=44)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'environment.json'
            path.write_text(json.dumps({'stages':[
                {'name':'Old deployment','status':'Succeeded','at':'2026-12-10T06:00:00Z'},
                {'name':'Source compile','status':'Running','at':'2026-12-10T07:00:00Z'},
                {'name':'Source compile','status':'Succeeded','at':'2026-12-10T07:01:00Z'}]}))
            app.system.config['deploymentEvidence']=str(path)
            text=app.environment_panel().renderable.plain
        self.assertLess(text.index('Source compile'),text.index('Old deployment'))
        self.assertNotIn('Running',text)

    def test_four_pages_and_explicit_confirmation_to_start(self):
        app=self.app();app.key('right');self.assertEqual(app.backends[app.device],'mlu')
        app.key('down');self.assertEqual(app.task,1)
        with patch.object(app,'submit') as submit:
            app.key('enter');submit.assert_not_called()
            for _ in range(8):app.key('enter')
            submit.assert_not_called();app.key('y');submit.assert_called_once()
        self.assertEqual(app.page,'home');app.key('2');self.assertEqual(app.page,'logs')
        app.key('3');self.assertEqual(app.page,'jobs');app.key('4');self.assertEqual(app.page,'environment')
        app.key('5');self.assertEqual(app.page,'environment');app.key('escape');self.assertEqual(app.page,'home')

    def test_read_only_monitor_cannot_submit(self):
        app=self.app('monitor')
        with patch('demo.terminal.subprocess.Popen') as start:app.key('enter');start.assert_not_called()

    def test_log_controls_are_visible_for_client_and_server_and_independent(self):
        for role in ('client','observer'):
            app=self.app(role);app.args.lang='en';app.key('2')
            with app.console.capture() as stream:app.console.print(app.render())
            expected=('Build','Platform','Application','Runtime') if role=='client' else ('Observation','Session','Execution','Cleanup')
            for category in expected:self.assertIn(category,stream.get())
            self.assertIn('Key',stream.get());self.assertIn('Raw',stream.get());self.assertIn('Language',stream.get())
            source=app.log_source;app.key('r');self.assertEqual(app.log_style,'raw');self.assertEqual(app.log_source,source)
            app.key('l');self.assertEqual(app.args.lang,'both');self.assertEqual(app.log_style,'raw')
            app.key('s');self.assertNotEqual(app.log_source,source)

    def test_submission_forces_the_shared_fresh_source_entry(self):
        app=self.app();app.task=2
        with patch.object(app,'start_process') as start:app.submit()
        self.assertIn('run-source',start.call_args.args[0]);self.assertNotIn('--reuse-image',start.call_args.args[0])

    def test_completed_history_is_not_selected_as_a_new_current_run(self):
        app=self.app();w=self.card_jobs()[0];w['status']['phase']='Succeeded'
        app.apply(([],[w],None,None,'Ready',None,None))
        self.assertIsNone(app.selected_id)

    def test_network_read_does_not_block_navigation(self):
        entered=threading.Event();release=threading.Event()
        def slow(_):entered.set();release.wait(2);return []
        reader=Reader(slow);reader.request(None);self.assertTrue(entered.wait(1))
        app=self.app();start=time.monotonic();app.key('3');app.key('2');app.key('q')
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

    def test_plain_launcher_step_json_can_drive_the_flow(self):
        self.assertEqual(events(['{"stage":"artifacts_exported"}','invalid'],prefix=''),[{'stage':'artifacts_exported'}])

    def test_switching_a_direct_observer_keeps_its_source(self):
        app=self.app('observer');app.args.source='direct';app.key('right')
        self.assertEqual(app.args.source,'direct')

    def test_remote_logs_use_the_runtime_context_not_the_vm_context(self):
        system=System.__new__(System);system.context='vm-primary'
        system.config={'backends':{'corex':{'runtimeExternal':True,'runtimeKubeconfig':'/readonly-runtime.json'}}}
        argv=system.runtime_command('corex')
        self.assertIn('/readonly-runtime.json',argv);self.assertNotIn('vm-primary',argv)
        system.config['backends']['corex'].pop('runtimeKubeconfig')
        with self.assertRaisesRegex(ValueError,'External Runtime'):system.runtime_command('corex')

    def test_out_and_back_rejects_the_previous_log_request(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job';app.page='logs'
        request=app.context();app.key('right');app.key('left')
        self.assertFalse(app.matches_log_context(request))

    def test_cancel_result_does_not_steal_another_cards_selection(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job'
        request=app.context();request['cancel']={'name':'corex-job','uid':'corex-uid'}
        app.key('right')
        action={'name':'corex-job','_kind':'cancel','_context':request}
        app.apply(([],self.card_jobs(),None,None,'Ready',action))
        self.assertEqual(app.selected_id,'mlu-job')

    def test_no_task_means_no_historical_worker_logs(self):
        app=self.app();app.workloads=[{'metadata':{'name':'another-users-job'}}]
        source,lines=app.local_logs();self.assertEqual(lines,[]);self.assertNotIn('another-users-job',source)

    def card_jobs(self):
        return [{'metadata':{'name':b+'-job','uid':b+'-uid','creationTimestamp':'2026-12-10T00:00:00Z'},
                 'spec':{'accelerator':{'vendor':vendor}},'status':{'phase':'Running'}}
                for b,vendor in [('corex','iluvatar'),('mlu','cambricon')]]

    def test_cards_retain_separate_run_plan_and_log_selection(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job'
        app.task=1;app.profile='medium';app.log_source='controller'
        app.key('right')
        self.assertEqual(app.selected_id,'mlu-job')
        app.task=2;app.profile='smoke';app.log_source='application'
        app.key('left')
        self.assertEqual((app.selected_id,app.task,app.profile,app.log_source),('corex-job',1,'medium','controller'))
        app.key('right')
        self.assertEqual((app.selected_id,app.task,app.profile,app.log_source),('mlu-job',2,'smoke','application'))

    def test_late_log_response_cannot_replace_another_cards_logs(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job';app.page='logs'
        request=app.context()
        app.key('right')
        app.apply(([],self.card_jobs(),None,{'key':('corex-job','application'),
                  'title':'old CoreX log','text':'corex-only-output','context':request},'Ready',None))
        self.assertEqual(app.selected_id,'mlu-job')
        self.assertNotIn('corex-only-output',app.log_text)
        self.assertNotIn('corex-job',app.last_application)

    def test_late_log_error_is_not_shown_under_another_card(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job';app.page='logs'
        request=app.context();app.key('right')
        app.apply(([],self.card_jobs(),'old CoreX log failure',None,'Ready',None,request))
        self.assertEqual(app.log_error,'')

    def test_small_expanded_home_keeps_the_final_verification_stage_visible(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job';app.key('d')
        with app.console.capture() as stream:app.console.print(app.render())
        self.assertIn('Verification',stream.get())

    def test_log_page_switches_card_and_restores_its_log_source(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='corex-job'
        app.page='logs';app.log_source='controller';app.log_filter='corex-filter'
        app.key('right');self.assertEqual(app.selected_id,'mlu-job')
        app.log_source='events';app.log_filter='mlu-filter'
        app.key('left')
        self.assertEqual((app.selected_id,app.log_source,app.log_filter),('corex-job','controller','corex-filter'))

    def test_background_launcher_updates_its_card_without_stealing_other_card(self):
        app=self.app();app.workloads=self.card_jobs();app.selected_id='console-corex'
        with tempfile.TemporaryDirectory() as directory:
            app.system.config['results']=directory
            log=Path(directory)/'launcher.log';log.write_text('[INFO] Run ID: demo-example-corex-123456\n')
            app.children=[dict(id='console-corex',backend='corex',log=log,runIds=[],exitCode=None,lines=[])]
            app.key('right');app.poll_local()
            self.assertEqual(app.selected_id,'mlu-job')
            app.key('left');self.assertEqual(app.selected_id,'demo-example-corex-123456')

    def test_pipeline_requires_observed_events(self):
        app=self.app()
        with app.console.capture() as stream:app.console.print(app.pipeline_panel())
        self.assertIn('No run submitted',stream.get());self.assertNotIn('Sync observed',stream.get())

    def test_keyboard_accepts_application_arrows_and_one_crlf_enter(self):
        keyboard=Keyboard();keyboard.fd=0
        for sequence,key in [('\x1bOA','up'),('\x1bOB','down'),('\x1bOC','right'),('\x1bOD','left'),('\r\n','enter')]:
            keyboard.pending=sequence;self.assertEqual(keyboard.read(0),key);self.assertEqual(keyboard.pending,'')

    def test_home_has_no_task_sidebar_or_raw_runtime_json(self):
        app=self.app(width=132)
        with app.console.capture() as stream:app.console.print(app.render())
        self.assertIn('No run submitted',stream.get());self.assertNotIn('DEMO_SERVER_EVENT',stream.get())

    def test_flow_details_are_explicitly_expanded(self):
        app=self.app();self.assertFalse(app.flow_details)
        app.key('d');self.assertTrue(app.flow_details)
        app.key('d');self.assertFalse(app.flow_details)

    def test_run_records_select_a_visible_existing_run(self):
        app=self.app();app.workloads=[{'metadata':{'name':'newest'}},{'metadata':{'name':'older'}}]
        app.key('3');self.assertEqual(app.selected_id,'newest')
        app.key('enter');self.assertEqual(app.page,'home');self.assertEqual(app.selected_id,'newest')

    def test_compact_flow_reads_own_persisted_sync_event(self):
        app=self.app();app.args.lang='en';app.selected_id='finished'
        with tempfile.TemporaryDirectory() as directory:
            app.system.config['results']=directory;folder=Path(directory)/'finished';folder.mkdir()
            (folder/'stdout.log').write_text('DEMO_EVENT {"stage":"compute_sync_completed"}\n')
            self.assertEqual(next(r[1] for r in app.pipeline_rows() if r[0]=='Device computation'),'Sync observed')

    def test_completed_run_does_not_keep_submitted_notice(self):
        app=self.app();app.args.lang='zh';app.selected_id='done';app.summaries={'done':{'result':'PASS','verification':'PASS'}};app.notice='Submitted; press 2 for all jobs'
        with app.console.capture() as stream:app.console.print(app.render())
        self.assertIn('执行与独立数值校验通过',stream.get());self.assertNotIn('press 2 for all jobs',stream.get())

    def test_confirmation_can_be_cancelled_and_does_not_change_selection(self):
        app=self.app();app.key('enter');device=app.device
        with patch.object(app,'submit') as submit:
            app.key('right');self.assertEqual(app.device,device)
            app.key('escape');app.key('y');submit.assert_not_called()

    def test_confirmation_shows_real_demo_scale_and_busy_queue(self):
        app=self.app();app.resources=[dict(backend='corex',model='MR-V100',sessions=1,reserved=1)]
        app.key('enter')
        with app.console.capture() as stream:app.console.print(app.confirmation_panel())
        self.assertIn('5,000,000',stream.get());self.assertIn('256',stream.get());self.assertIn('Real batches: 8',stream.get())
        self.assertIn('Device busy',stream.get())

    def test_isolated_scheduling_cannot_be_confirmed_while_busy(self):
        app=self.app();app.task=4;app.resources=[dict(backend='corex',sessions=1,reserved=1)]
        with patch.object(app,'submit') as submit:app.key('enter');app.key('y');submit.assert_not_called()

    def scene_fixture(self,app,root,name='scene-corex-current'):
        from .verification import write
        folder=root/name;folder.mkdir(exist_ok=True)
        members={label:'demo-'+name.removeprefix('scene-')+'-'+label.lower() for label in ('A','B','C')}
        write(folder/'scenario.json',{'primaryBackend':'corex','members':members,
              'planned':{label:{'runId':run,'backend':'mlu' if label=='C' else 'corex'} for label,run in members.items()}})
        for label,run in members.items():
            (root/run/'platform').mkdir(parents=True,exist_ok=True)
            write(root/run/'request.json',{'runId':run,'scenario':name,'backend':'mlu' if label=='C' else 'corex'})
            write(root/run/'platform/submitted.json',{'metadata':{'name':run,'uid':run+'-uid'}})
        app.workloads=[{'metadata':{'name':run,'uid':run+'-uid','generation':1},'status':{
            'phase':'Pending' if label=='B' else 'Running',
            **({'conditions':[{'type':'Selected','status':'False','reason':'Unschedulable','observedGeneration':1,'message':'exclusive endpoint already reserved'}]} if label=='B' else {'podRef':{'name':run+'-pod'},'allocationRef':run+'-lease'})},
            '_leasePhase':'Unknown' if label=='B' else 'Active'} for label,run in members.items()]
        return folder,members

    def test_scene_keeps_A_B_C_visible_and_does_not_follow_only_A(self):
        app=self.app();app.args.lang='en'
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app.system.config['results']=directory
            folder,members=self.scene_fixture(app,root)
            log=folder/'launcher.log';log.write_text('Run ID: '+members['A']+'\nRun ID: '+members['B']+'\n')
            app.children=[dict(id=folder.name,app='platform',backend='corex',log=log,runIds=[],exitCode=None,lines=[])]
            app.select_run(folder.name);app.poll_local()
            self.assertEqual(app.selected_id,folder.name)
            with app.console.capture() as stream:app.console.print(app.render())
            screen=stream.get()
            self.assertIn('A · COREX',screen);self.assertIn('B · COREX',screen);self.assertIn('C · MLU',screen)
            self.assertIn('Queued Pending',screen);self.assertIn('No Pod/Allocation',screen)
            self.assertNotIn('Preparing a fresh source run',screen)
            app.workloads[1]['status']['conditions']=[]
            self.assertFalse(app.scene()['queued'])

    def test_second_scene_starts_fresh_in_the_same_console(self):
        from .verification import write
        app=self.app()
        with tempfile.TemporaryDirectory() as directory,patch('demo.terminal.subprocess.Popen') as start:
            root=Path(directory);app.system.config['results']=directory
            first=Mock(pid=1);first.poll.return_value=None;second=Mock(pid=2);second.poll.return_value=None
            start.side_effect=[first,second]
            app.start_process(['test-launcher'],'platform','corex');old=app.selected_id
            folder,members=self.scene_fixture(app,root,old)
            (folder/'launcher.log').write_text('Run ID: '+members['A']+'\n')
            write(folder/'summary.json',{'result':'PASS','complete':True,'rows':[{'label':'A','result':'PASS'}]})
            first.poll.return_value=0;app.poll_local()
            self.assertEqual(app.summary()['result'],'PASS')
            app.start_process(['test-launcher'],'platform','corex');current=app.selected_id
            self.assertNotEqual(current,old);app.poll_local()
            self.assertEqual(app.selected_id,current)
            self.assertIsNone(app.scene()['result']);self.assertEqual(app.summary(),{})
            folder,members=self.scene_fixture(app,root,current)
            (folder/'launcher.log').write_text('Run ID: '+members['A']+'\nRun ID: '+members['B']+'\n')
            self.assertTrue(app.poll_local());self.assertEqual(app.selected_id,current)
            self.assertTrue(app.scene()['queued']);self.assertNotIn(old,app.scene()['signature'])

    def test_scene_changes_to_handoff_and_verification_and_rejects_replaced_UID(self):
        from .verification import write
        app=self.app();app.args.lang='en'
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app.system.config['results']=directory;folder,members=self.scene_fixture(app,root)
            app.select_run(folder.name);before=app.scene()['signature']
            app.workloads[0]['status']['phase']='Succeeded';app.workloads[0]['_leasePhase']='Released'
            app.workloads[1]['status'].update(phase='Running',podRef={'name':'B-pod'},allocationRef='B-lease')
            write(folder/'handoff.json',{'ownerFinishedAt':'2026-12-10T12:00:00Z','waiterStartedAt':'2026-12-10T12:00:04Z'})
            self.assertNotEqual(app.scene()['signature'],before);self.assertFalse(app.scene()['queued'])
            with app.console.capture() as stream:app.console.print(app.scene_panel(app.scene()))
            self.assertIn('B started',stream.get());self.assertIn('12:00:04',stream.get())
            write(root/members['B']/'summary.json',{'result':'PASS','verification':'PASS','release':'Released'})
            self.assertEqual(app.scene()['members'][1]['verification'],'PASS')
            app.workloads[1]['metadata']['uid']='replaced-UID'
            self.assertEqual(app.scene()['members'][1]['phase'],'Unknown')
            self.assertIsNone(app.scene()['members'][1]['verification'])

    def test_reopening_during_a_scene_recovers_the_whole_group(self):
        app=self.app()
        with tempfile.TemporaryDirectory() as directory:
            app.system.config['results']=directory;folder,_=self.scene_fixture(app,Path(directory))
            app.apply(([],app.workloads,None,None,'Ready',None,None))
            self.assertEqual(app.selected_id,folder.name)
            self.assertTrue(app.scene()['queued'])

    def test_reopening_while_compiling_recovers_a_scene_before_any_Workload_exists(self):
        from .verification import write
        app=self.app()
        with tempfile.TemporaryDirectory() as directory:
            app.system.config['results']=directory;root=Path(directory);folder,members=self.scene_fixture(app,root)
            app.workloads=[]
            write(root/'latest-index.json',{'active':[members['A']],'latest':{},'scenarios':[folder.name]})
            app.poll_local();self.assertEqual(app.selected_id,folder.name)
            self.assertEqual(app.scene()['members'][0]['phase'],'Preparing')

    def test_scheduling_uses_the_selected_backend_for_A_B(self):
        app=self.app();app.key('right');app.task=4
        with patch.object(app,'start_process') as start:app.submit()
        argv=start.call_args.args[0]
        self.assertEqual(argv[argv.index('--primary-backend')+1],'mlu')

    def test_custom_file_requires_confirmation_after_typing(self):
        app=self.app();app.task=5;app.key('enter')
        for c in '/inputs/job.json':app.key(c)
        app.key('enter');app.key('enter');self.assertIsNone(app.custom_request)
        app.key('y');self.assertEqual(app.custom_request,'/inputs/job.json')

    def test_old_matrix_summary_is_not_a_job(self):
        from .verification import write
        app=self.app()
        with tempfile.TemporaryDirectory() as directory:
            app.system.config['results']=directory
            for name in ('old-matrix','actual-job'):(Path(directory)/name).mkdir()
            write(Path(directory)/'old-matrix/summary.json',[{'result':'PASS'}])
            write(Path(directory)/'actual-job/summary.json',{'result':'PASS'})
            app.poll_local();app.page='jobs'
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
