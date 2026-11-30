# Work-ledger actor identity and attestation

The distributed crawl remains coordinator-free. Git still supplies the optimistic
compare-and-swap log, while OpenSSH signatures let any reviewer independently verify
which registered actor claimed, released, or completed work. Verification needs only a
ledger snapshot, the actor registry from the corresponding Git history, `ssh-keygen`,
and (optionally) a local Git ref containing result commits. It does not contact a signing
service or any other network service.

## Identity registry

The canonical registry is
`artifact-data:data/production/work-ledger/actors.json`. Commit registry changes before
workers use them so the public keys and their validity history are available beside the
ledger history. [`work-ledger-actors.example.json`](work-ledger-actors.example.json) is a
valid empty checked-in template. The populated document has this shape; private keys never
belong in the repository.

```json
{
  "version": 1,
  "actors": {
    "tokyo-01": {
      "keys": [
        {
          "public_key": "ssh-ed25519 AAAAC3... operator@example",
          "fingerprint": "SHA256:...",
          "not_before": "2026-11-30T00:00:00Z",
          "not_after": "2027-11-30T00:00:00Z"
        }
      ]
    }
  }
}
```

Actor IDs use letters, digits, `.`, `_`, and `-`. Each key has a half-open validity
window: `not_before <= signing time < not_after`. Optional `revoked_at` and
`compromised_from` timestamps invalidate signatures at or after that time. The validator
recomputes every declared fingerprint with `ssh-keygen -lf` and rejects a fingerprint
registered to more than one actor.

Generate and register a worker key as follows:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/ge-work-ledger-tokyo-01
ssh-keygen -lf ~/.ssh/ge-work-ledger-tokyo-01.pub
```

Copy the complete `.pub` line, the printed `SHA256:...` fingerprint, and an intentional
validity window into the registry. Keep the private-key file only on the worker host and
protect it with the usual filesystem and backup controls.

## Signing work

All signatures use OpenSSH detached signatures with namespace
`global-executables-work-ledger-v1`. Payloads are UTF-8 canonical JSON with sorted keys
and no insignificant whitespace. Every payload binds `kind`, actor, source, catalog
digest, and an RFC3339 UTC signing timestamp.

A claim also binds its selected units and TTL. The signature binds `started_at`, not the
changing heartbeat, so a heartbeat does not invalidate the original claim. A release
binds the exact units removed and is appended to the ledger's `audit` list. A completed
checkpoint binds the unit, final position, result commit, package version, request-policy
identifier, and a small Python/platform execution environment.

The CLI also signs partial checkpoints when an actor key is present. This lets a transition
verifier authenticate a checkpoint that returns unfinished work to the available pool;
an unsigned partial checkpoint cannot justify removing somebody else's reservation.
Zero-size hash buckets use the `empty` state and require no completion attestation. A
legacy nonempty bucket already at its end remains claimable until a worker checkpoints it
with evidence. On later catalog generations, an attested completed bucket whose size did
not change retains its per-unit catalog evidence; a bucket that grew is reopened.

The CLI signs inside each optimistic publish attempt, after it has reloaded the latest
ledger and selected the actual units:

```sh
python tools/work_ledger.py claim --source npm-registry --id tokyo-01 \
  --catalog /path/npm-packages.txt --manifest /path/npm-packages.txt.manifest.json \
  --state /path/registry-state --actor-key ~/.ssh/ge-work-ledger-tokyo-01

python tools/work_ledger.py checkpoint --source npm-registry --id tokyo-01 \
  --unit 7a --position 1234 --failures 0 --complete \
  --result-commit 0123456789abcdef0123456789abcdef01234567 \
  --request-policy npm-registry-polite-v1 \
  --actor-key ~/.ssh/ge-work-ledger-tokyo-01

python tools/work_ledger.py release --source npm-registry --id tokyo-01 \
  --actor-key ~/.ssh/ge-work-ledger-tokyo-01
```

`tools/npm_distributed_worker.sh` accepts the same settings as `ACTOR_KEY` and
`REQUEST_POLICY`. Existing unsigned callers remain compatible at the storage layer, but
the policy verifier rejects an unsigned live claim, completed unit, release, or checkpoint
that removes reserved work. A worker that sets `ACTOR_KEY` must therefore also set
`REQUEST_POLICY`.

## Offline verification

Verify a current snapshot, a transition from the previous snapshot, and result-commit
reachability with local files and refs:

```sh
python tools/work_ledger.py verify \
  --ledger /tmp/npm-ledger-after.json \
  --previous-ledger /tmp/npm-ledger-before.json \
  --registry /tmp/work-ledger-actors.json \
  --result-ref origin/artifact-data
```

The command exits nonzero and prints every policy failure. `--result-ref` is optional and
is deliberately separate from signature policy: it runs `git merge-base --is-ancestor`
for each completed unit. The verifier never fetches a ref. An auditor can reproduce an
older decision by extracting both JSON documents from the relevant `artifact-data` Git
commits and rerunning the same command. A vanished live reservation is accepted only when
the transition contains a same-actor checkpoint, a newly appended valid release signed by
the owner, or evidence that the lease had expired by the after-document timestamp.

## Rotation and compromise

For planned rotation:

1. Generate a successor key and add it to the same actor with a future or current
   `not_before`.
2. Commit the registry update before deploying the successor private key.
3. Set the old key's `not_after` to the cutover time and retain the old public-key entry.
4. Deploy the successor key. Do not delete the old registry entry: its signatures from
   the old validity window remain verifiable historical evidence.

For a lost or compromised private key, add `compromised_from` at the earliest defensible
compromise time and commit that registry change. Signatures whose payload timestamp is at
or after that time then fail; older signatures remain audit evidence. `revoked_at` has the
same time-bounded verification effect and is suitable for an administratively withdrawn
key. Add a successor key as a separate entry rather than rewriting the old key.

The signing timestamp is part of the signed payload, not a trusted timestamp-authority
statement. Git commit history and review of registry changes provide the surrounding audit
timeline; this design authenticates actors without introducing a scheduler or coordinator.
