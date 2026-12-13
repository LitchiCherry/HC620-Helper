package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestBusyDiagnosisMountIdentityAndPaths(t *testing.T) {
	root := t.TempDir()
	write := func(path, value string) {
		t.Helper()
		p := filepath.Join(root, path)
		if err := os.MkdirAll(filepath.Dir(p), 0755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(value), 0644); err != nil {
			t.Fatal(err)
		}
	}
	link := func(path, value string) {
		t.Helper()
		p := filepath.Join(root, path)
		if err := os.MkdirAll(filepath.Dir(p), 0755); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(value, p); err != nil {
			t.Fatal(err)
		}
	}
	link("self/ns/mnt", "mnt:[1]")
	link("123/ns/mnt", "mnt:[1]")
	link("123/cwd", "/vol00/old/电影")
	link("123/fd/4", "/different/alias/file")
	write("123/fdinfo/4", "mnt_id:\t42\n")
	write("123/comm", "scanner\n")
	write("123/status", "Uid:\t0\t0\t0\t0\n")
	link("456/ns/mnt", "mnt:[1]")
	link("456/fd/3", "/vol00/old/file")
	write("456/fdinfo/3", "mnt_id:\t99\n")
	write("456/comm", "wrong-mount")
	records := []mountRecord{{ID: 42, Target: "/vol00/old"}, {ID: 43, Target: "/vol00/old/sub", Source: "/dev/loop0"}}
	report := diagnoseMountBusy(root, "/vol00/old", records, time.Second)
	for _, want := range []string{"PID=123", "scanner", "用户=", "cwd=/vol00/old/电影", "打开文件=/different/alias/file", "子挂载：/vol00/old/sub"} {
		if !strings.Contains(report, want) {
			t.Fatalf("missing %q: %s", want, report)
		}
	}
	if strings.Contains(report, "PID=456") {
		t.Fatal("different mount ID falsely attributed", report)
	}
	if pathWithinMount("/vol00/older/file", "/vol00/old") {
		t.Fatal("prefix collision")
	}
}
func TestBusyDiagnosisIncomplete(t *testing.T) {
	report := diagnoseMountBusy(t.TempDir(), "/disk", nil, 0)
	if !strings.Contains(report, "未定位到") {
		t.Fatal(report)
	}
}
func TestRelocateBusyIncludesDiagnosticAndRollsBack(t *testing.T) {
	fake := newFakeMounts()
	fake.busyOld = true
	ops := fake.ops()
	calls := 0
	ops.diagnose = func(target string, records []mountRecord) string {
		calls++
		if target != oldPath {
			t.Errorf("wrong target %s", target)
		}
		return "进程 scanner PID=123 打开文件=" + oldPath + "/file"
	}
	err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", ops)
	if err == nil || !strings.Contains(err.Error(), "PID=123") || !strings.Contains(err.Error(), oldPath) {
		t.Fatalf("missing diagnostic %v", err)
	}
	if calls != 1 {
		t.Fatalf("diagnosis count %d", calls)
	}
	if _, ok := fake.records[oldPath]; !ok {
		t.Fatal("old mount removed")
	}
	if _, ok := fake.records[newPath]; ok {
		t.Fatal("new mount not rolled back")
	}
}
