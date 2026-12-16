#!/usr/bin/env bash
setsid nohup /workspace/ge-go-cleanup/autostart-test/fake_booster.sh fakeboost pypi run >> /workspace/ge-go-cleanup/autostart-test/booster.log 2>&1 < /dev/null &
echo $! > /workspace/ge-go-cleanup/autostart-test/pid; echo "started $(cat /workspace/ge-go-cleanup/autostart-test/pid)"
