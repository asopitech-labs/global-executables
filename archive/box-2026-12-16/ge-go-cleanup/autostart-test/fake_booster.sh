#!/usr/bin/env bash
echo "$(date -u +%FT%TZ) leasing buckets 0-255 of pypi as box-owen"; echo "box-owen holds 0-255 (ttl 12.0 h)"
[ "${FAKE_FAIL:-0}" = 1 ] && { echo "the lease was refused: another live booster holds part of 0-255"; exit 4; }
while :; do sleep 5; done
