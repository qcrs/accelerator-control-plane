import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch

import serverctl
import install as server_install


class ServerTests(unittest.TestCase):
    def test_sdk_library_without_a_real_character_device_is_waiting_not_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'pretend-device';path.write_text('not a device')
            cfg={'backend':'corex','deviceGlobs':[str(path)],'nativeLibrary':'/native/libcuda.so.1'}
            library=Mock()
            with patch.object(serverctl.ctypes,'CDLL',return_value=library):value=serverctl.probe(cfg)
            self.assertEqual(value['state'],'WAITING_FOR_DEVICE');self.assertFalse(value['nativeComputationValidated'])
            self.assertEqual(value['deviceNodes'],[]);library.cuInit.assert_not_called()

    def test_failed_native_initialization_does_not_start_a_runtime(self):
        cfg={'backend':'mlu','nativeLibrary':'/native/libcndrv.so'};library=Mock();library.cnInit.return_value=19
        with patch.object(serverctl,'device_nodes',return_value=['/dev/cambricon_dev0']),patch.object(serverctl.ctypes,'CDLL',return_value=library):
            value=serverctl.probe(cfg)
        self.assertEqual(value['state'],'DRIVER_OR_DEVICE_NOT_READY');self.assertNotIn('deviceCount',value)

    def test_native_probe_environment_cannot_inherit_remote_or_preload_bindings(self):
        cfg={'root':'/server','sdkRoot':'/native','backend':'mlu','dockerSocket':'/run/own.sock'}
        with patch.dict(serverctl.os.environ,{'MLU_REMOTE_HOST':'other','COREX_REMOTE_HOST':'other','LD_PRELOAD':'shim.so'}):env=serverctl.environment(cfg)
        self.assertNotIn('MLU_REMOTE_HOST',env);self.assertNotIn('COREX_REMOTE_HOST',env);self.assertNotIn('LD_PRELOAD',env)
        self.assertEqual(env['DOCKER_HOST'],'unix:///run/own.sock')

    def test_driver_actions_reject_a_different_machine_before_running_dkms(self):
        with patch.object(serverctl.os,'geteuid',return_value=0),patch.object(serverctl.socket,'gethostname',return_value='holding-host'),patch.object(serverctl,'run') as run:
            with self.assertRaisesRegex(ValueError,'different guest'):serverctl.build_driver({'expectedHostname':'new-guest'})
        run.assert_not_called()

    def test_config_must_identify_a_server_role(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'config.json';path.write_text(json.dumps({'role':'client','backend':'corex'}))
            with self.assertRaisesRegex(ValueError,'Not a Runtime'):serverctl.read_config(path)

    def test_stale_archive_cannot_reintroduce_client_images(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'images').mkdir()
            cfg={'serverImage':'runtime:v1','sdkBuilderImage':'sdk:v1'}
            inventory=[{'tag':tag} for tag in cfg.values()]
            (root/'images/inventory.json').write_text(json.dumps(inventory))
            for tags,valid in [(['runtime:v1','sdk:v1','client:v1'],False),(['runtime:v1','sdk:v1'],True)]:
                content=json.dumps([{'RepoTags':[tag]} for tag in tags]).encode()
                with tarfile.open(root/'images/runtime-and-algorithms.tar','w') as archive:
                    item=tarfile.TarInfo('manifest.json');item.size=len(content);archive.addfile(item,io.BytesIO(content))
                if valid:self.assertEqual(server_install.image_inventory(root,cfg),inventory)
                else:
                    with self.assertRaisesRegex(ValueError,'archive differs'):server_install.image_inventory(root,cfg)

    def test_server_inventory_rejects_client_workload_images(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'images').mkdir()
            (root/'images/inventory.json').write_text(json.dumps([{'tag':'runtime:v1'},{'tag':'client:v1'}]))
            with self.assertRaisesRegex(ValueError,'only its Runtime and SDK builder'):
                server_install.image_inventory(root,{'serverImage':'runtime:v1','sdkBuilderImage':'sdk:v1'})


if __name__=='__main__':unittest.main()
