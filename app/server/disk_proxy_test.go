package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type fakeDiskTransport func(*http.Request) (*http.Response, error)

func (f fakeDiskTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func TestDiskProxyGatewayAuthAndPath(t *testing.T) {
	received := make(chan string, 1)
	a := testApp(t)
	a.wwwDir = "/app/www"
	a.diskTransport = fakeDiskTransport(func(r *http.Request) (*http.Response, error) {
		b, _ := io.ReadAll(r.Body)
		received <- r.URL.RequestURI() + "|" + r.Header.Get("X-Trim-Userid") + "|" + r.Header.Get("X-Zone-Token") + "|" + string(b)
		return &http.Response{StatusCode: 202, Header: http.Header{"Content-Type": []string{"application/json"}}, Body: io.NopCloser(strings.NewReader(`{"state":"queued"}`))}, nil
	})
	request := func(admin bool) *httptest.ResponseRecorder {
		r := httptest.NewRequest("POST", "/app/hc620bind/disk/api/gc/start?source=test", strings.NewReader(`{"disk_id":"disk1"}`))
		r.Header.Set("X-Trim-Userid", "1000")
		r.Header.Set("X-Zone-Token", "test-token")
		if admin {
			r.Header.Set("X-Trim-Isadmin", "true")
		}
		w := httptest.NewRecorder()
		a.routes().ServeHTTP(w, r)
		return w
	}
	if w := request(false); w.Code != 403 {
		t.Fatalf("unauthorized %d", w.Code)
	}
	if w := request(true); w.Code != 202 || !strings.Contains(w.Body.String(), "queued") {
		t.Fatalf("proxy %d %s", w.Code, w.Body)
	}
	select {
	case got := <-received:
		if got != `/app/hc620bind/disk/api/gc/start?source=test|1000|test-token|{"disk_id":"disk1"}` {
			t.Fatal(got)
		}
	case <-time.After(time.Second):
		t.Fatal("missing upstream request")
	}
}
func TestDiskOperationExclusionAndRelease(t *testing.T) {
	a := testApp(t)
	a.varDir = t.TempDir()
	unlock, err := a.lockDiskOperation()
	if err != nil {
		t.Fatal(err)
	}
	b := testApp(t)
	b.varDir = a.varDir
	if release, err := b.lockDiskOperation(); err == nil {
		release()
		unlock()
		t.Fatal("concurrent mount operation allowed")
	}
	unlock()
	release, err := b.lockDiskOperation()
	if err != nil {
		t.Fatal(err)
	}
	release()
}
