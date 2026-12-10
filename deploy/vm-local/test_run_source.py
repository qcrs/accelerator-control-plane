"""Source compilation must succeed before any existing executable is submitted."""
import unittest
from unittest.mock import patch

import run_source


class SourceTaskTests(unittest.TestCase):
    def test_failed_compilation_never_submits_an_old_image(self):
        with patch.object(run_source, 'record'), \
             patch.object(run_source, 'build_workloads', side_effect=RuntimeError('compiler failed')), \
             patch.object(run_source, 'run_cli') as submit:
            with self.assertRaisesRegex(RuntimeError, 'compiler failed'):
                run_source.main(['image', '--backend', 'corex'])
            submit.assert_not_called()

    def test_prebuilt_api_probe_cannot_be_presented_as_source_compilation(self):
        with patch.object(run_source, 'build_workloads') as build, \
             patch.object(run_source, 'run_cli') as submit:
            with self.assertRaisesRegex(SystemExit, 'API probes'):
                run_source.main(['api', '--backend', 'mlu'])
            build.assert_not_called()
            submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
