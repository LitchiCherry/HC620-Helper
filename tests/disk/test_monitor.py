import io
import json
from pathlib import Path
import socket
import stat
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'app/diskserver'))
from model import parse_mounts, parse_status, parse_superblock, read_segments, build_map, gc_delta
from server import Monitor, report_zones, buckets, summary, Handler, PreviewServer, QueryLog, discover

STATUS = '''
=====[ partition info(sdb). #1, RW, CP: Good]=====
Current Time Sec: 80609 / Mounted Time Sec: 25
Utilization: 33% (1145059355 valid blocks, 0 discard blocks)
  - COLD   data: 2420565 18910 18910 666 2221935 1137856061
  - HOT    data: 393 3 3 6 0 1070
  - Dirty: 2601
  - Prefree: 0
  - Free: 4424991 (34501)
CP calls: 85 (BG: 85)
GC calls: 0 (gc_thread: 0)
  - data segments : 0 (BG: 0)
  - node segments : 0 (BG: 0)
  - Reclaimed segs :
    - Normal : 0
    - Idle CB : 0
    - Idle Greedy : 0
    - Idle AT : 0
    - Urgent High : 0
    - Urgent Mid : 0
    - Urgent Low : 0
Try to move 0 blocks (BG: 0)
'''


def zone(i, wp, cond=14):
    return dict(index=i, start=i*4096, len=4096, capacity=4096, wp=wp, cond=cond, type=2)


class ParserTests(unittest.TestCase):
    def test_linux_zone_descriptor_decode_uses_readonly_ioctl(self):
        calls=[]
        def ioctl(fd,request,buf,mutate):
            calls.append(request)
            struct.pack_into('=II',buf,8,1,1)
            struct.pack_into('=QQQ',buf,16,0,524288,262144)
            buf[40]=2;buf[41]=4
            struct.pack_into('=Q',buf,48,524288)
        class FakeStat:st_mode=stat.S_IFBLK
        with patch('server.os.open',return_value=7) as opened,patch('server.os.fstat',return_value=FakeStat()),patch('server.os.close'),patch('server.fcntl.ioctl',side_effect=ioctl):
            rows=report_zones('/dev/test')
        self.assertEqual(calls,[0xc0101282])
        self.assertEqual(rows[0]['capacity'],524288)
        self.assertEqual(rows[0]['wp'],262144)
        self.assertEqual(rows[0]['type'],2)
        self.assertFalse(opened.call_args.args[1]&1)  # O_WRONLY absent.

    def test_status_and_unknown(self):
        s = parse_status(STATUS)['sdb']
        self.assertEqual(s['valid_blocks'], 1145059355)
        self.assertEqual(s['dirty_segments'], 2601)
        self.assertEqual(s['reclaimed_segments'], 0)
        self.assertEqual(s['current_segments'], [2420565, 393])
        self.assertEqual(parse_status('unsupported'), {})
        missing = parse_status(STATUS.replace('GC calls: 0 (gc_thread: 0)', ''))['sdb']
        self.assertIsNone(missing['gc_calls'])

    def test_delta_reset_remount_missing(self):
        a = parse_status(STATUS)['sdb']
        b = dict(a, gc_calls=2, gc_thread=1, reclaimed_segments=128, current_sec=80619)
        self.assertEqual(gc_delta(a,b)['reclaimed_segments'],128)
        self.assertIsNone(gc_delta(b,a))
        self.assertIsNone(gc_delta(a,dict(b,mounted_sec=99)))
        self.assertIsNone(gc_delta(a,dict(b,gc_calls=None)))

    def test_mount_dedup(self):
        s = '1 0 8:16 / /vol00/1-Ext rw - f2fs /dev/sdb rw,background_gc=on\n2 0 8:16 / /vol1/1000/1-Ext rw - f2fs /dev/sdb rw,background_gc=on\n'
        self.assertEqual(len(parse_mounts(s)),1)
        self.assertEqual(len(parse_mounts(s)['/dev/sdb']['mounts']),2)

    def test_superblock_offsets(self):
        b=bytearray(128)
        struct.pack_into('<IHH',b,0,0xF2F52010,1,0)
        struct.pack_into('<III',b,16,12,9,128)
        struct.pack_into('<I',b,68,6662144)
        struct.pack_into('<I',b,92,7208960)
        b[108:124]=bytes(range(16))
        g=parse_superblock(b)
        self.assertEqual(g['main_sector'],7208960*8)
        self.assertEqual(g['uuid'],'000102030405060708090a0b0c0d0e0f')
        with self.assertRaises(ValueError):parse_superblock(bytes(128))

    def test_segment_to_zone_mapping_and_unwritten(self):
        g=dict(main_sector=4096,total_segs=2,blocks_seg=512)
        zones=[zone(0,4096),zone(1,8192),zone(2,8192+256*8,4)]
        vals=read_segments(io.StringIO('format: segment_type|valid_blocks\n0         2|128 0|200\n'),g,zones)
        self.assertEqual(vals,[0,128,200])
        rows=build_map(g,zones,zones,vals,[1])
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['invalid_bytes'],384*4096)
        self.assertEqual(rows[1]['invalid_bytes'],56*4096)
        self.assertEqual(rows[1]['unwritten_bytes'],256*4096)
        self.assertTrue(rows[1]['current'])

    def test_changed_pointer_and_invalid_sample_not_zero(self):
        g=dict(main_sector=0,total_segs=1,blocks_seg=512)
        before=[zone(0,1024,4)]
        after=[zone(0,2048,4)]
        rows=build_map(g,before,after,[100],[])
        self.assertEqual(rows[0]['state'],'unknown')
        self.assertIsNone(rows[0]['invalid_bytes'])
        rows=build_map(g,before,before,[512],[])
        self.assertEqual(rows[0]['state'],'unknown')

    def test_truncated_and_wrong_index(self):
        g=dict(main_sector=0,total_segs=2,blocks_seg=512)
        z=[zone(0,4096),zone(1,8192)]
        for s in ('0         0|1\n','1         0|1 0|1\n','0         0|513 0|0\n'):
            with self.assertRaises(ValueError):read_segments(io.StringIO(s),g,z)

    def test_aggregation_keeps_invalid_and_unknown(self):
        rows=[dict(index=i,state='valid',current=False,invalid_bytes=0) for i in range(100)]
        rows[5]['state']='invalid';rows[5]['invalid_bytes']=100
        a=buckets(rows,1)[0]
        self.assertEqual(a['state'],'invalid');self.assertEqual(a['invalid_bytes'],100)
        rows[6]['state']='unknown'
        self.assertEqual(buckets(rows,1)[0]['state'],'unknown')

    def test_conventional_main_area_is_not_unknown_or_reclaimable(self):
        g=dict(main_sector=0,total_segs=2,blocks_seg=512)
        conv=dict(zone(0,0,0),type=1,capacity=0)
        seq=zone(1,4096,1)
        rows=build_map(g,[conv,seq],[conv,seq],[2,0],[0])
        self.assertEqual(rows[0]['state'],'conventional')
        self.assertEqual(rows[0]['valid_bytes'],8192)
        self.assertEqual(rows[0]['capacity'],4096)
        self.assertIsNone(rows[0]['invalid_bytes'])
        self.assertIsNone(rows[0]['unwritten_bytes'])
        totals=summary(rows)
        self.assertEqual(totals['conventional_zones'],1)
        self.assertEqual(totals['unknown_zones'],0)
        self.assertTrue(totals['invalid_complete'])
        self.assertEqual(totals['invalid_bytes'],0)
        self.assertEqual(totals['unwritten_bytes'],4096*512)
        self.assertEqual(buckets([rows[0]],1)[0]['state'],'conventional')

    def test_unknown_sequential_zones_preserve_known_subtotal(self):
        known=dict(zone(0,4096),state='invalid',valid_bytes=4096,invalid_bytes=511*4096,unwritten_bytes=0,current=False)
        unknown=dict(zone(1,8192),state='unknown',valid_bytes=None,invalid_bytes=None,unwritten_bytes=None,current=False)
        totals=summary([known,unknown])
        self.assertFalse(totals['invalid_complete'])
        self.assertEqual(totals['invalid_bytes'],511*4096)
        self.assertEqual(totals['sequential_unknown_zones'],1)

    def test_empty_zone_conflicting_with_valid_blocks_stays_unknown(self):
        g=dict(main_sector=0,total_segs=1,blocks_seg=512)
        z=zone(0,0,1)
        rows=build_map(g,[z],[z],[1],[])
        self.assertEqual(rows[0]['state'],'unknown')
        self.assertIsNone(rows[0]['invalid_bytes'])


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.m=Monitor(self.temp.name)
        self.disk=dict(id='disk1',name='sdb',device='/dev/sdb',label='1-Ext',supported=True,session_inode=1)
    def tearDown(self):
        self.m.logs.close()
        self.temp.cleanup()

    def sample(self, disks=None, status=STATUS):
        with patch('server.discover',return_value=[self.disk.copy()] if disks is None else disks), patch('server.Path.read_text',return_value=status):
            self.m.poll()

    def test_unchanged_samples_do_not_fill_log(self):
        self.sample()
        count=self.m.logs.list('stats')['total']
        for _ in range(5):self.sample()
        self.assertEqual(self.m.logs.list('stats')['total'],count)
        self.assertEqual(count,1)
        self.assertIn('服务启动检测',self.m.logs.list('stats')['rows'][0]['title'])

    def test_device_state_and_disconnect_logs_identify_disk(self):
        self.sample()
        changed=dict(self.disk,label='Media',session_inode=2)
        self.sample([changed])
        self.assertIn('Media（/dev/sdb）',self.m.logs.list('stats')['rows'][0]['title'])
        self.sample([])
        self.assertIn('硬盘已离线',self.m.logs.list('stats')['rows'][0]['title'])
        count=self.m.logs.list('stats')['total']
        self.sample([])
        self.assertEqual(self.m.logs.list('stats')['total'],count)
        self.sample()
        self.assertIn('硬盘已接入',self.m.logs.list('stats')['rows'][0]['title'])

    def test_sampling_error_and_recovery_are_logged_once(self):
        self.sample()
        self.sample(status='unrecognized')
        count=self.m.logs.list('stats')['total']
        self.sample(status='unrecognized')
        self.assertEqual(self.m.logs.list('stats')['total'],count)
        self.assertIn('回收统计读取失败',self.m.logs.list('stats')['rows'][0]['title'])
        self.sample()
        self.assertIn('读取已恢复',self.m.logs.list('stats')['rows'][0]['title'])
        count=self.m.logs.list('stats')['total']
        self.sample()
        self.assertEqual(self.m.logs.list('stats')['total'],count)
        self.m.log_poll_failure(ValueError('discover failed'))
        count=self.m.logs.list('stats')['total']
        self.m.log_poll_failure(ValueError('discover failed'))
        self.assertEqual(self.m.logs.list('stats')['total'],count)
        self.sample()
        self.assertIn('采样已恢复',self.m.logs.list('stats')['rows'][0]['title'])

    def test_gc_counters_and_checkpoint_errors_are_events(self):
        self.sample()
        changed=STATUS.replace('GC calls: 0 (gc_thread: 0)','GC calls: 1 (gc_thread: 1)')
        self.sample(status=changed)
        row=self.m.logs.list('stats')['rows'][0]
        self.assertIn('1-Ext（/dev/sdb）',row['title'])
        self.assertIn('GC 1 次',row['title'])
        self.assertIn('不等于释放空间',row['title'])
        bad=changed.replace('CP: Good','CP: Error')
        self.sample(status=bad)
        self.assertIn('文件系统状态异常',self.m.logs.list('stats')['rows'][0]['title'])
        count=self.m.logs.list('stats')['total']
        self.sample(status=bad)
        self.assertEqual(self.m.logs.list('stats')['total'],count)
        self.sample(status=changed)
        self.assertIn('检查点状态已恢复正常',self.m.logs.list('stats')['rows'][0]['title'])

    def test_legacy_count_samples_are_hidden_but_not_deleted(self):
        self.m.logs.add('stats','success','','回收统计查询：2 块 HM-SMR 硬盘',{'raw_statistics':'old'})
        with self.m.logs.lock:
            ident=self.m.logs.db.execute('SELECT MAX(id) FROM logs').fetchone()[0]
        self.assertEqual(self.m.logs.list('stats')['total'],0)
        self.assertEqual(self.m.logs.detail(ident)['detail']['raw_statistics'],'old')
        self.m.logs.add('stats','warning','','回收统计查询：2 块 HM-SMR 硬盘',{'error':'old error'})
        self.assertEqual(self.m.logs.list('stats')['total'],1)

    def test_log_disk_scope_pagination_and_offline_options(self):
        for n in range(55):
            self.m.logs.add('stats','info','disk1','disk one event',{'disk_label':'1-Ext','device':'/dev/sdb','n':n})
        for n in range(3):
            self.m.logs.add('stats','info','disk2','disk two event',{'disk_label':'2-Ext','device':'/dev/sdd'})
        self.m.logs.add('stats','info','','public event',{})
        first=self.m.logs.list('stats',disk='disk1')
        self.assertEqual(first['total'],55)
        self.assertEqual(len(first['rows']),50)
        self.assertEqual({r['disk'] for r in first['rows']},{'disk1'})
        self.assertEqual(len(self.m.logs.list('stats',50,'disk1')['rows']),5)
        self.assertEqual(self.m.logs.list('stats',disk='disk2')['total'],3)
        self.assertEqual(self.m.logs.list('stats',disk='')['total'],1)
        self.assertEqual(self.m.logs.list('stats')['total'],59)
        self.assertEqual(self.m.logs.list('stats',disk="disk1' OR 1=1 --")['total'],0)
        self.m.disks={}
        self.assertEqual({d['id'] for d in first['disk_options']},{'disk1','disk2'})
        self.assertIn('2-Ext',next(d['label'] for d in first['disk_options'] if d['id']=='disk2'))
        ident=self.m.logs.list('stats',disk='disk2')['rows'][0]['id']
        self.assertEqual(self.m.logs.detail(ident,disk='disk2')['disk'],'disk2')
        for full in (False,True):
            with self.assertRaises(ValueError):self.m.logs.detail(ident,full,'disk1')
            with self.assertRaises(ValueError):self.m.logs.detail(ident,full,'')
        self.assertEqual(self.m.logs.detail(ident,True)['disk'],'disk2')

    def test_settings_and_history_persist(self):
        self.m.set_interval(600)
        self.m.event(self.disk,'gc_attempt',delta={'gc_calls':1})
        self.m.save_history()
        other=Monitor(self.temp.name)
        self.assertEqual(other.settings['interval'],600)
        self.assertEqual(other.history[0]['kind'],'gc_attempt')
        for value in (-1,1,True,[],300.0):
            with self.assertRaises(ValueError):self.m.set_interval(value)
        self.assertEqual(other.previous,{})
        other.logs.close()

    def test_corrupt_history_retained(self):
        path=Path(self.temp.name)/'history.json'
        path.write_text('broken')
        with self.assertLogs(level='ERROR'):
            m=Monitor(self.temp.name)
        self.assertIn('另存保留',m.persist_error)
        backups=list(Path(self.temp.name).glob('history.corrupt.*.json'))
        self.assertEqual(backups[0].read_text(),'broken')
        m.logs.close()

    def test_duplicate_refresh_is_single_task(self):
        self.m.disks={'disk1':self.disk}
        self.m.request_map('disk1')
        self.m.request_map('disk1')
        self.assertEqual(self.m.queue.qsize(),1)
        self.assertEqual(self.m.jobs['disk1']['state'],'queued')
        with self.assertRaises(ValueError):self.m.request_map('offline')

    def test_poll_attempt_reclaim_and_unavailable(self):
        self.disk.update(options='background_gc=on',background_gc=True)
        with patch('server.discover',return_value=[self.disk.copy()]), patch('server.Path.read_text',return_value=STATUS):
            self.m.poll()
        self.assertEqual(self.m.history[-1]['kind'],'baseline')
        attempt=STATUS.replace('GC calls: 0 (gc_thread: 0)','GC calls: 1 (gc_thread: 1)')
        with patch('server.discover',return_value=[self.disk.copy()]), patch('server.Path.read_text',return_value=attempt):
            self.m.poll()
        self.assertEqual(self.m.history[-1]['kind'],'gc_attempt')
        reclaimed=attempt.replace('- Normal : 0','- Normal : 128')
        with patch('server.discover',return_value=[self.disk.copy()]), patch('server.Path.read_text',return_value=reclaimed):
            self.m.poll()
        self.assertEqual(self.m.history[-1]['kind'],'gc_reclaimed')
        with patch('server.discover',return_value=[self.disk.copy()]), patch('server.Path.read_text',side_effect=OSError('not available')):
            self.m.poll()
        self.assertEqual(self.m.disks['disk1']['activity'],'unknown')
        self.assertEqual(self.m.previous,{})

    def test_query_log_persists_full_map_and_limits_preview(self):
        self.m.logs.add('map','success','disk1','地图结果',{'zones':[{'index':n} for n in range(20)],'summary':{'count':20}})
        res=self.m.logs.list('map')
        ident=res['rows'][0]['id']
        self.assertEqual(res['total'],1)
        self.assertEqual(len(self.m.logs.detail(ident)['detail']['zone_sample']),8)
        other=QueryLog(Path(self.temp.name)/'queries.sqlite3')
        self.assertEqual(len(other.detail(ident,True)['detail']['zones']),20)
        other.close()
        for _ in range(11):self.m.logs.add('map','success','disk1','地图结果',{'zones':[]})
        self.assertEqual(self.m.logs.list('map')['total'],10)

    def test_discovery_lists_only_all_hm_disks_including_unmounted(self):
        root=Path(self.temp.name)
        (root/'proc/self').mkdir(parents=True)
        (root/'proc/self/mountinfo').write_text('1 0 8:16 / /vol00/Ext rw - f2fs /dev/sdb rw\n2 0 8:0 / /vol00/Other rw - f2fs /dev/sda rw\n')
        for name,mode in [('sda','none'),('sdb','host-managed'),('sdd','host-managed'),('sde','host-aware')]:
            d=root/'sys/class/block'/name
            (d/'queue').mkdir(parents=True)
            (d/'device').mkdir()
            (d/'queue/zoned').write_text(mode)
            (d/'device/model').write_text('TEST '+name)
            (d/'device/wwid').write_text('WWID-'+name)
            (d/'size').write_text('1000000')
        (root/'sys/fs/f2fs/sdb').mkdir(parents=True)
        real=Path
        def mapped(p):
            p=str(p)
            return root/p.lstrip('/') if p.startswith(('/proc/','/sys/','/run/')) else real(p)
        with patch('server.Path',side_effect=mapped):
            disks=discover()
        self.assertEqual({d['name'] for d in disks},{'sdb','sdd'})
        self.assertTrue(next(d for d in disks if d['name']=='sdb')['has_f2fs'])
        self.assertEqual(next(d for d in disks if d['name']=='sdd')['mounts'],[])


class HTTPTests(unittest.TestCase):
    def test_gateway_assets_api_csrf_and_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            monitor=Monitor(directory,fixture=True)
            monitor.logs.add('stats','success','','统计查询',{'raw_statistics':'test kernel output'})
            class S:pass
            server=S();server.preview=True;server.monitor=monitor;server.www=Path(__file__).resolve().parents[2]/'app/diskwww'
            def exchange(method,path,body=None,headers=None):
                a,b=socket.socketpair()
                def serve():
                    with a:Handler(a,('',0),server)
                t=threading.Thread(target=serve,daemon=True);t.start()
                raw=json.dumps(body).encode() if body is not None else b''
                h={'Host':'localhost','Connection':'close',**(headers or {})}
                if body is not None:h.update({'Content-Type':'application/json','Content-Length':str(len(raw))})
                req=(method+' '+path+' HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in h.items())+'\r\n').encode()+raw
                b.sendall(req);b.settimeout(3);output=b''
                with b:
                    while True:
                        chunk=b.recv(65536)
                        if not chunk:break
                        output+=chunk
                t.join(1)
                head,body=output.split(b'\r\n\r\n',1)
                return int(head.split()[1]),body
            self.assertEqual(exchange('GET','/app/hc620bind/disk')[0],307)
            for asset in ('','styles.css','app.js','host.js','select.js','icon.png','icon.svg','disk.svg'):
                self.assertEqual(exchange('GET','/app/hc620bind/disk/'+asset)[0],200,asset)
            code,body=exchange('GET','/app/hc620bind/disk/api/status')
            self.assertEqual(code,200);self.assertEqual(json.loads(body)['settings']['interval'],0)
            self.assertEqual(exchange('POST','/app/hc620bind/disk/api/settings',{'interval':300})[0],403)
            self.assertEqual(exchange('POST','/app/hc620bind/disk/api/settings',{'interval':300},{'X-Zone-Token':monitor.token})[0],200)
            self.assertEqual(json.loads(exchange('GET','/app/hc620bind/disk/api/logs')[1])['total'],3)
            monitor.logs.add('stats','info','disk1','one',{'disk_label':'1-Ext'})
            monitor.logs.add('stats','info','disk2','two',{'disk_label':'2-Ext'})
            scoped=json.loads(exchange('GET','/app/hc620bind/disk/api/logs?disk_id=disk2')[1])
            self.assertEqual(scoped['total'],1)
            ident=scoped['rows'][0]['id']
            public=json.loads(exchange('GET','/app/hc620bind/disk/api/logs?disk_id=')[1])
            self.assertTrue(all(r['disk']=='' for r in public['rows']))
            for endpoint in ('detail','export'):
                self.assertEqual(exchange('GET',f'/app/hc620bind/disk/api/logs/{endpoint}?id={ident}&disk_id=disk1')[0],400)
                self.assertEqual(exchange('GET',f'/app/hc620bind/disk/api/logs/{endpoint}?id={ident}&disk_id=')[0],400)
                code,payload=exchange('GET',f'/app/hc620bind/disk/api/logs/{endpoint}?id={ident}&disk_id=disk2')
                self.assertEqual(code,200);self.assertEqual(json.loads(payload)['disk'],'disk2')
            self.assertEqual(exchange('GET','/app/hc620bind/disk/api/logs?disk_id=%27')[0],400)

            body={'disk_id':'disk1','scope':'zone','zone':3390,'seconds':30}
            with patch.object(monitor.gc,'request',return_value={'id':'task1','state':'queued'}) as start:
                self.assertEqual(exchange('POST','/app/hc620bind/disk/api/gc/start',body)[0],403)
                start.assert_not_called()
                self.assertEqual(exchange('POST','/app/hc620bind/disk/api/gc/start',body,{'X-Zone-Token':monitor.token})[0],202)
                start.assert_called_once_with('disk1','zone',3390,30,'preview')
            with patch.object(monitor.gc,'cancel',return_value={'ok':True}) as stop:
                self.assertEqual(exchange('POST','/app/hc620bind/disk/api/gc/stop',{'disk_id':'disk1','task_id':'task1'},{'X-Zone-Token':monitor.token})[0],200)
                stop.assert_called_once_with('disk1','task1')
            self.assertEqual(exchange('GET','/app/hc620bind/disk/../../manifest')[0],404)
            self.assertEqual(exchange('POST','/app/hc620bind/disk/api/disk-order',{'disk_order':['disk2','disk1']})[0],403)
            self.assertEqual(exchange('POST','/app/hc620bind/disk/api/disk-order',{'disk_order':['disk2','disk1']},{'X-Zone-Token':monitor.token})[0],200)
            self.assertEqual(json.loads(exchange('GET','/app/hc620bind/disk/api/status')[1])['disk_order'],['disk2','disk1'])
            self.assertEqual(exchange('POST','/app/hc620bind/disk/api/disk-order',{'disk_order':['dup','dup']},{'X-Zone-Token':monitor.token})[0],400)
            server.preview=False
            self.assertEqual(exchange('GET','/app/hc620bind/disk/api/status')[0],403)
            with patch('server.trusted_peer',return_value=True):
                self.assertEqual(exchange('GET','/app/hc620bind/disk/api/status')[0],403)
                self.assertEqual(exchange('GET','/app/hc620bind/disk/api/status',headers={'X-Trim-Isadmin':'true','X-Trim-Userid':'1000'})[0],200)
            monitor.logs.close()


if __name__=='__main__':unittest.main()
