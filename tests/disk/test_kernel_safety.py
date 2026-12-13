import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'app/diskserver'))
from kernel_safety import evaluate
from model import parse_status
from gc_engine import NativeGC


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.e=dict(system='linux',architecture='x86_64',release='6.18.18.custom',version='build',kernel_notes_sha256='kernel',f2fs_module_loaded=False)
    def record(self,**kwargs):return dict(match=dict(self.e,**kwargs),status='fixed',source='https://example.test/audited-build')
    def test_version_alone_never_claims_fixed_but_unknown_is_allowed(self):
        for release in ['6.18.18.custom','6.18.30','7.1.0']:
            result=evaluate(dict(self.e,release=release),[])
            self.assertEqual(result['status'],'unknown')
            self.assertTrue(result['allowed'])
    def test_exact_evidence_matches_and_mismatch_blocks(self):
        self.assertTrue(evaluate(self.e,[self.record()])['allowed'])
        for key in ['version','kernel_notes_sha256','release']:
            self.assertEqual(evaluate(dict(self.e,**{key:'different'}),[self.record()])['status'],'unknown')
    def test_incomplete_or_unsourced_record_never_unlocks(self):
        r=self.record();del r['match']['kernel_notes_sha256']
        self.assertEqual(evaluate(self.e,[r])['status'],'unknown')
        r=self.record();r['source']=''
        self.assertEqual(evaluate(self.e,[r])['status'],'unknown')
    def test_loaded_module_requires_its_running_build_id(self):
        e=dict(self.e,f2fs_module_loaded=True)
        r=self.record(f2fs_module_loaded=True)
        self.assertEqual(evaluate(e,[r])['status'],'unknown')
        e['f2fs_notes_sha256']='module';r['match']['f2fs_notes_sha256']='module'
        self.assertTrue(evaluate(e,[r])['allowed'])
    def test_unsupported_platform_remains_blocked(self):
        self.assertFalse(evaluate(dict(self.e,system='darwin'),[])['allowed'])
        self.assertFalse(evaluate(dict(self.e,architecture='aarch64'),[])['allowed'])

    def test_known_affected_blocks(self):
        r=self.record();r['status']='affected'
        result=evaluate(self.e,[r]);self.assertEqual(result['status'],'affected');self.assertFalse(result['allowed'])
    def test_need_fsck_even_with_good_cp_rejects(self):
        text='=====[ partition info(sdb). #0, RW, CP: Good]=====\n[SBI: need_fsck]\nGC calls: 0 (gc_thread: 0)\n'
        self.assertEqual(parse_status(text)['sdb']['unsafe_flags'],['need_fsck'])
        with patch('gc_engine.Path.read_text',return_value=text):
            with self.assertRaises(ValueError):NativeGC(None,None).stats('sdb')
    def test_native_disallowed_gate(self):
        n=NativeGC(None,None)
        with patch.object(n,'safety',return_value=dict(allowed=False,label='unknown',reason='no evidence')):
            with self.assertRaises(ValueError):n.require_safe()

if __name__=='__main__':unittest.main()
