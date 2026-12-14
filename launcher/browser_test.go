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

// Unter Linux mit Wayland nativ starten, sonst nichts ergänzen (2.40.1).
func TestPlatformArgs(t *testing.T) {
	if got := platformArgs("linux", "wayland-0"); len(got) != 1 || got[0] != "--ozone-platform=wayland" {
		t.Errorf("Linux/Wayland: %v", got)
	}
	if got := platformArgs("linux", ""); len(got) != 0 {
		t.Errorf("Linux/X11: %v", got)
	}
	if got := platformArgs("windows", "wayland-0"); len(got) != 0 {
		t.Errorf("Windows: %v", got)
	}
}
