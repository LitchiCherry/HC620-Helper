import fcntl
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'app/diskserver'))
from server import SharedOperationLock
from integration import legacy_worker_pid
from gc_engine import NativeGC

class IntegrationTests(unittest.TestCase):
    def test_shared_lock_excludes_other_file_descriptors_and_releases_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path=str(Path(directory)/'operation.lock')
            lock=SharedOperationLock(path)
            with self.assertRaises(ValueError):
                with lock:
                    with open(path,'r+') as file:
                        with self.assertRaises(BlockingIOError):fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    raise ValueError('simulated GC error')
            with open(path,'r+') as file:
                fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
                fcntl.flock(file,fcntl.LOCK_UN)
            with lock:pass

    def test_legacy_guard_does_not_confuse_combined_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            proc=Path(directory)
            (proc/'123').mkdir();(proc/'123/cmdline').write_bytes(b'python3\0/vol1/@appstore/hc620bind/diskserver/server.py\0')
            self.assertIsNone(legacy_worker_pid(directory))
            (proc/'456').mkdir();(proc/'456/cmdline').write_bytes(b'python3\0/vol1/@appstore/zonemonitor/server/server.py\0')
            self.assertEqual(legacy_worker_pid(directory),456)
        with patch.dict(os.environ,{'HM_INTEGRATED':'1'}),patch('gc_engine.inspect_kernel',return_value={'allowed':True}),patch('integration.legacy_worker_pid',return_value=456):
            ops=NativeGC(lambda:[],lambda _:None)
            self.assertFalse(ops.safety()['allowed'])
            with self.assertRaises(ValueError):ops.require_safe()

class DiskOrderTests(unittest.TestCase):
    def test_order_persists_restart_and_failed_write_retains_previous(self):
        from server import Monitor
        with tempfile.TemporaryDirectory() as directory:
            monitor=Monitor(directory,fixture=True)
            self.assertEqual(monitor.view()['disk_order'],[])
            monitor.set_disk_order(['disk2','offline','disk1'])
            monitor.logs.close()
            restored=Monitor(directory,fixture=True)
            self.assertEqual(restored.view()['disk_order'],['disk2','offline','disk1'])
            with patch('server.atomic_json',side_effect=OSError('disk full')):
                with self.assertRaises(OSError):restored.set_disk_order(['disk1','disk2'])
            self.assertEqual(restored.disk_order,['disk2','offline','disk1'])
            restored.logs.close()

    def test_invalid_order_rejected_before_writing(self):
        from server import validate_disk_order
        for value in [None,{},'disk1',['same','same'],['../etc'],[7],['x'*65],['disk'+str(i) for i in range(129)]]:
            with self.subTest(value=str(value)[:30]):
                with self.assertRaises(ValueError):validate_disk_order(value)
        self.assertEqual(validate_disk_order([]),[])
