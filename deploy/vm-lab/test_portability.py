"""Host adapter and bundle validation, using temporary assets only."""
import contextlib
import io
import json
import os
from pathlib import Path
import platform
import tempfile
import unittest
from unittest.mock import patch

import platformctl
import settings
import transfer
import vmctl


class PortabilityTests(unittest.TestCase):
    def test_configured_runtime_forwards_do_not_change_the_legacy_ssh_only_default(self):
        cfg={'sshHost':'127.0.0.1','sshPort':2223}
        self.assertEqual(vmctl.tcp_forwards(cfg),[('127.0.0.1',2223,22)])
        cfg['tcpForwards']=[{'hostPort':65151,'guestPort':50051}]
        self.assertEqual(vmctl.tcp_forwards(cfg)[1],('127.0.0.1',65151,50051))
        cfg['tcpForwards'].append({'hostPort':2223,'guestPort':50052})
        with self.assertRaisesRegex(ValueError,'Duplicate'):vmctl.tcp_forwards(cfg)
    def test_vm_paths_are_relative_to_selected_config_not_checkout(self):
        with tempfile.TemporaryDirectory(prefix='vm moved ') as folder:
            root=Path(folder)
            path=root/'vm-config.json'
            path.write_text(json.dumps(dict(name='different-node',disk='system.qcow2',sshKey='keys/id',
                                           qemu='tools/qemu',libraryPath='lib:other/lib',extraDisks=[{'file':'data.qcow2'}],sshUser='operator')))
            with patch.object(settings,'CONFIG',path),patch.object(settings,'LAB',root):
                cfg=settings.config()
            self.assertEqual(cfg['disk'],str(root/'system.qcow2'))
            self.assertEqual(cfg['extraDisks'][0]['file'],str(root/'data.qcow2'))
            self.assertEqual(cfg['libraryPath'],str(root/'lib')+':'+str(root/'other/lib'))
            self.assertEqual(settings.guest_root(cfg),'/home/operator/accelerator-platform-local')

    def test_server_default_needs_no_vm_credentials_or_result_sync(self):
        with patch.object(platformctl,'require_vm',side_effect=AssertionError('VM dependency')), \
             patch.object(platformctl,'refresh_credentials',side_effect=AssertionError('VM credentials')), \
             patch.object(platformctl,'sync_results',side_effect=AssertionError('result mirror')), \
             patch.object(platformctl,'server_config',return_value=Path('/independent/server.json')), \
             patch.object(platformctl.subprocess,'call',return_value=0) as call:
            self.assertEqual(platformctl.server([]),0)
        self.assertEqual(call.call_args.args[0][-4:],['observe','all','--source','direct'])

    def test_live_vm_export_refused_without_touching_disks(self):
        cfg=dict(name='other-vm',disk='/untouched/system.qcow2')
        with tempfile.TemporaryDirectory() as folder,patch.object(transfer,'config',return_value=cfg), \
             patch.object(transfer,'state',return_value={}),patch.object(transfer,'running',return_value=True), \
             patch.object(transfer.subprocess,'run') as run:
            destination=Path(folder)/'export'
            with self.assertRaisesRegex(ValueError,'VM is running'):transfer.export_vm(destination)
            self.assertFalse(destination.exists())
            transfer.export_vm(destination,dry_run=True)
            self.assertFalse(destination.exists())
        run.assert_not_called()

    def test_corrupt_bundle_rejected_before_import(self):
        with tempfile.TemporaryDirectory() as folder:
            bundle=Path(folder)
            (bundle/'system.qcow2').write_bytes(b'original')
            (bundle/'vm-template.json').write_text(json.dumps({'disk':'system.qcow2'}))
            manifest=dict(schemaVersion=1,architecture=platform.machine(),files={p.name:transfer.sha(p) for p in bundle.iterdir()})
            (bundle/'VM_BUNDLE.json').write_text(json.dumps(manifest))
            transfer.validate_bundle(bundle)
            (bundle/'system.qcow2').write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError,'checksum'):transfer.validate_bundle(bundle)

    def test_bundle_cannot_reference_an_original_host_path(self):
        with tempfile.TemporaryDirectory() as folder:
            bundle=Path(folder)
            (bundle/'vm-template.json').write_text(json.dumps({'disk':'/original/host/disk.qcow2'}))
            manifest=dict(schemaVersion=1,architecture=platform.machine(),files={'vm-template.json':transfer.sha(bundle/'vm-template.json')})
            (bundle/'VM_BUNDLE.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,'Unchecked VM asset'):transfer.validate_bundle(bundle)

    def test_physical_card_requirements_are_portable_but_source_bindings_are_not(self):
        with tempfile.TemporaryDirectory() as folder:
            bundle=Path(folder);(bundle/'system.qcow2').write_bytes(b'fixture')
            cfg=dict(disk='system.qcow2',devicePassthrough=True,pciDevices=[dict(id='accelerator',vendor='cabc',device='0370',pciClass='120000')],pciBindings='pci-bindings.local.json')
            (bundle/'vm-template.json').write_text(json.dumps(cfg))
            manifest=dict(schemaVersion=1,architecture=platform.machine(),files={p.name:transfer.sha(p) for p in bundle.iterdir()})
            (bundle/'VM_BUNDLE.json').write_text(json.dumps(manifest))
            transfer.validate_bundle(bundle)
            (bundle/'pci-bindings.local.json').write_text(json.dumps({'sourceHost':'should never be copied'}))
            manifest['files']['pci-bindings.local.json']=transfer.sha(bundle/'pci-bindings.local.json')
            (bundle/'VM_BUNDLE.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,'destination-local PCI'):transfer.validate_bundle(bundle)

    def test_shared_host_filesystems_are_rejected_before_creating_an_export_directory(self):
        cfg=dict(name='test',disk='/untouched/disk',hostFilesystemSharing=True)
        with tempfile.TemporaryDirectory() as folder,patch.object(transfer,'config',return_value=cfg),patch.object(transfer,'state',return_value={}),patch.object(transfer,'running',return_value=False):
            target=Path(folder)/'bundle'
            with self.assertRaisesRegex(ValueError,'host filesystem'):transfer.export_vm(target)
            self.assertFalse(target.exists())


if __name__=='__main__':unittest.main()
