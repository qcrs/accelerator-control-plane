"""Software-only negative tests. These fixtures never feed hardware evidence."""
import argparse
import contextlib
import copy
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from .cli import logs, main, parser
from .system import direct_row, endpoint_row, fresh
from .ui import label, monitor, snapshot, resource_totals
from .verification import compare, load, sha, verify_numerical, verify_run, write
from .event_log import EventLog


class StateTests(unittest.TestCase):
    def test_unified_inventory_counts_both_endpoints(self):
        rows=[dict(source='platform',capacity=1,available=1,reserved=0,sessions=0) for _ in range(2)]
        self.assertEqual(resource_totals(rows),dict(source='platform',capacity=2,available=2,reserved=0,sessions=0))

    def test_unified_inventory_missing_observation_stays_unknown(self):
        rows=[dict(source='platform',capacity=1,available=1,reserved=0,sessions=0),dict(source='platform',capacity=1,available='Unknown',reserved='Unknown',sessions='Unknown')]
        totals=resource_totals(rows)
        self.assertEqual(totals['capacity'],2);self.assertEqual(totals['available'],'Unknown');self.assertEqual(totals['reserved'],'Unknown')

    def test_unified_direct_inventory_has_no_schedulable_total(self):
        totals=resource_totals([dict(source='direct',capacity=1,available='N/A',reserved='N/A',sessions=0)])
        self.assertEqual(totals['available'],'N/A');self.assertEqual(totals['reserved'],'N/A')

    def test_omitted_control_plane_zero_is_not_missing_session(self):
        now=dt.datetime.now(dt.timezone.utc)
        e={'metadata':{'name':'e','generation':1},'spec':{},'status':{'health':'Healthy','observedAt':now.isoformat(),'confidence':'Observed','observedGeneration':1}}
        row=endpoint_row(e,now.timestamp()+1)
        self.assertEqual(row['available'],0);self.assertEqual(row['sessions'],'Unknown')

    def test_narrow_rich_render(self):
        from rich.console import Console
        from .ui import draw
        a=argparse.Namespace(plain=False,lang='both')
        with patch('sys.stdout.isatty',return_value=True),patch('demo.ui.shutil.get_terminal_size',return_value=__import__('os').terminal_size((60,24))):
            display=draw([{'name':'e','health':'Unknown','sessions':'Unknown','available':'Unknown'}],[],a)
        stream=io.StringIO();Console(file=stream,width=60).print(display)
        self.assertIn('Unknown',stream.getvalue())
    def test_unknown_is_not_idle(self):
        row=endpoint_row({'metadata':{'name':'e','generation':1},'spec':{},'status':{}})
        self.assertEqual(row['available'],'Unknown');self.assertEqual(row['sessions'],'Unknown')

    def test_stale_keeps_unknown(self):
        e={'metadata':{'name':'e','generation':1},'spec':{},'status':{'observedAt':'2000-01-01T00:00:00Z','confidence':'Observed','observedGeneration':1,'available':1,'activeSessions':0}}
        self.assertFalse(fresh(e));self.assertEqual(endpoint_row(e)['available'],'Unknown')

    def test_direct_has_no_ledger(self):
        row=direct_row('mlu',{'collectedAt':time.time(),'data':{'driver':'mlu-remote','healthy':True,'activeSessions':0,'capacity':1,'cleanupErrors':0}})
        self.assertEqual(row['reserved'],'N/A');self.assertEqual(row['available'],'N/A')

    def test_backend_identity(self):
        with self.assertRaises(ValueError):direct_row('corex',{'data':{'driver':'mlu-remote'}})

    def test_languages(self):
        self.assertEqual(label('sessions','en'),'Sessions');self.assertEqual(label('sessions','zh'),'活动会话');self.assertIn(' / ',label('sessions'))

    def test_direct_does_not_use_kubernetes(self):
        s=Mock();s.config={'backends':{'mlu':{'observationURL':'http://example.invalid'}}};s.get.side_effect=AssertionError('must not call K8s')
        a=argparse.Namespace(source='direct',target='mlu',observer_url=None)
        with patch('demo.ui.observe',return_value={'collectedAt':time.time(),'data':{'driver':'mlu-remote','healthy':True,'activeSessions':0,'cleanupErrors':0}}):
            rows,_=snapshot(s,a);self.assertEqual(rows[0]['available'],'N/A')
        s.get.assert_not_called()

    def test_disconnection_retains_snapshot(self):
        a=argparse.Namespace(plain=True,lang='both',once=False,interval=0)
        row={'name':'e','health':'Healthy','sessions':1,'reserved':1,'available':0}
        with patch('demo.ui.snapshot',side_effect=[([row],[]),*([RuntimeError('denied')]*5)]),patch('sys.stdin.isatty',return_value=False),contextlib.redirect_stdout(io.StringIO()) as stream:
            with self.assertRaises(RuntimeError):monitor(Mock(),a)
        self.assertIn('STALE',stream.getvalue());self.assertIn('Unknown / last=1',stream.getvalue())

    def test_nonfinite_is_mismatch(self):
        import numpy as np
        self.assertEqual(compare('x',np.array([1.]),np.array([float('nan')]),.001,.001)['mismatch'],1)


class ModeAndLogTests(unittest.TestCase):
    def test_managed_override_rejected(self):
        with self.assertRaisesRegex(ValueError,'rejects'):main(['run','kmeans','--backend','mlu','--endpoint','127.0.0.1:1'])

    def test_both_requires_two_addresses(self):
        with self.assertRaisesRegex(ValueError,'separate'):main(['run','kmeans','--backend','both','--mode','standalone','--endpoint','127.0.0.1:1'])

    def test_default_managed_and_flags_after_command(self):
        a=parser().parse_args(['run','api','--backend','mlu','--plain','--lang','zh'])
        self.assertEqual(a.mode,'managed');self.assertTrue(a.plain);self.assertEqual(a.lang,'zh')

    def test_path_escape(self):
        with self.assertRaisesRegex(ValueError,'escapes'):main(['results','../..'])

    def test_pod_not_created(self):
        s=Mock();s.namespace='demo';s.get.return_value={'status':{}}
        a=parser().parse_args(['logs','workload','waiter'])
        with contextlib.redirect_stdout(io.StringIO()) as stream:logs(s,a)
        self.assertIn('Pod not created',stream.getvalue())

    def test_pod_replaced(self):
        s=Mock();s.namespace='demo';s.get.side_effect=[{'status':{'podRef':{'name':'p','uid':'old'}}},{'metadata':{'uid':'new'}}]
        with self.assertRaisesRegex(ValueError,'Pod replaced'):logs(s,parser().parse_args(['logs','workload','w']))

    def test_container_waiting(self):
        s=Mock();s.namespace='demo';s.get.side_effect=[{'status':{'podRef':{'name':'p','uid':'same'}}},{'metadata':{'uid':'same'},'status':{}}]
        with self.assertRaisesRegex(ValueError,'Container waiting'):logs(s,parser().parse_args(['logs','workload','w']))

    def test_log_eof(self):
        s=Mock();p=Mock();p.stdout=io.StringIO('real line\n');p.wait.return_value=0
        with patch('demo.cli.subprocess.Popen',return_value=p),contextlib.redirect_stdout(io.StringIO()) as stream:
            logs(s,parser().parse_args(['logs','file','/tmp/fixture','--follow','--raw']))
        self.assertIn('real line',stream.getvalue());self.assertIn('Log EOF',stream.getvalue())

    def test_log_permission_denied(self):
        p=Mock();p.stdout=io.StringIO('Forbidden\n');p.wait.return_value=1
        with patch('demo.cli.subprocess.Popen',return_value=p),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'unavailable'):logs(Mock(),parser().parse_args(['logs','file','/tmp/fixture']))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name)
        for d in ('execution','platform','artifacts'):(self.p/d).mkdir()
        self.now=time.time()-86400
        write(self.p/'artifacts/metrics.json',{'result':'PASS','mismatch':0,'kernelLaunches':1})
        write(self.p/'artifacts/verification.json',{'result':'PASS','mismatch':0,'checkedElements':8})
        write(self.p/'execution/local-inspection.json',{'devices':[],'privileged':False,'nativeSdkPresent':False,'nativeProbeExitCode':127})
        write(self.p/'execution/topology.json',{'scope':'Same-host isolated TCP'})
        for name,n in [('before',0),('active',1),('after',0)]:write(self.p/f'execution/remote-{name}.json',{'requestedAt':self.now,'collectedAt':self.now+.1,'data':{'healthy':True,'cleanupErrors':0,'activeSessions':n}})
        (self.p/'execution/server-events.jsonl').write_text(json.dumps({'event':'native_launch','accepted':True,'timestamp':self.now})+'\n'+json.dumps({'event':'native_sync','accepted':True,'timestamp':self.now+1})+'\n')
        write(self.p/'platform/workload.json',{'metadata':{'uid':'w'},'status':{'phase':'Succeeded','selectedMode':'Remote','podRef':{'uid':'p'},'allocationRef':'l'}})
        write(self.p/'platform/pod.json',{'metadata':{'uid':'p'},'status':{'containerStatuses':[{'name':'worker','state':{'terminated':{'exitCode':0}}}]}})
        write(self.p/'platform/lease.json',{'metadata':{'name':'l'},'spec':{'owner':{'uid':'w'}},'status':{'phase':'Released'}})
        write(self.p/'platform/endpoint-after.json',{'metadata':{'uid':'e','generation':1},'spec':{'devices':[{}]},'status':{'activeSessions':0,'available':1,'confidence':'Observed','observedGeneration':1,'observedAt':dt.datetime.fromtimestamp(self.now,dt.timezone.utc).isoformat()}})
        write(self.p/'platform/claims-after.json',{'items':[]})
        self.seal()

    def tearDown(self):self.tmp.cleanup()

    def seal(self):
        write(self.p/'manifest.json',{'exitCode':0,'endpointUID':'e','mode':'managed','finishedAt':self.now+1,'files':{str(f.relative_to(self.p)):sha(f) for f in self.p.rglob('*') if f.is_file() and f.name!='manifest.json'}})

    def change(self,file,fn):
        value=load(self.p/file);fn(value);write(self.p/file,value);self.seal()

    def test_complete_evidence(self):self.assertEqual(verify_run(self.p)['result'],'PASS')
    def test_old_observation_uses_acceptance_time(self):self.assertEqual(verify_run(self.p)['result'],'PASS')
    def test_exit_zero_without_numbers(self):
        (self.p/'artifacts/verification.json').unlink();self.seal()
        with self.assertRaises(FileNotFoundError):verify_run(self.p)
    def test_fake_pass_log(self):
        self.change('artifacts/verification.json',lambda v:v.update(checkedElements=0));(self.p/'stdout.log').write_text('PASS');self.seal()
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_mismatch(self):
        self.change('artifacts/verification.json',lambda v:v.update(mismatch=1))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_lease_unreleased(self):
        self.change('platform/lease.json',lambda v:v['status'].update(phase='Bound'))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_endpoint_stale(self):
        self.change('platform/endpoint-after.json',lambda v:v['status'].update(observedAt='2000-01-01T00:00:00Z'))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_wrong_uid(self):
        self.change('platform/pod.json',lambda v:v['metadata'].update(uid='replacement'))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_missing_artifact(self):
        (self.p/'execution/topology.json').unlink()
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_session_not_zero(self):
        self.change('execution/remote-after.json',lambda v:v['data'].update(activeSessions=1))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_unknown_is_not_zero(self):
        self.change('execution/remote-after.json',lambda v:v['data'].pop('activeSessions'))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_native_probe_is_not_remote_shim(self):
        self.change('execution/local-inspection.json',lambda v:v.update(nativeProbeExitCode=0))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_launch_not_completion(self):
        (self.p/'execution/server-events.jsonl').write_text(json.dumps({'event':'native_launch','accepted':True,'timestamp':self.now})+'\n');self.seal()
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_no_kernel_is_not_pass(self):
        self.change('artifacts/metrics.json',lambda v:v.update(kernelLaunches=0))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_two_host_label_requires_physical_identity(self):
        self.change('execution/topology.json',lambda v:v.update(scope='Physical two-host',physicalTwoHostValidated=False))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_cleanup_error(self):
        self.change('execution/remote-after.json',lambda v:v['data'].update(cleanupErrors=1))
        with self.assertRaises(ValueError):verify_run(self.p)
    def test_smaller_profile_rejected(self):
        write(self.p/'artifacts/metrics.json',{'samples':9})
        with self.assertRaisesRegex(ValueError,'profile'):verify_numerical(self.p/'artifacts',self.p,'kmeans','smoke')


class NativeEventTests(unittest.TestCase):
    def test_existing_native_lifecycle_text_preserves_fact_scope(self):
        from .event_log import decode_event,server_category,key_lines
        line='2026-12-10T11:15:42Z [server] session fd=11 disconnected; cleaning native resources'
        event=decode_event(line)
        self.assertEqual(server_category(event),'cleanup');self.assertEqual(event['fd'],11)
        self.assertNotIn('accepted',event)
        self.assertIn('cleanup started',key_lines([line],'cleanup','en',server=True)[0])
        accepted=decode_event('2026-12-10T11:15:40Z SESSION_ACCEPTED pid=42')
        self.assertEqual(server_category(accepted),'session');self.assertEqual(accepted['pid'],42)
        self.assertEqual(decode_event('2026-12-10T11:15:42Z SESSION_CONTEXT_DESTROY rc=0 pid=42')['status'],0)

    def test_missing_log_is_unknown(self):self.assertEqual(EventLog().read('/nonexistent-demo-native-source')['state'],'Unknown')
    def test_partial_lines_and_no_double_count(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'server.log';p.write_text('DEMO_SERVER_EVENT {"event":"native_launch","accepted":true}')
            reader=EventLog();self.assertEqual(reader.read(p)['launchAccepted'],0)
            with p.open('a') as f:f.write('\nDEMO_SERVER_EVENT {"event":"native_sync","accepted":true}\n')
            value=reader.read(p);self.assertEqual(value['launchAccepted'],1);self.assertEqual(value['syncCompleted'],1)
            self.assertEqual(reader.read(p)['launchAccepted'],1)
    def test_malformed_event_is_unknown(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'server.log';p.write_text('DEMO_SERVER_EVENT invalid\n')
            self.assertEqual(EventLog().read(p)['state'],'Unknown')


if __name__=='__main__':unittest.main()
