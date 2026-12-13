package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

type releaseTransport func(*http.Request) (*http.Response, error)

func (f releaseTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestReleaseVersionsAndCache(t *testing.T) {
	calls := 0
	a := &app{updateTransport: releaseTransport(func(r *http.Request) (*http.Response, error) {
		calls++
		if r.URL.String() != "https://api.github.com/repos/LitchiCherry/HC620-Helper/releases/latest" {
			t.Fatal(r.URL)
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"tag_name":"v1.0.10","draft":false,"prerelease":false}`)), Header: make(http.Header)}, nil
	})}
	for i := 0; i < 2; i++ {
		w := httptest.NewRecorder()
		a.handleUpdate(w, httptest.NewRequest("GET", "/api/update", nil))
		if w.Code != 200 || !strings.Contains(w.Body.String(), `"latestVersion":"1.0.10"`) || !strings.Contains(w.Body.String(), `"currentVersion":"`+appVersion+`"`) {
			t.Fatal(w.Code, w.Body.String())
		}
	}
	if calls != 1 {
		t.Fatal("cache did not prevent repeated GitHub requests", calls)
	}
}

func TestReleaseFailuresDoNotBecomeVersionNumbers(t *testing.T) {
	for _, tc := range []struct {
		status int
		body   string
	}{
		{403, `{}`}, {429, `{}`}, {404, `{}`}, {500, `{}`}, {200, `broken`}, {200, `{"tag_name":""}`}, {200, `{"tag_name":"v2.0.0","prerelease":true}`},
	} {
		a := &app{updateTransport: releaseTransport(func(*http.Request) (*http.Response, error) {
			return &http.Response{StatusCode: tc.status, Body: io.NopCloser(strings.NewReader(tc.body)), Header: make(http.Header)}, nil
		})}
		w := httptest.NewRecorder()
		a.handleUpdate(w, httptest.NewRequest("GET", "/api/update", nil))
		if w.Code == 200 || a.updateCache != nil {
			t.Fatal(tc, w.Body.String())
		}
		local := httptest.NewRecorder()
		a.handleVersion(local, httptest.NewRequest("GET", "/api/version", nil))
		if local.Code != 200 || !strings.Contains(local.Body.String(), appVersion) {
			t.Fatal("local version unavailable")
		}
	}
}
