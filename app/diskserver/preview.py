"""Developer-only fixture. Never loaded by normal Linux startup."""
from server import now, buckets, summary


def populate(monitor):
    for name, label, used in [('sdb', '1-Ext', True), ('sdd', '2-Ext', False)]:
        key = 'demo-'+name
        stats = dict(valid_blocks=1145059355 if used else 2, gc_calls=8 if used else 0,
                     gc_thread=8 if used else 0, dirty_segments=2601 if used else 0,
                     prefree_segments=0, free_segments=4424991, reclaimed_segments=128 if used else 0)
        monitor.disks[key] = dict(id=key,name=name,label=label,device='/dev/'+name,model='HGST HSH721414ALE6M4',
                                 mounts=['/vol00/'+label,'/vol1/1000/'+label], capacity=14000000000000,
                                 supported=True,stable_identity=True,background_gc=True,session_inode=1,
                                 sampled_at=now(),stats=stats,stats_error='',activity='recent' if used else 'idle',
                                 options='background_gc=on,discard',serial='DEMO',zoned='host-managed')
        monitor.disks[key].update(has_f2fs=True,filesystem='F2FS')
        if not used:
            continue
        rows = []
        for i in range(52048):
            valid = 268435456 if i<17200 else (196608000 if i<18980 else 0)
            invalid = 268435456-valid if 17200<=i<18980 else 0
            rows.append(dict(index=i+110,start=(i+110)*524288,len=524288,capacity=524288,wp=(i+111)*524288,
                             type=2,cond=14 if i<18980 else 1,valid_bytes=valid,invalid_bytes=invalid,
                             unwritten_bytes=268435456-valid-invalid,current=i in (3,8730,18910),
                             state='valid' if i<17200 else 'invalid' if i<18980 else 'empty'))
        monitor.maps[key]=dict(sampled_at=now(),started_at=now(),duration=14.6,summary=summary(rows),cells=buckets(rows),rows=rows,geometry={})
        monitor.history.append(dict(id='demo-event',disk_id=key,device='/dev/'+name,label=label,kind='gc_reclaimed',at=now(),from_at=now(),to_at=now(),delta=dict(gc_calls=1,gc_thread=1,reclaimed_segments=128),valid_before=1145059355,valid_after=1145059355))
    monitor.logs.add('map','success','demo-sdb','F2FS 区域地图查询完成',{'device':'/dev/sdb','duration_seconds':14.6,'scope':'f2fs','summary':summary(rows),'zones':rows})
