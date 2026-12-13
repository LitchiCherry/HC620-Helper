import copy
import errno
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'app/diskserver'))
from server import Monitor, summary
from gc_engine import NativeGC, GC, GC_RANGE, CHECKPOINT, zone_range, verify_result


def row(empty=False):
    return dict(index=10,start=40960,len=4096,capacity=4096,wp=40960 if empty else 45056,
                type=2,cond=1 if empty else 14,current=False,state='empty' if empty else 'invalid',
                valid_bytes=0 if empty else 4096,invalid_bytes=0 if empty else 511*4096,
                unwritten_bytes=512*4096 if empty else 0)


GEOMETRY=dict(main_sector=0,total_segs=100,blocks_seg=512,segs_sec=1,uuid='test-uuid')
STATS=dict(gc_calls=0,gc_thread=0,reclaimed_segments=0,gc_segments=0,bg_segments=0,
           current_sec=100,mounted_sec=25,checkpoint_health='Good',current_segments=list(range(6)),current_segments_complete=True)


class FakeOps:
    def __init__(self,engine):
        self.engine=engine;self.calls=[];self.checkpoints=0;self.opens=0;self.closes=0;self.count=0
        self.error=None;self.readonly=False;self.changed=False;self.migrate=True
    def safety(self):return dict(allowed=True,status='fixed',label='test',reason='mock',evidence={})
    def require_safe(self):
        if not self.safety()['allowed']:raise ValueError('未确认修复')
    def same_disk(self,disk,fd=None):
        if self.changed:raise ValueError('设备身份变化')
    def stats(self,name):
        return dict(STATS,gc_calls=self.count,reclaimed_segments=128 if self.count and self.migrate and not self.error else 0)
    def open(self,disk):
        if self.readonly:raise ValueError('只读文件系统')
        self.opens+=1;return 7
    def collect(self,fd,target_range=None):
        # The durable journal must precede every kernel operation.
        saved=json.loads(self.engine.path.read_text())
        assert saved['state']=='collecting'
        assert saved['kernel_range_blocks']==(list(target_range) if target_range else None)
        self.calls.append(target_range);self.count+=1
        if self.error:raise OSError(self.error,'simulated kernel result')
    def checkpoint(self,fd):self.checkpoints+=1
    def close(self,fd):self.closes+=1


class GCTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.m=Monitor(self.temp.name);self.e=self.m.gc
        self.disk=dict(id='disk1',name='fake',device='/dev/fake',label='Ext',session_inode=1,
                       supported=True,has_f2fs=True,stable_identity=True,mounts=['/test'])
        self.m.disks={'disk1':dict(self.disk,stats=STATS)}
        self.ops=FakeOps(self.e);self.e.ops=self.ops
        self.pre_row=row()
        self.map_calls=0
        def capture(key,disk):
            self.map_calls+=1
            r=row(True) if self.ops.count and self.ops.migrate and not self.ops.error else copy.deepcopy(self.pre_row)
            self.m.maps[key]=dict(rows=[r],summary=summary([r]),geometry=dict(GEOMETRY))
            self.m.jobs[key].update(state='done',progress=100,done=100,total=100)
        self.m.collect_map=capture
    def tearDown(self):self.m.logs.close();self.temp.cleanup()
    def start(self,scope='zone'):
        self.e.request('disk1',scope,10 if scope=='zone' else None,30,'1000')
        return self.e.queue.get_nowait()

    def test_disallowed_kernel_rejects_both_modes_before_queue(self):
        with patch.object(self.ops,'safety',return_value={'allowed':False}):
            for scope in ('disk','zone'):
                with self.assertRaises(ValueError):self.start(scope)
        self.assertEqual(self.ops.calls,[])
        self.assertTrue(self.e.queue.empty())

    def test_shutdown_during_gc_finishes_checkpoint_and_verification(self):
        task,disk=self.start('disk')
        original=self.ops.collect
        def stop_after_call(*args):
            original(*args)
            self.m.stop.set()
        self.ops.collect=stop_after_call
        self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),1)
        self.assertEqual(self.ops.checkpoints,1)
        self.assertEqual(self.map_calls,2)
        self.assertEqual(task['state'],'done')

    def batch(self):
        def capture(key,disk):
            self.map_calls+=1
            rows=[dict(row(self.ops.count>=2),index=n,start=40960+(n-10)*4096,wp=(40960+(n-10)*4096 if self.ops.count>=2 else 45056+(n-10)*4096)) for n in (10,11)]
            self.m.maps[key]=dict(rows=rows,summary=summary(rows),geometry=dict(GEOMETRY))
            self.m.jobs[key].update(state='done',progress=100,done=100,total=100)
        self.m.collect_map=capture
        self.e.request('disk1','zones',[11,10,10],30,'1000')
        return self.e.queue.get_nowait()

    def test_batch_is_deduplicated_sequential_checkpointed_and_verified(self):
        task,disk=self.batch()
        def collect(fd,target_range=None):
            self.assertEqual(self.ops.checkpoints,len(self.ops.calls))
            self.ops.calls.append(target_range);self.ops.count+=1
        self.ops.collect=collect
        self.e.execute(task,disk)
        self.assertEqual(self.ops.calls,[(5120,511),(5632,511)])
        self.assertEqual(self.ops.checkpoints,2)
        self.assertEqual(task['batch_done'],2)
        self.assertEqual([r['code'] for r in task['batch_results']],['reset','reset'])
        self.assertEqual(self.map_calls,2)
        self.assertEqual(task['state'],'done')

    def test_batch_stop_finishes_current_checkpoint_without_next_zone(self):
        task,disk=self.batch();original=self.ops.collect
        def collect(*args):
            original(*args);task['stop_requested']=True
        self.ops.collect=collect;self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),1);self.assertEqual(self.ops.checkpoints,1)
        self.assertEqual(task['batch_results'][1]['code'],'not_started')

    def test_batch_missing_zone_skips_and_keeps_other_requests(self):
        task,disk=self.batch();task['zones']=[999,10]
        self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),1)
        self.assertEqual(task['batch_results'][0]['code'],'skipped')
        self.assertEqual(task['batch_done'],2)

    def test_batch_hard_error_stops_remaining_requests(self):
        task,disk=self.batch();self.ops.error=errno.EIO
        self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),1)
        self.assertEqual(task['state'],'error')
        self.assertEqual(task['batch_results'][1]['code'],'not_started')

    def test_batch_checkpoint_failure_never_starts_next_zone(self):
        task,disk=self.batch()
        with patch.object(self.ops,'checkpoint',side_effect=OSError(errno.EIO,'checkpoint failure')):
            with self.assertLogs(level='ERROR'):self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),1)
        self.assertEqual(task['state'],'error')
        self.assertEqual([r['code'] for r in task['batch_results']],['unverified','not_started'])

    def test_disk_budget_minute_options_accepted_and_invalid_rejected(self):
        for seconds in (60,180,300,600):
            with self.subTest(seconds=seconds):
                self.e.request('disk1','disk',None,seconds,'1000')
                task,disk=self.e.queue.get_nowait()
                self.assertEqual(task['budget_seconds'],seconds)
                self.e.tasks.clear()
        for seconds in (61,601,True,0):
            with self.assertRaises(ValueError):self.e.request('disk1','disk',None,seconds,'1000')

    def test_disk_budget_can_continue_past_64_requests(self):
        self.e.request('disk1','disk',None,600,'1000');task,disk=self.e.queue.get_nowait()
        def stats(name):return dict(STATS,gc_calls=self.ops.count,reclaimed_segments=self.ops.count)
        self.ops.stats=stats
        original=self.ops.collect
        def collect(*args):
            original(*args)
            if self.ops.count==65:task['stop_requested']=True
        self.ops.collect=collect
        self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),65)
        self.assertEqual(self.ops.checkpoints,1)

    def test_batch_input_validation(self):
        for zones in ([],list(range(257)),[True],[-1],[1000001],'10'):
            with self.assertRaises(ValueError):self.e.request('disk1','zones',zones,30,'1000')
        self.assertTrue(self.e.queue.empty())

    def test_target_zone_migration_checkpoint_and_verified_reset(self):
        task,disk=self.start();self.e.execute(task,disk)
        self.assertEqual(self.ops.calls,[(5120,511)])
        self.assertEqual(self.ops.checkpoints,1)
        self.assertEqual(self.ops.closes,1)
        self.assertEqual(task['result']['code'],'reset')
        self.assertEqual(task['state'],'done')
        self.assertEqual(task['counter_delta']['reclaimed_segments'],128)
        self.assertEqual(self.m.history[-1]['kind'],'manual_gc')
        saved=json.loads(self.e.path.read_text());self.assertEqual(saved['state'],'done')

    def test_disk_gc_is_bounded_and_stops_when_no_new_reclamation(self):
        task,disk=self.start('disk');self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),2)
        self.assertTrue(all(x is None for x in self.ops.calls))
        self.assertEqual(task['result']['reset_zones_observed'],1)

    def test_time_budget_does_not_start_next_request(self):
        task,disk=self.start('disk')
        with patch('gc_engine.time.monotonic',side_effect=[0,0,31,31]):self.e.execute(task,disk)
        self.assertEqual(len(self.ops.calls),1)
        self.assertEqual(task['state'],'done')

    def test_cancel_queued_has_no_kernel_calls(self):
        task,disk=self.start();self.e.cancel('disk1',task['id']);self.e.execute(task,disk)
        self.assertEqual(task['state'],'cancelled');self.assertEqual(self.ops.calls,[]);self.assertEqual(self.map_calls,0)

    def test_duplicate_invalid_inputs_and_unmounted_rejected(self):
        for scope,zone,seconds in [('wrong',None,30),('disk',None,True),('zone',True,30),('zone',-1,30),('disk',None,0)]:
            with self.assertRaises(ValueError):self.e.request('disk1',scope,zone,seconds,'1000')
        self.m.disks['disk1']['has_f2fs']=False
        with self.assertRaises(ValueError):self.e.request('disk1','disk',None,30,'1000')
        self.m.disks['disk1']['has_f2fs']=True
        self.start()
        with self.assertRaises(ValueError):self.e.request('disk1','disk',None,30,'1000')
        with self.assertRaises(ValueError):self.m.request_map('disk1')

    def test_current_zone_unknown_and_misaligned_fail_before_mutation(self):
        cases=[dict(current=True),dict(state='unknown'),dict(len=8192,capacity=8192),dict(start=40961),dict(cond=4)]
        for fields in cases:
            with self.subTest(fields=fields):
                self.pre_row=dict(row(),**fields)
                task,disk=self.start()
                with self.assertLogs(level='ERROR'):self.e.execute(task,disk)
                self.assertEqual(task['state'],'error');self.assertEqual(self.ops.calls,[])

    def test_readonly_and_identity_changes_prevent_gc(self):
        for reason in ('readonly','changed'):
            setattr(self.ops,reason,True)
            task,disk=self.start()
            with self.assertLogs(level='ERROR'):self.e.execute(task,disk)
            self.assertEqual(task['state'],'error');self.assertEqual(self.ops.calls,[])
            setattr(self.ops,reason,False)

    def test_unsupported_ioctl_is_error_not_success_and_no_checkpoint(self):
        self.ops.error=errno.ENOTTY;task,disk=self.start();self.e.execute(task,disk)
        self.assertEqual(task['state'],'error');self.assertEqual(self.ops.checkpoints,0)
        self.assertEqual(task['result']['code'],'unchanged');self.assertIn('不支持',task['error'])

    def test_eagain_does_not_claim_reclamation(self):
        self.ops.error=errno.EAGAIN;task,disk=self.start();self.e.execute(task,disk)
        self.assertEqual(task['state'],'done');self.assertEqual(task['result']['code'],'unchanged')
        self.assertEqual(self.ops.checkpoints,1)

    def test_precheck_failure_and_durable_intent_failure(self):
        with patch.object(self.e,'atomic',side_effect=OSError('full')):
            with self.assertRaises(OSError):self.e.request('disk1','disk',None,30,'1000')
        self.assertEqual(self.e.tasks,{})
        task,disk=self.start()
        with patch.object(self.m,'collect_map',side_effect=ValueError('query failed')):
            with self.assertLogs(level='ERROR'):self.e.execute(task,disk)
        self.assertEqual(self.ops.calls,[])
        self.assertEqual(task['state'],'error')

    def test_progress_exposes_phase_scan_progress_and_indeterminate_gc(self):
        task,disk=self.start();self.e.update(task,state='collecting',progress=None)
        self.assertIsNone(self.e.public('disk1')['progress'])
        self.e.update(task,state='precheck');self.m.jobs['disk1']={'reason':'gc','progress':54,'done':54,'total':100}
        self.assertEqual(self.e.public('disk1')['progress'],54)

    def test_restart_never_replays_unfinished_task(self):
        task,disk=self.start()
        other=Monitor(self.temp.name)
        self.assertEqual(other.gc.tasks['disk1']['state'],'interrupted')
        self.assertEqual(other.gc.queue.qsize(),0)
        other.logs.close()

    def test_zone_range_inclusive_end_never_includes_next_zone(self):
        start,length=zone_range(row(),GEOMETRY,STATS)
        self.assertEqual(start+length,5631)
        self.assertLess(start+length,5632)
        with self.assertRaises(ValueError):zone_range(row(),GEOMETRY,dict(STATS,current_segments_complete=False))

    def test_linux_ioctl_payload_alignment_and_no_raw_resets(self):
        native=NativeGC(None,None)
        with patch('gc_engine.fcntl.ioctl',return_value=0) as call:
            native.collect(7,(5120,511));fd,code,payload=call.call_args.args
            self.assertEqual(code,GC_RANGE);self.assertEqual(len(payload),24)
            self.assertEqual(struct.unpack('<I4xQQ',payload),(1,5120,511))
            native.collect(7);self.assertEqual(call.call_args.args,(7,GC,struct.pack('<I',1)))
            native.checkpoint(7);self.assertEqual(call.call_args.args,(7,CHECKPOINT,0))

    def test_partial_migration_is_not_reported_as_reset(self):
        a=row();b=dict(a,valid_bytes=2048,invalid_bytes=512*4096-2048)
        before=dict(rows=[a],summary=summary([a]));after=dict(rows=[b],summary=summary([b]))
        result=verify_result(before,after,None,10)
        self.assertEqual(result['code'],'partial')
        b.update(valid_bytes=0)
        self.assertEqual(verify_result(before,after,None,10)['code'],'pending_reset')


if __name__=='__main__':unittest.main()
