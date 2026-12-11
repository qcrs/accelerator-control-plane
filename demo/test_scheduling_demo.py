"""Placement/overlap decisions use actual policies and application events."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

from .deployment import COMPATIBILITY_LABEL,POOL_LABEL
from .scheduling_demo import select_pool,computing,handoff


class SchedulingDemoTests(unittest.TestCase):
    def fixtures(self):
        system=Mock();system.namespace='demo';system.context=None;system.workspace=Path('/source')
        system.config={'namespace':'demo','results':'/results','backends':{'corex':{
            'poolSelector':{'matchLabels':{COMPATIBILITY_LABEL:'abi'}},
            'targets':[{'id':'e','pool':'chosen','computeEndpoint':'runtime:5011','observationURL':'http://runtime:5012/v1/observation'}]}}}
        endpoint={'metadata':{'name':'e','labels':{}},'spec':{'poolRef':{'name':'chosen'},'runtime':{'driver':'corex-remote'}},'status':{'health':'Healthy'}}
        pool={'metadata':{'name':'chosen','labels':{COMPATIBILITY_LABEL:'abi',POOL_LABEL:'chosen'}},
              'spec':{'location':'Remote','remote':{'allocationMode':'ExclusiveEndpoint'}}}
        return system,endpoint,pool

    def test_existing_pool_selector_excludes_other_pools_without_pinning_an_endpoint(self):
        system,endpoint,pool=self.fixtures()
        alternate=copy.deepcopy(endpoint);alternate['metadata']['name']='another';alternate['spec']['poolRef']['name']='elsewhere'
        system.get.side_effect=[{'items':[endpoint,alternate]},{'items':[pool]}]
        with tempfile.TemporaryDirectory() as tmp,patch('demo.scheduling_demo.fresh',return_value=True):
            narrowed=select_pool(system,'corex',Path(tmp))
            selector=narrowed.config['backends']['corex']['poolSelector']['matchLabels']
            self.assertEqual(selector,{COMPATIBILITY_LABEL:'abi',POOL_LABEL:'chosen'})
            self.assertNotIn('endpointSelector',narrowed.config['backends']['corex'])

    def test_pool_with_two_eligible_endpoints_cannot_claim_exclusive_competition(self):
        system,endpoint,pool=self.fixtures();other=copy.deepcopy(endpoint);other['metadata']['name']='e2'
        system.get.side_effect=[{'items':[endpoint,other]},{'items':[pool]}]
        with tempfile.TemporaryDirectory() as tmp,patch('demo.scheduling_demo.fresh',return_value=True):
            with self.assertRaisesRegex(ValueError,'exactly one'):select_pool(system,'corex',Path(tmp))

    def test_running_pod_and_session_without_compute_event_are_insufficient(self):
        system=Mock();execution=Mock(id='a',url='http://runtime:5012')
        system.get.side_effect=[{'status':{'phase':'Running','podRef':{'name':'pod','uid':'uid'}}},
                               {'metadata':{'uid':'uid'},'status':{'containerStatuses':[{'name':'worker','state':{'running':{}}}]}}]
        system.kube.return_value='DEMO_EVENT {"stage":"plan"}\n'
        self.assertIsNone(computing(system,execution))

    def handoff_fixture(self):
        system=Mock();system.namespace='demo'
        objects={('acceleratorworkload','A'):{'metadata':{'uid':'A-uid'},'status':{'phase':'Succeeded','podRef':{'name':'A-pod','uid':'A-pod-uid'},'allocationRef':'A-lease'}},
                 ('acceleratorworkload','B'):{'metadata':{'uid':'B-uid'},'status':{'phase':'Running','podRef':{'name':'B-pod','uid':'B-pod-uid'}}},
                 ('pod','A-pod'):{'metadata':{'uid':'A-pod-uid'},'status':{'containerStatuses':[{'name':'worker','state':{'terminated':{'finishedAt':'2026-12-10T12:00:00Z'}}}]}},
                 ('pod','B-pod'):{'metadata':{'uid':'B-pod-uid'},'status':{'containerStatuses':[{'name':'worker','state':{'running':{'startedAt':'2026-12-10T12:00:04Z'}}}]}},
                 ('acceleratorlease','A-lease'):{'metadata':{'name':'A-lease'},'spec':{'owner':{'uid':'A-uid'}},'status':{'phase':'Released'}}}
        system.get.side_effect=lambda kind,name,namespace:objects[kind,name]
        return system,objects,Mock(id='A'),Mock(id='B')

    def test_handoff_is_observed_while_B_is_running_before_scene_finishes(self):
        system,objects,a,b=self.handoff_fixture()
        transition=handoff(system,a,b)
        self.assertEqual(transition['waiterStartedAt'],'2026-12-10T12:00:04Z')
        self.assertEqual(transition['ownerLease']['status']['phase'],'Released')
        self.assertEqual(objects['acceleratorworkload','B']['status']['phase'],'Running')

    def test_handoff_waits_for_worker_start_and_the_owners_lease_release(self):
        system,objects,a,b=self.handoff_fixture();lease=objects['acceleratorlease','A-lease']
        lease['status']['phase']='Active';self.assertIsNone(handoff(system,a,b))
        lease['status']['phase']='Released';objects['pod','B-pod']['status']['containerStatuses'][0]['state']={'waiting':{}}
        self.assertIsNone(handoff(system,a,b))

    def test_handoff_rejects_overlapping_workers_or_a_replaced_lease_owner(self):
        system,objects,a,b=self.handoff_fixture()
        objects['pod','B-pod']['status']['containerStatuses'][0]['state']['running']['startedAt']='2026-12-10T11:59:59Z'
        with self.assertRaisesRegex(ValueError,'overlap'):handoff(system,a,b)
        objects['pod','B-pod']['status']['containerStatuses'][0]['state']['running']['startedAt']='2026-12-10T12:00:04Z'
        objects['acceleratorlease','A-lease']['spec']['owner']['uid']='another-owner'
        with self.assertRaisesRegex(ValueError,'UID changed'):handoff(system,a,b)


if __name__=='__main__':unittest.main()
