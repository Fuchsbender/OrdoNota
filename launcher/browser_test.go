package main

import (
	"strings"
	"testing"
)

// --window-size verhindert, dass --start-maximized wirkt (2.30.1).
func TestAppWindowArgsMaximiert(t *testing.T) {
	args := appWindowArgs("/tmp/profil", "http://127.0.0.1:47110/start")
	hatMax := false
	for _, a := range args {
		if a == "--start-maximized" {
			hatMax = true
		}
		if strings.HasPrefix(a, "--window-size") {
			t.Errorf("unerwartetes Argument %q, es hebt --start-maximized auf", a)
		}
	}
	if !hatMax {
		t.Error("--start-maximized fehlt")
	}
}
