package main

import (
	"context"
	"errors"
	"reflect"
	"strings"
	"testing"
)

type fakeMounts struct {
	records           map[string]mountRecord
	calls             []string
	bindError         bool
	busyOld           bool
	busyNew           bool
	oldReplaced       bool
	badClone          bool
	detachedWithError bool
	cancelAfterBind   context.CancelFunc
}

const oldPath = "/vol00/HGST HSH721414ALE6M4_1"
const newPath = "/vol00/1-Ext"

func newFakeMounts() *fakeMounts {
	return &fakeMounts{records: map[string]mountRecord{
		"/":     {ID: 1, Device: "0:1", Root: "/", Target: "/", Source: "rootfs", FSType: "rootfs"},
		oldPath: {ID: 42, Parent: 1, Device: "8:16", Root: "/", Target: oldPath, Source: "/dev/sdb", FSType: "f2fs", Options: "ro,nosuid,nodev,relatime"},
	}}
}

func (f *fakeMounts) ops() mountOps {
	return mountOps{read: func() ([]mountRecord, error) {
		var out []mountRecord
		for _, r := range f.records {
			out = append(out, r)
		}
		return out, nil
	},
		run: func(ctx context.Context, name string, args ...string) error {
			f.calls = append(f.calls, name+" "+strings.Join(args, " "))
			if name == "mount" {
				if len(args) != 3 || args[0] != "--bind" {
					return errors.New("moving a mount residing under a shared mount is unsupported")
				}
				if f.bindError {
					return errors.New("bind failed")
				}
				clone := f.records[args[1]]
				clone.ID = 43
				clone.Target = args[2]
				if f.badClone {
					clone.Root = "/not-root"
				}
				f.records[clone.Target] = clone
				if f.oldReplaced {
					old := f.records[oldPath]
					old.ID = 99
					f.records[oldPath] = old
				}
				if f.cancelAfterBind != nil {
					f.cancelAfterBind()
					return context.Canceled
				}
				return nil
			}
			if name == "umount" {
				if len(args) != 2 || args[0] != "--" {
					return errors.New("unsafe unmount arguments")
				}
				if args[1] == oldPath && f.busyOld || args[1] == newPath && f.busyNew {
					return errors.New("target is busy")
				}
				delete(f.records, args[1])
				if args[1] == oldPath && f.detachedWithError {
					return context.DeadlineExceeded
				}
				return nil
			}
			return errors.New("unexpected command")
		}}
}

func TestSharedMountRelocation(t *testing.T) {
	f := newFakeMounts()
	before := f.records[oldPath]
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err != nil {
		t.Fatal(err)
	}
	if _, ok := f.records[oldPath]; ok {
		t.Fatal("old name remains")
	}
	after, ok := f.records[newPath]
	if !ok || !sameMountTree(before, after) || before.Options != after.Options {
		t.Fatal("filesystem or readonly flags changed")
	}
	want := []string{"mount --bind " + oldPath + " " + newPath, "umount -- " + oldPath}
	if !reflect.DeepEqual(f.calls, want) {
		t.Fatal(f.calls)
	}
}

func TestRelocationBindFailureRetainsOriginal(t *testing.T) {
	f := newFakeMounts()
	f.bindError = true
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected error")
	}
	if _, ok := f.records[oldPath]; !ok || len(f.calls) != 1 {
		t.Fatal("original was detached")
	}
}

func TestRelocationBusyOriginalRollsBackClone(t *testing.T) {
	f := newFakeMounts()
	f.busyOld = true
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected busy error")
	}
	if _, ok := f.records[oldPath]; !ok {
		t.Fatal("original missing")
	}
	if _, ok := f.records[newPath]; ok {
		t.Fatal("clone not rolled back")
	}
}

func TestRelocationRollbackBusyRetainsBothPaths(t *testing.T) {
	f := newFakeMounts()
	f.busyOld = true
	f.busyNew = true
	err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops())
	if err == nil || !strings.Contains(err.Error(), "撤回新路径失败") {
		t.Fatal(err)
	}
	if _, ok := f.records[oldPath]; !ok {
		t.Fatal("original missing")
	}
	if _, ok := f.records[newPath]; !ok {
		t.Fatal("clone missing")
	}
}

func TestRelocationRejectsOccupiedDestination(t *testing.T) {
	f := newFakeMounts()
	f.records[newPath] = mountRecord{ID: 88, Device: "8:48", Root: "/", Target: newPath, FSType: "f2fs"}
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected conflict")
	}
	if len(f.calls) != 0 {
		t.Fatal("modified occupied target")
	}
}

func TestRelocationRejectsSubmounts(t *testing.T) {
	f := newFakeMounts()
	f.records[oldPath+"/child"] = mountRecord{ID: 88, Target: oldPath + "/child"}
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected submount rejection")
	}
	if len(f.calls) != 0 {
		t.Fatal("modified subtree")
	}
}

func TestRelocationDoesNotDetachReplacementMount(t *testing.T) {
	f := newFakeMounts()
	f.oldReplaced = true
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected race rejection")
	}
	if len(f.calls) != 1 || f.records[oldPath].ID != 99 {
		t.Fatal("detached replacement mount")
	}
}

func TestRelocationDoesNotDetachWrongClone(t *testing.T) {
	f := newFakeMounts()
	f.badClone = true
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected identity rejection")
	}
	if len(f.calls) != 1 {
		t.Fatal("detached unverified source")
	}
}

func TestRelocationCancelledAfterBindRollsBack(t *testing.T) {
	f := newFakeMounts()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	f.cancelAfterBind = cancel
	if err := relocateExternalMount(ctx, oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected cancellation")
	}
	if _, ok := f.records[oldPath]; !ok {
		t.Fatal("original missing")
	}
	if _, ok := f.records[newPath]; ok {
		t.Fatal("cancellation prevented rollback")
	}
}

func TestRelocationDetachTimeoutChecksActualResult(t *testing.T) {
	f := newFakeMounts()
	f.detachedWithError = true
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err != nil {
		t.Fatal(err)
	}
	if _, ok := f.records[newPath]; !ok {
		t.Fatal("removed last remaining mount")
	}
}

func TestParseMountInfoSharedEscapedPaths(t *testing.T) {
	data := `1 0 0:1 / / rw,relatime shared:1 - rootfs rootfs rw
42 1 8:16 / /vol00/HGST\040HSH721414ALE6M4_1 ro,nosuid,nodev shared:22 master:1 - f2fs /dev/sdb rw,background_gc=on
43 1 8:48 / /vol00/2-Ext rw,relatime - f2fs /dev/sdd rw
`
	records, err := parseMountInfo(data)
	if err != nil {
		t.Fatal(err)
	}
	r, ok, err := exactMount(records, oldPath)
	if err != nil || !ok || r.Source != "/dev/sdb" || r.ID != 42 || r.Options != "ro,nosuid,nodev" {
		t.Fatal(r, err)
	}
	if _, err := parseMountInfo("invalid"); err == nil {
		t.Fatal("malformed mountinfo accepted")
	}
	records = append(records, r)
	if _, _, err := exactMount(records, oldPath); err == nil {
		t.Fatal("stacked mounts accepted")
	}
}

func TestRelocationResumesSameFilesystemDestination(t *testing.T) {
	f := newFakeMounts()
	clone := f.records[oldPath]
	clone.ID = 43
	clone.Target = newPath
	f.records[newPath] = clone
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(f.calls, []string{"umount -- " + oldPath}) {
		t.Fatal("must reuse existing mount without stacking", f.calls)
	}
}

func TestRelocationBusyResumeDoesNotUnmountExistingDestination(t *testing.T) {
	f := newFakeMounts()
	f.busyOld = true
	clone := f.records[oldPath]
	clone.ID = 43
	clone.Target = newPath
	f.records[newPath] = clone
	if err := relocateExternalMount(context.Background(), oldPath, newPath, "/dev/sdb", f.ops()); err == nil {
		t.Fatal("expected busy error")
	}
	if !reflect.DeepEqual(f.calls, []string{"umount -- " + oldPath}) {
		t.Fatal("must not delete pre-existing destination", f.calls)
	}
	if _, ok := f.records[newPath]; !ok {
		t.Fatal("existing destination was removed")
	}
}
