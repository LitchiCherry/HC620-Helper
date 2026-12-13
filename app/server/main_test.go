package main

import (
	"context"
	"encoding/json"
	"io"
	"log"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestMountNamePattern(t *testing.T) {
	valid := []string{"Media", "Photo", "disk-a", "1-Ext", "电影", "Movie 01"}
	for _, name := range valid {
		if !mountNamePatten.MatchString(name) {
			t.Errorf("expected %q to be a valid mount name", name)
		}
	}
	invalid := []string{"", "/etc", "a/b", "a:b", "a b c d e f g h i j k l m n o p q r s t u v w x y z 0 1 2 3 4 5 6 7 8 9 x", ".."}
	for _, name := range invalid {
		if mountNamePatten.MatchString(name) {
			t.Errorf("expected %q to be rejected", name)
		}
	}
}

func TestVol00Mountpoint(t *testing.T) {
	cases := []struct {
		points []string
		want   string
	}{
		{[]string{"/vol00/HGST HSH721414ALE6M4"}, "/vol00/HGST HSH721414ALE6M4"},
		{[]string{"/vol00"}, ""},
		{[]string{"/vol1/1000"}, ""},
		{[]string{}, ""},
	}
	for _, c := range cases {
		if got := vol00Mountpoint(c.points); got != c.want {
			t.Errorf("vol00Mountpoint(%v)=%q want %q", c.points, got, c.want)
		}
	}
}

func TestIsProtectedMount(t *testing.T) {
	if !isProtectedMount("/") {
		t.Error("/ should be protected")
	}
	if !isProtectedMount("/vol1") {
		t.Error("/vol1 (storage space root) should be protected")
	}
	if isProtectedMount("/vol00/HGST") {
		t.Error("/vol00/... should NOT be protected")
	}
}

func TestSameDeviceSourceReuse(t *testing.T) {
	// Re-verify sameDeviceSource for the bind idempotency path.
	cases := []struct {
		a, b   string
		expect bool
	}{
		{"/dev/sdc", "/dev/sdc", true},
		{"/dev/sdc", "/dev/sdd", false},
	}
	for _, c := range cases {
		if got := sameDeviceSource(c.a, c.b); got != c.expect {
			t.Errorf("sameDeviceSource(%q,%q)=%v want %v", c.a, c.b, got, c.expect)
		}
	}
}

func TestValidateUserPathShape(t *testing.T) {
	// Path-shape checks that do not require /volN to exist on the host.
	if _, _, err := validateUserPath("/etc/passwd", "1000", false); err == nil {
		t.Error("/etc/passwd should be rejected")
	}
	if _, _, err := validateUserPath("relative/path", "1000", false); err == nil {
		t.Error("relative path should be rejected")
	}
	if _, _, err := validateUserPath("/vol1/OTHER/Media", "1000", false); err == nil {
		t.Error("path under another uid should be rejected")
	}
	if _, _, err := validateUserPath("/vol1/1000", "1000", false); err == nil {
		t.Error("user root itself should be rejected when allowRoot=false")
	}
}

func testApp(t *testing.T) *app {
	t.Helper()
	dir := t.TempDir()
	a := &app{configPath: filepath.Join(dir, "config.json"), logger: log.New(io.Discard, "", 0), notified: make(map[string]time.Time)}
	if err := a.loadConfig(); err != nil {
		t.Fatal(err)
	}
	return a
}

func TestConfigMigrationAndClone(t *testing.T) {
	a := testApp(t)
	if err := os.WriteFile(a.configPath, []byte(`{"version":2,"ownerUid":"1000","rules":{"SN01":{"serial":"SN01","mountName":"Media","enabled":true}}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := a.loadConfig(); err != nil {
		t.Fatal(err)
	}
	if len(a.config.ActiveRules) != 1 {
		t.Fatal("legacy rules must keep recovering after upgrade")
	}
	clone := cloneConfig(a.config)
	delete(clone.ActiveRules, "SN01")
	if len(a.config.ActiveRules) != 1 {
		t.Fatal("clone aliases active map")
	}
	a.config.ActiveRules = map[string]RenameRule{}
	if err := a.saveConfigLocked(); err != nil {
		t.Fatal(err)
	}
	if err := a.loadConfig(); err != nil {
		t.Fatal(err)
	}
	if len(a.config.ActiveRules) != 0 {
		t.Fatal("version 3 pending rules must not auto-activate")
	}
}

func TestSaveIsStagedAndPersistenceFailureRollsBack(t *testing.T) {
	a := testApp(t)
	post := func() int {
		req := httptest.NewRequest("POST", "/api/rules", strings.NewReader(`{"serial":"SN01","mountName":"Media","enabled":false,"mapEnabled":false}`))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("X-Trim-Userid", "1000")
		req.Header.Set("X-Trim-Isadmin", "true")
		w := httptest.NewRecorder()
		a.routes().ServeHTTP(w, req)
		return w.Code
	}
	if code := post(); code != 200 {
		t.Fatalf("save: %d", code)
	}
	if len(a.config.Rules) != 1 || len(a.config.ActiveRules) != 0 {
		t.Fatal("save activated pending config")
	}
	original := cloneConfig(a.config)
	a.configPath = filepath.Join(t.TempDir(), "missing", "config.json")
	if code := post(); code != 500 {
		t.Fatalf("save failure: %d", code)
	}
	before, _ := json.Marshal(original)
	after, _ := json.Marshal(a.config)
	if string(before) != string(after) {
		t.Fatal("failed persistence changed live config")
	}
}

func TestEmptyDirectoryProtection(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "target")
	if err := ensureEmptyDirectory(dir); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "keep.txt"), []byte("keep"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := ensureEmptyDirectory(dir); err == nil {
		t.Fatal("must not hide existing files")
	}
	link := filepath.Join(root, "link")
	if err := os.Symlink(dir, link); err != nil {
		t.Fatal(err)
	}
	if err := ensureEmptyDirectory(link); err == nil {
		t.Fatal("must reject symlink")
	}
}

func TestPathsOverlap(t *testing.T) {
	for _, c := range []struct {
		a, b string
		want bool
	}{
		{"/vol1/1000/A", "/vol1/1000/A/B", true}, {"/vol1/1000/A", "/vol1/1000/AB", false}, {"", "", false},
	} {
		if pathsOverlap(c.a, c.b) != c.want {
			t.Errorf("overlap %s %s", c.a, c.b)
		}
	}
}

func TestDiscoveryExcludesUnmountedFilesystems(t *testing.T) {
	disk := blockNode{Serial: "SN01", Type: "disk", Path: "/dev/sdc", FSType: "f2fs"}
	devices := []Device{}
	walkDevice(disk, disk, &devices)
	if len(devices) != 0 {
		t.Fatal("unmounted disks must not be offered for modification")
	}
	disk.Mountpoints = []any{"/vol00/Media"}
	walkDevice(disk, disk, &devices)
	if len(devices) != 1 {
		t.Fatal("mounted external disk missing")
	}
}

func TestTailFileIsBounded(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "log"), []byte(strings.Repeat("x", 1<<20)+"\nlast\n"), 0600); err != nil {
		t.Fatal(err)
	}
	got, err := tailFile(dir, "log", 10)
	if err != nil {
		t.Fatal(err)
	}
	if got != "last\n" {
		t.Fatalf("unexpected tail length %d", len(got))
	}
}

func TestBindIdentityIncludesFilesystemRoot(t *testing.T) {
	dir := t.TempDir()
	script := `#!/bin/sh
case "$*" in
 *wrong*) printf '%s' '{"filesystems":[{"maj:min":"8:32","fsroot":"/other"}]}' ;;
 *) printf '%s' '{"filesystems":[{"maj:min":"8:32","fsroot":"/"}]}' ;;
esac
`
	if err := os.WriteFile(filepath.Join(dir, "findmnt"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir)
	cmdLogger = log.New(io.Discard, "", 0)
	if !isBoundBy(context.Background(), "/target", "/source") {
		t.Fatal("identical mount root should match")
	}
	if isBoundBy(context.Background(), "/wrong", "/source") {
		t.Fatal("different root on same device must not match")
	}
}

func TestLogRotation(t *testing.T) {
	path := filepath.Join(t.TempDir(), "app.log")
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		t.Fatal(err)
	}
	if err := file.Truncate(5 << 20); err != nil {
		t.Fatal(err)
	}
	writer := &rotatingLog{file: file, path: path}
	if _, err := writer.Write([]byte("new entry\n")); err != nil {
		t.Fatal(err)
	}
	defer writer.file.Close()
	if _, err := os.Stat(path + ".1"); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil || string(data) != "new entry\n" {
		t.Fatal("rotation did not retain new log entry")
	}
}

// User's upgraded fnOS layout: fixed SATA disks have rm/hotplug false;
// nullable metadata is valid, and RAID/LVM/system disks must stay excluded.
func TestUpgradedFnOSBlockLayout(t *testing.T) {
	fixture := `{"blockdevices":[
 {"path":"/dev/sda","type":"disk","fstype":null,"fsused":null,"mountpoints":[null],"children":[{"path":"/dev/sda1","type":"part","fstype":"linux_raid_member","children":[{"path":"/dev/md127","type":"raid1","fstype":"LVM2_member","children":[{"path":"/dev/mapper/trim_pool","type":"lvm","fstype":"ext4","mountpoints":["/vol3"]}]}]}]},
 {"path":"/dev/sdb","type":"disk","rm":false,"hotplug":false,"size":14000519643136,"fstype":"f2fs","fsused":4837896069120,"uuid":"c37c21da-f6bd-42c3-a17e-bfdaf71cf225","mountpoints":["/vol00/HGST HSH721414ALE6M4_1"]},
 {"path":"/dev/sdd","type":"disk","rm":false,"hotplug":false,"size":14000519643136,"fstype":"f2fs","fsused":203954331648,"uuid":"e559532a-daec-4027-bfe6-cca325e9c47e","mountpoints":["/vol00/HGST HSH721414ALE6M4"]},
 {"path":"/dev/nvme0n1","type":"disk","fstype":null,"children":[{"path":"/dev/nvme0n1p1","type":"part","fstype":"vfat","mountpoints":["/boot/efi"]},{"path":"/dev/nvme0n1p2","type":"part","fstype":"ext4","mountpoints":["/"]}]}
 ]}`
	var tree blockOutput
	if err := json.Unmarshal([]byte(fixture), &tree); err != nil {
		t.Fatal(err)
	}
	devices := devicesFromBlockTree(tree)
	if len(devices) != 2 || devices[0].Path != "/dev/sdb" || devices[1].Path != "/dev/sdd" {
		t.Fatalf("unexpected external disks: %+v", devices)
	}
	if devices[0].UsedSize != 4837896069120 || devices[1].FSType != "f2fs" {
		t.Fatal("metadata parsed incorrectly")
	}
	// The uploaded command omitted SERIAL/MODEL; do not invent disk identities.
	if devices[0].Serial != "" || devices[1].Serial != "" {
		t.Fatal("invented serial from device letter")
	}
}

func TestFailureEventSeverityAndDeduplication(t *testing.T) {
	a := testApp(t)
	a.notifyMissing("SN01", "设备尚未上线")
	a.notifyError("SN01", "目标文件夹非空")
	a.notifyError("SN01", "目标文件夹非空")
	a.notifyError("SN01", "读取目录失败")
	if len(a.events) != 3 {
		t.Fatalf("distinct failures were suppressed or duplicate was emitted: %+v", a.events)
	}
	if a.events[0].Level != "error" || a.events[1].Level != "error" || a.events[2].Level != "warning" {
		t.Fatalf("incorrect severity: %+v", a.events)
	}
}

func TestEmptyMappingDirectoryErrors(t *testing.T) {
	root := t.TempDir()
	if err := checkEmptyMappingDirectory(root); err != nil {
		t.Fatal(err)
	}
	missing := filepath.Join(root, "missing")
	if err := checkEmptyMappingDirectory(missing); err == nil || !strings.Contains(err.Error(), "不存在") {
		t.Fatal(err)
	}
	file := filepath.Join(root, "hidden-file")
	if err := os.WriteFile(file, []byte("keep"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := checkEmptyMappingDirectory(file); err == nil || !strings.Contains(err.Error(), "不是文件夹") {
		t.Fatal(err)
	}
	if err := checkEmptyMappingDirectory(root); err == nil || !strings.Contains(err.Error(), "非空") {
		t.Fatal(err)
	}
}

func TestLinkedMountName(t *testing.T) {
	name, err := requestedMountName("ignored", "/vol1/1000/电影/", true, true, true)
	if err != nil || name != "电影" {
		t.Fatalf("name=%q err=%v", name, err)
	}
	for _, c := range []struct {
		target           string
		enabled, mapping bool
	}{{"", true, true}, {"/vol1/1000/Media", false, true}, {"/vol1/1000/Media", true, false}, {"/vol1/1000/a:b", true, true}} {
		if _, err := requestedMountName("old", c.target, c.enabled, c.mapping, true); err == nil {
			t.Errorf("accepted invalid linked request: %+v", c)
		}
	}
	if _, err := requestedMountName("", "/vol1/1000/Media", false, true, false); err != nil {
		t.Fatal("mapping-only configuration must allow blank rename", err)
	}
}

func TestObservedCompletionRequiresCorrectWholeDevice(t *testing.T) {
	device := Device{Path: "/dev/sdb", FSType: "f2fs"}
	rule := RenameRule{Enabled: true, MapEnabled: true, MountName: "Media", MapTarget: "/vol1/1000/Media", UpdatedAt: time.Now()}
	records := []mountRecord{{ID: 1, Root: "/", Target: rule.MapTarget, Source: "/dev/sdb", FSType: "f2fs"}, {ID: 2, Root: "/", Target: "/vol00/Media", Source: "/dev/sdb", FSType: "f2fs"}}
	got := observedRuleState(device, rule, records)
	if !got.MapComplete || !got.RenameComplete || !got.UpdatedAt.Equal(rule.UpdatedAt) {
		t.Fatalf("unexpected state %+v", got)
	}
	records[0].Source = "/dev/sdc"
	records[1].Root = "/subdirectory"
	got = observedRuleState(device, rule, records)
	if got.MapComplete || got.RenameComplete {
		t.Fatalf("false completion %+v", got)
	}
	if got = observedRuleState(device, rule, nil); got.MapComplete || got.RenameComplete {
		t.Fatal("missing mounts reported complete")
	}
}

func TestOperationResultsStartupDedupAndRecovery(t *testing.T) {
	a := testApp(t)
	a.recordOperationResult("SN", "映射", "/target", "success", "已生效")
	a.recordOperationResult("SN", "映射", "/target", "success", "已生效")
	if len(a.events) != 1 || !strings.Contains(a.events[0].Message, "映射成功") {
		t.Fatalf("startup result missing or duplicate: %+v", a.events)
	}
	a.recordOperationResult("SN", "映射", "/target", "error", "busy")
	a.recordOperationResult("SN", "映射", "/target", "error", "busy")
	a.recordOperationResult("SN", "映射", "/target", "success", "已生效")
	if len(a.events) != 3 || a.events[0].Level != "success" || a.events[1].Level != "error" {
		t.Fatalf("missing failure/recovery: %+v", a.events)
	}
	a.recordOperationResult("SN", "改名", "/vol00/name", "success", "已生效")
	a.forgetOperationResults("SN")
	a.recordOperationResult("SN", "改名", "/vol00/name", "success", "已生效")
	if len(a.events) != 5 {
		t.Fatal("reconnected disk should report again")
	}
}
