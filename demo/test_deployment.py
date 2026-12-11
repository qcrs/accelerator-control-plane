"""Configuration tests; fixtures are never used as hardware acceptance evidence."""
import copy
import unittest
from unittest.mock import patch

from .deployment import COMPATIBILITY_LABEL, observation_url, render, split_address
from .runner import runtime_env, workload
from .system import observe_target


def fixture(backends=('corex',)):
    template = {'namespace': 'test', 'backends': {}}
    items = []
    for b in backends:
        template['backends'][b] = dict(image=b+'-app:base', clientImage=b+'-client:v1')
        items += [dict(kind='AcceleratorProvider', metadata={'name': b}, spec={'driver': b+'-remote', 'clientRuntime': {'image': b+'-client:v1'}}),
                  dict(kind='AcceleratorPool', metadata={'name': b}, spec={'providerRef': {'name': b}, 'location': 'Remote', 'remote': {}}),
                  dict(kind='AcceleratorEndpoint', metadata={'name': b+'-a'}, spec={'poolRef': {'name': b}, 'address': b+'.example.test:12345',
                       'runtime': {'driver': b+'-remote', 'version': 'sdk-v1', 'apiVersion': '1'}, 'parameters': {'observationPort': '23456'}})]
    return template, dict(apiVersion='v1', kind='List', items=items)


class DeploymentTests(unittest.TestCase):
    def test_single_backend_and_generated_placement_select_the_actual_pool(self):
        for backend in ('corex', 'mlu'):
            with self.subTest(backend=backend):
                template, registry = fixture((backend,))
                cfg, generated = render(template, registry)
                self.assertEqual(list(cfg['backends']), [backend])
                bc = cfg['backends'][backend]
                self.assertEqual(bc['computeEndpoint'], backend+'.example.test:12345')
                self.assertEqual(bc['observationURL'], 'http://'+backend+'.example.test:23456/v1/observation')
                self.assertEqual(bc['poolSelector']['matchLabels'][COMPATIBILITY_LABEL], generated['items'][1]['metadata']['labels'][COMPATIBILITY_LABEL])
                system = type('System', (), {'config': cfg, 'namespace': 'test'})()
                self.assertEqual(workload(system, backend, 'image', 'smoke', 'run', 'pvc')['spec']['placement']['poolSelector'], bc['poolSelector'])
                self.assertNotIn('labels', registry['items'][1]['metadata'])

    def test_same_backend_multiple_machines_and_ports(self):
        template, registry = fixture()
        extra = copy.deepcopy(registry['items'][-1])
        extra['metadata']['name'] = 'corex-b'
        extra['spec']['address'] = '[2001:db8::7]:35001'
        extra['spec']['parameters']['observationPort'] = '45001'
        registry['items'].append(extra)
        cfg, _ = render(template, registry)
        bc = cfg['backends']['corex']
        self.assertEqual(bc['endpointNames'], ['corex-a', 'corex-b'])
        self.assertEqual(bc['targets'][1]['observationURL'], 'http://[2001:db8::7]:45001/v1/observation')
        self.assertEqual(runtime_env('corex', extra['spec']['address'])['COREX_REMOTE_HOST'], '2001:db8::7')

    def test_mixed_backend_addresses_are_independent(self):
        cfg, _ = render(*fixture(('corex', 'mlu')))
        self.assertNotEqual(cfg['backends']['corex']['abiProfile'], cfg['backends']['mlu']['abiProfile'])

    def test_incompatible_endpoints_fail_before_any_execution(self):
        template, registry = fixture()
        second = copy.deepcopy(registry['items'][-1])
        second['metadata']['name'] = 'corex-b'
        second['spec']['runtime']['version'] = 'incompatible-sdk'
        registry['items'].append(second)
        with self.assertRaisesRegex(ValueError, 'incompatible'):render(template, registry)

    def test_missing_or_mismatched_provider_is_rejected(self):
        template, registry = fixture()
        registry['items'][0]['spec']['clientRuntime']['image'] = 'wrong-client:v2'
        with self.assertRaisesRegex(ValueError, 'client image'):render(template, registry)

    def test_invalid_addresses_and_observation_ports(self):
        for address in ('host', 'host:0', 'host:65536', 'http://host:123', 'a@host:1', '2001:db8::7:123', 'host:3/path', 'host:4\n'):
            with self.subTest(address=address), self.assertRaises(ValueError):split_address(address)
        with self.assertRaises(ValueError):observation_url('host:1', 'not-a-port')

    def test_offline_target_does_not_hide_healthy_target(self):
        def read(url):
            if 'offline' in url:raise OSError('unreachable')
            return dict(collectedAt=1, data=dict(driver='mlu-remote', healthy=True, activeSessions=0, cleanupErrors=0, capacity=1))
        with patch('demo.system.observe', side_effect=read):
            rows = [observe_target(dict(id=name, backend='mlu', observationURL='http://'+name)) for name in ('offline', 'healthy')]
        self.assertEqual([r['health'] for r in rows], ['Unknown', 'Healthy'])
        self.assertEqual(rows[0]['sessions'], 'Unknown')


if __name__ == '__main__':unittest.main()
