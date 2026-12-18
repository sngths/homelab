package xiaomi

import (
	"errors"
	"sync"
	"sync/atomic"
	"testing"
)

type fakeCloud struct {
	id           int
	passToken    string
	rotatedToken string
	onRequest    func(c *fakeCloud, baseURL, apiURL, params string) ([]byte, error)
}

func (f *fakeCloud) LoginWithToken(userID, passToken string) error {
	f.passToken = passToken
	if f.rotatedToken != "" {
		f.passToken = f.rotatedToken
	}
	return nil
}

func (f *fakeCloud) UserToken() (string, string) {
	return "2771072145", f.passToken
}

func (f *fakeCloud) Request(baseURL, apiURL, params string, headers map[string]string) ([]byte, error) {
	return f.onRequest(f, baseURL, apiURL, params)
}

func resetXiaomiState(t *testing.T) {
	t.Helper()
	origNewCloud := newCloud
	origPatch := patchTokenConfig
	origTokens := tokens
	origClouds := clouds

	tokens = map[string]string{"2771072145": "V1:initial-pass-token"}
	clouds = nil

	t.Cleanup(func() {
		newCloud = origNewCloud
		patchTokenConfig = origPatch
		tokens = origTokens
		clouds = origClouds
	})
}

func TestCloudRequestAutoRefreshOn401AndTokenRotation(t *testing.T) {
	resetXiaomiState(t)

	var loginCalls atomic.Int32
	var persistedMu sync.Mutex
	var persistedTokens []string

	patchTokenConfig = func(userID, token string) error {
		persistedMu.Lock()
		persistedTokens = append(persistedTokens, userID+"="+token)
		persistedMu.Unlock()
		return nil
	}

	var expired atomic.Bool
	newCloud = func() cloudClient {
		n := int(loginCalls.Add(1))
		fc := &fakeCloud{id: n}
		if n == 2 {
			fc.rotatedToken = "V1:rotated-pass-token"
		}
		fc.onRequest = func(c *fakeCloud, baseURL, apiURL, params string) ([]byte, error) {
			if c.id == 1 && expired.Load() {
				return nil, errors.New("401 Unauthorized")
			}
			return []byte(`{"ok":true}`), nil
		}
		return fc
	}

	// 1) Initial request succeeds using cloud #1
	res, err := cloudRequest("2771072145", "cn", "/v2/device/miss_get_vendor", "{}")
	if err != nil || string(res) != `{"ok":true}` {
		t.Fatalf("initial request failed: res=%q err=%v", res, err)
	}
	if got := loginCalls.Load(); got != 1 {
		t.Fatalf("expected 1 login, got %d", got)
	}

	// 2) Simulate 7-day serviceToken expiry -> cloud #1 returns 401 -> auto refresh to cloud #2 & retry succeeds
	expired.Store(true)
	res, err = cloudRequest("2771072145", "cn", "/v2/device/miss_get_vendor", "{}")
	if err != nil || string(res) != `{"ok":true}` {
		t.Fatalf("request after 401 should auto-refresh and succeed: res=%q err=%v", res, err)
	}
	if got := loginCalls.Load(); got != 2 {
		t.Fatalf("expected 2 logins (initial + 1 refresh), got %d", got)
	}

	// 3) Verify rotated passToken was persisted and stored in tokens map
	if got := tokens["2771072145"]; got != "V1:rotated-pass-token" {
		t.Fatalf("expected rotated passToken in memory, got %q", got)
	}
	persistedMu.Lock()
	defer persistedMu.Unlock()
	if len(persistedTokens) != 1 || persistedTokens[0] != "2771072145=V1:rotated-pass-token" {
		t.Fatalf("expected rotated passToken persisted once, got %v", persistedTokens)
	}
}

func TestCloudRequestConcurrent401SingleRefresh(t *testing.T) {
	resetXiaomiState(t)

	var loginCalls atomic.Int32
	patchTokenConfig = func(userID, token string) error { return nil }

	var expired atomic.Bool
	bothEntered401 := make(chan struct{})
	var waiting401 atomic.Int32

	newCloud = func() cloudClient {
		n := int(loginCalls.Add(1))
		return &fakeCloud{
			id: n,
			onRequest: func(c *fakeCloud, baseURL, apiURL, params string) ([]byte, error) {
				if c.id == 1 && expired.Load() {
					// Synchronize both cameras hitting 401 on the same stale session
					if waiting401.Add(1) == 2 {
						close(bothEntered401)
					} else {
						<-bothEntered401
					}
					return nil, errors.New("401 Unauthorized")
				}
				return []byte(`{"ok":true}`), nil
			},
		}
	}

	if _, err := cloudRequest("2771072145", "cn", "/ping", "{}"); err != nil {
		t.Fatalf("warmup failed: %v", err)
	}
	expired.Store(true)

	var wg sync.WaitGroup
	errs := make(chan error, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, err := cloudRequest("2771072145", "cn", "/v2/device/miss_get_vendor", "{}")
			errs <- err
		}()
	}
	wg.Wait()
	close(errs)

	for err := range errs {
		if err != nil {
			t.Fatalf("concurrent request failed: %v", err)
		}
	}
	if got := loginCalls.Load(); got != 2 {
		t.Fatalf("expected exactly 1 refresh login for concurrent 401s (total 2 logins), got %d", got)
	}
}

func TestCloudRequestNon401DoesNotRefresh(t *testing.T) {
	resetXiaomiState(t)

	var loginCalls atomic.Int32
	patchTokenConfig = func(userID, token string) error { return nil }

	newCloud = func() cloudClient {
		n := int(loginCalls.Add(1))
		return &fakeCloud{
			id: n,
			onRequest: func(c *fakeCloud, baseURL, apiURL, params string) ([]byte, error) {
				return nil, errors.New("500 Internal Server Error")
			},
		}
	}

	_, err := cloudRequest("2771072145", "cn", "/v2/device/miss_get_vendor", "{}")
	if err == nil || err.Error() != "500 Internal Server Error" {
		t.Fatalf("expected 500 error, got %v", err)
	}
	if got := loginCalls.Load(); got != 1 {
		t.Fatalf("non-401 error should not trigger refresh, got %d logins", got)
	}
}
