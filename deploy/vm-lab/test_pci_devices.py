import json
from pathlib import Path
import resource
import tempfile
import unittest
from unittest.mock import patch

import pci_devices
import vmctl


class PCITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.sys=self.root/'sys';self.dev=self.root/'dev'
        self.pci=self.sys/'bus/pci/devices';self.pci.mkdir(parents=True)
        (self.sys/'class/iommu/smmu0').mkdir(parents=True)
        self.group=self.sys/'kernel/iommu_groups/18';(self.group/'devices').mkdir(parents=True)
        (self.dev/'vfio').mkdir(parents=True)
        for name in ['18','vfio']:(self.dev/'vfio'/name).touch()
        self.address='0000:81:00.0';self.card=self.add_device(self.address)
        binding=self.root/'bindings.local.json'
        binding.write_text(json.dumps(dict(schemaVersion=1,devices={'accelerator':{'bdf':self.address}})))
        self.cfg=dict(devicePassthrough=True,pciBindings=str(binding),memoryMiB=128,
                      pciDevices=[dict(id='accelerator',vendor='1e3e',device='0002',pciClass='120000')])

    def add_device(self,address,driver='vfio-pci',vendor='0x1e3e',device='0x0002',pci_class='0x120000'):
        path=self.pci/address;path.mkdir()
        for name,value in [('vendor',vendor),('device',device),('class',pci_class),('reset_method','bus')]:
            (path/name).write_text(value)
        target=self.sys/'bus/pci/drivers'/driver;target.mkdir(parents=True,exist_ok=True)
        (path/'driver').symlink_to(target,target_is_directory=True)
        (path/'iommu_group').symlink_to(self.group,target_is_directory=True)
        (self.group/'devices'/address).symlink_to(path,target_is_directory=True)
        return path

    def inspect(self,**kwargs):
        return pci_devices.inspect(self.cfg,sysfs=self.sys,devfs=self.dev,check_access=False,**kwargs)

    def test_valid_assignment_keeps_exact_selected_address_and_never_changes_files(self):
        before={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file() and not p.is_symlink()}
        result=self.inspect()
        self.assertTrue(result['ready'])
        self.assertEqual(pci_devices.qemu_arguments(result),['-device','vfio-pci,host=0000:81:00.0,id=passthrough-accelerator,bus=pcie.0'])
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file() and not p.is_symlink()})

    def test_missing_host_iommu_and_real_group_block_attachment(self):
        (self.sys/'class/iommu/smmu0').rmdir();(self.card/'iommu_group').unlink()
        result=self.inspect()
        self.assertFalse(result['ready'])
        with self.assertRaisesRegex(ValueError,'SMMU'):pci_devices.qemu_arguments(result)

    def test_native_driver_requires_separate_explicit_operator_action(self):
        (self.card/'driver').unlink();target=self.sys/'bus/pci/drivers/iluvatar';target.mkdir()
        (self.card/'driver').symlink_to(target,target_is_directory=True)
        self.assertFalse(self.inspect()['ready'])
        self.assertTrue(self.inspect(require_vfio=False)['ready'])
        self.assertEqual((self.card/'driver').resolve().name,'iluvatar')

    def test_wrong_card_or_a_network_card_cannot_match_the_requirement(self):
        (self.card/'vendor').write_text('0x19e5');(self.card/'class').write_text('0x020000')
        self.assertFalse(self.inspect()['ready'])

    def test_another_endpoint_in_the_same_group_is_rejected_even_if_bound_to_vfio(self):
        self.add_device('0000:84:00.0',vendor='0xcabc',device='0x0370')
        result=self.inspect()
        self.assertFalse(result['ready'])
        self.assertTrue(any('another unassigned device' in error for error in result['errors']))

    def test_pci_bridge_is_reported_and_group_ioctl_remains_the_final_check(self):
        self.add_device('0000:80:00.0',driver='pcieport',vendor='0x19e5',device='0xa120',pci_class='0x060400')
        self.assertTrue(self.inspect()['ready'])
        with patch.object(pci_devices.os,'access',return_value=True),patch.object(pci_devices,'vfio_group_status',return_value=dict(viable=False,containerSet=False)),patch.object(pci_devices.resource,'getrlimit',return_value=(resource.RLIM_INFINITY,resource.RLIM_INFINITY)):
            value=pci_devices.inspect(self.cfg,sysfs=self.sys,devfs=self.dev)
        self.assertFalse(value['ready'])

    def test_a_vf_cannot_substitute_for_a_whole_card(self):
        (self.card/'physfn').symlink_to(self.card,target_is_directory=True)
        self.assertFalse(self.inspect()['ready'])

    def test_missing_local_binding_is_not_silently_replaced_by_auto_discovery(self):
        Path(self.cfg['pciBindings']).unlink()
        self.assertFalse(self.inspect()['ready'])

    def test_an_owned_vfio_group_cannot_be_reused_by_a_second_vm(self):
        with patch.object(pci_devices.os,'access',return_value=True),patch.object(pci_devices,'vfio_group_status',return_value=dict(viable=True,containerSet=True)),patch.object(pci_devices.resource,'getrlimit',return_value=(resource.RLIM_INFINITY,resource.RLIM_INFINITY)):
            result=pci_devices.inspect(self.cfg,sysfs=self.sys,devfs=self.dev)
        self.assertTrue(any('already owned' in error for error in result['errors']))

    def test_unsafe_noiommu_mode_is_not_accepted(self):
        path=self.sys/'module/vfio/parameters/enable_unsafe_noiommu_mode';path.parent.mkdir(parents=True);path.write_text('Y')
        self.assertFalse(self.inspect()['ready'])

    def test_failed_preflight_never_launches_or_stops_any_vm(self):
        report=dict(devices=[],errors=['No SMMU'])
        with patch.object(vmctl,'config',return_value=self.cfg),patch.object(vmctl,'state',return_value={}),patch.object(vmctl,'running',return_value=False),patch.object(vmctl,'device_plan',return_value=report),patch.object(vmctl,'check_kvm') as kvm,patch.object(vmctl.subprocess,'run') as run:
            with self.assertRaisesRegex(ValueError,'No SMMU'):vmctl.start()
        run.assert_not_called();kvm.assert_not_called()

    def test_detached_boot_is_an_explicit_mode(self):
        Path(self.cfg['pciBindings']).unlink()
        result=vmctl.device_plan(self.cfg,without_devices=True)
        self.assertTrue(result['explicitDetachedBoot'])
        self.assertEqual(pci_devices.qemu_arguments(result),[])

    def test_a_running_vm_cannot_silently_switch_to_another_local_card(self):
        Path(self.cfg['pciBindings']).write_text(json.dumps(dict(schemaVersion=1,devices={'accelerator':{'bdf':'0000:84:00.0'}})))
        self.cfg['name']='test-vm'
        with patch.object(vmctl,'config',return_value=self.cfg),patch.object(vmctl,'state',return_value=dict(pciDevices=[dict(id='accelerator',bdf=self.address)])),patch.object(vmctl,'running',return_value=True),patch.object(vmctl.subprocess,'run') as run:
            with self.assertRaisesRegex(SystemExit,'different physical devices'):vmctl.start()
        run.assert_not_called()


if __name__=='__main__':unittest.main()
