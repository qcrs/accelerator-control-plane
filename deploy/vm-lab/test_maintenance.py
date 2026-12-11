import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import maintenance


class MaintenanceTests(unittest.TestCase):
    def profile(self,root):
        return dict(receipt=str(root/'receipt.json'),clientConfig='/client.json',
                    servers=[dict(backend='corex',vmConfig='/corex.json'),dict(backend='mlu',vmConfig='/mlu.json')],
                    hostRuntimes=[dict(backend='corex'),dict(backend='mlu')])

    def test_prepare_defaults_to_a_plan_and_cannot_drain_stop_or_reboot(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=self.profile(Path(folder))
            with patch.object(maintenance,'vm_state',return_value={'running':True}),patch.object(maintenance,'resource_state',return_value={'replicas':1}),patch.object(maintenance,'validate_selection',return_value='native'),patch.object(maintenance,'lifecycle') as lifecycle,patch.object(maintenance,'run') as run:
                plan=maintenance.prepare(profile)
            self.assertFalse(plan['execute']);self.assertFalse(plan['PCIRebinding']);self.assertFalse(plan['hostReboot'])
            self.assertFalse(Path(profile['receipt']).exists());lifecycle.assert_not_called();run.assert_not_called()

    def test_wrong_card_is_rejected_before_any_remote_or_kubernetes_mutation(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=self.profile(Path(folder))
            with patch.object(maintenance,'vm_state',return_value={'running':True}),patch.object(maintenance,'validate_selection',side_effect=ValueError('wrong card')),patch.object(maintenance,'lifecycle') as lifecycle,patch.object(maintenance,'kube') as kube:
                with self.assertRaisesRegex(ValueError,'wrong card'):maintenance.prepare(profile,True)
            record=json.loads(Path(profile['receipt']).read_text());self.assertFalse(record['readyForBIOS'])
            lifecycle.assert_not_called();kube.assert_not_called()

    def test_a_stopped_client_without_a_drain_receipt_cannot_be_declared_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=self.profile(Path(folder))
            with patch.object(maintenance,'vm_state',return_value={'running':False}),patch.object(maintenance,'validate_selection',return_value='native'),patch.object(maintenance,'resource_state',return_value={'replicas':1}),patch.object(maintenance,'kube') as kube:
                with self.assertRaisesRegex(ValueError,'verified drain receipt'):maintenance.prepare(profile,True)
            self.assertFalse(json.loads(Path(profile['receipt']).read_text())['readyForBIOS']);kube.assert_not_called()

    def test_after_reboot_check_is_read_only_and_does_not_activate_hardware(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=self.profile(Path(folder));Path(profile['receipt']).write_text(json.dumps({'bootIdBefore':'old-boot'}))
            with patch.object(maintenance,'boot_id',return_value='new-boot'),patch.object(maintenance,'selection_plan',return_value={'ready':True,'devices':[]}),patch.object(maintenance,'run') as run:
                value=maintenance.check_after_reboot(profile)
            self.assertTrue(value['readyForNextReview']);self.assertTrue(value['explicitActivationAuthorizationRequired'])
            self.assertFalse(value['driverBindingPerformed']);self.assertFalse(value['VMsStarted']);run.assert_not_called()

    def test_host_runtime_image_mismatch_blocks_scaling(self):
        target=dict(resource='deployment/selected-runtime',namespace='selected',expectedImage='our-runtime:v1')
        other=dict(spec=dict(template=dict(spec=dict(containers=[dict(image='someone-else:v1')]))))
        with patch.object(maintenance,'kube',return_value=json.dumps(other)) as kube:
            with self.assertRaisesRegex(ValueError,'does not match'):maintenance.resource_state({},target)
        self.assertEqual(kube.call_count,1)

    def test_a_stale_completed_receipt_does_not_hide_a_restarted_host_runtime(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=self.profile(Path(folder));Path(profile['receipt']).write_text(json.dumps(dict(readyForBIOS=True)))
            with patch.object(maintenance,'vm_state',return_value={'running':False}),patch.object(maintenance,'resource_state',return_value=dict(replicas=1,livePods=['running'])):
                with self.assertRaisesRegex(ValueError,'host Runtime restarted'):maintenance.prepare(profile,True)


if __name__=='__main__':unittest.main()
