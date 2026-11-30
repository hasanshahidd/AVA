//go:build windows

package main

import (
	"avaagent/collectors"

	"golang.org/x/sys/windows/svc"
)

func isWindowsService() bool {
	ok, err := svc.IsWindowsService()
	return err == nil && ok
}

// swService adapts the agent loop to the SCM (service "AvaAgent-<profile>"):
// Stop/Shutdown end the loop; an unexpected return exits non-zero so the
// service's failure action restarts it.
type swService struct{ col *collectors.Collector }

func (s swService) Execute(args []string, r <-chan svc.ChangeRequest, st chan<- svc.Status) (bool, uint32) {
	st <- svc.Status{State: svc.StartPending}
	stop, done := make(chan struct{}), make(chan struct{})
	go func() { runAgent(s.col, stop); close(done) }()
	st <- svc.Status{State: svc.Running, Accepts: svc.AcceptStop | svc.AcceptShutdown}
	for {
		select {
		case c := <-r:
			switch c.Cmd {
			case svc.Interrogate:
				st <- c.CurrentStatus
			case svc.Stop, svc.Shutdown:
				st <- svc.Status{State: svc.StopPending}
				close(stop)
				<-done
				st <- svc.Status{State: svc.Stopped}
				return false, 0
			}
		case <-done:
			st <- svc.Status{State: svc.Stopped}
			return false, 1
		}
	}
}

func runService(col *collectors.Collector) { _ = svc.Run("AvaAgent-"+agentKey(), swService{col}) }
