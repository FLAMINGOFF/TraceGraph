# TraceGraph 5.0 · Investigation and deployment guide

TraceGraph reconstructs file versions and candidate dependencies from authorized offline logs. Start with the bundled example and a private local workspace. Network services, external feeds, hardware signing and local model calls require separate setup.

## First investigation

1. Open the desktop app. Choose English, open `Demo-01` and run a backward trace from the supplied `summary.pdf` seed with a seven-hop limit. Expect ten events and nine links. Turn on strict mode and repeat. Only the seed remains because the first upstream link depends on activity order within one process.
2. Return to the full trace and open the workbench with `Alt + W`. Select a view or type one of the search terms below. A query refers to one saved snapshot. Keep that snapshot, the query settings and the original export together.
3. Select a cited event to inspect the source. A candidate edge means that information transfer is possible. A full replacement followed by an unambiguous read can support a stronger version edge. Neither interpretation establishes the identity or intent of an operator.

| View | Search term | What to inspect |
|---|---|---|
| Evidence plan | plan | Vary the prior and compare the smallest sets of checks that cover the known issues. Joint information gain uses assumed conditional probabilities. |
| State playback | machine | Compare UTC timestamps in microseconds. Check uncertain or truncated tracks before drawing conclusions. |
| Behaviour | adaptive | Compare host-specific novelty, changes over time and abstentions. Overlapping observations are scored as a group before training on them. |
| Joint review | panel | Review evidence, objections and citations from nine deterministic roles. Optional loopback model endpoints may suggest a topic and order. |
| Alert queue | operations | Paste an approved export, check validity and conflicts, assign a review and record approval. A protected case requires a second member to approve. Jira and ServiceNow payloads stay local. |

The time view works from observed changes. The separate `tracegraph.forensics` tools compare flattened disk images, registry key metadata and exported process lists. File revisions need an explicit sequence of edits and verified digests. Preserve the originals independently.

### Reproduce the example without an installer

Use a fresh checkout and Python 3.12. These POSIX shell commands keep the demonstration separate from existing cases.

```sh
umask 077
export TRACEGRAPH_HOME="$(mktemp -d)"
seed=$(python3 -m tracegraph demo | python3 -c 'import json,sys; print(json.load(sys.stdin)["seed"])')
run=$(python3 -m tracegraph trace --case Demo-01 --seed "$seed" --max-hops 7 | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
python3 -m tracegraph insight --case Demo-01 --run "$run" --section plan
python3 -m tracegraph insight --case Demo-01 --run "$run" --section machine
python3 -m tracegraph insight --case Demo-01 --run "$run" --section panel --question 'timeline'
```

For an offline build of the same CLI run `python3 tools/build_cli.py`. Replace `python3 -m tracegraph` with `python3 build/TraceGraph-CLI.pyz` in the commands above. The archive contains application modules. Install optional libraries in the interpreter environment separately.

## Release and storage

The [build instructions](DESKTOP.md) use Python 3.12, Node 22, Rust and native Tauri prerequisites. Compare the installer digest with the [release record](../PROGRESS.md) before opening it. Test builds lack production publisher signing and Apple notarization. Follow local platform policy. Back up the complete case directory and rehearse recovery to a new directory before upgrading. Keep signing keys and recovery credentials separately.

- Keep ordinary cases on trusted private storage. Enable protected cases for authenticated collaboration. Default masking reduces exposure but searchable metadata and exports may still identify people.
- The [privacy tool](PRIVACY.md) creates a separate research projection and limits counts against a single trusted ledger. Expiration does not revoke previous exports. Hardware signing requires provisioned TPM or Secure Enclave keys and independently pinned public keys.
- Use `tracegraph.resilience` to create an encrypted checkpoint. Keep the receipt outside the replica volumes. The [incremental store](INCREMENTAL.md) reuses identical blocks and verifies them during materialization. New encryption can prevent deduplication.

## Optional gateway

Install `requirements.txt` and `requirements-enterprise.txt` in an isolated environment. Run `python -m tracegraph.gateway schema` to inspect the API. The desktop never starts this service. The [gateway guide](V5OPS.md) includes an SDK example, deployment commands, input bounds and the certificate policy.

- Serve only on a controlled network. Provide a trusted CA, server certificate and key, an explicit `providers.json` and a version 2 member policy. Each client certificate maps to a single tenant, case, account, expiry and set of methods. The case password is also required. Interactive FIDO2 policy members must use the team protocol.
- The broker profile uses signed, certificate-bound OIDC or SAML assertions and a single-use PostgreSQL challenge. Browser login remains the identity provider's responsibility. Test the policy on disposable cases and check revocation before deployment.
- Use a dedicated writable PostgreSQL instance for coordination. Evidence remains on the case volume. Verify shared filesystem locking and atomic publication before adding replicas. Configure database failover separately. A passing TCP readiness check alone cannot establish case availability.
- Backups have leased jobs. On restart a new worker can claim an expired job. Check the receipt and inspect the recovery drill before promotion. Use the TLS health endpoint and an authenticated read to verify a replacement instance.

## Reading the measurements

[Model experiments](V5MODELS.md) separately report fixed synthetic graphs, shifted scenarios, independent synthetic holdouts and coverage on OpTC. A score only indicates that the model had enough context. Neither the unlabeled slice nor the positive-only reference can establish real-world classification F1. Some synthetic scenarios still favor the original model. Independent reviewers have yet to label the 100 pairs.

[Scale measurements](SCALE.md) distinguish a complete event store from a separate fixed-degree topology. The event store accepts a restricted, ordered replay schema. Local thread latency does not measure 100 remote users. The [broker and recovery checks](V5OPS.md) exercise different storage paths.

Use `python3 tools/verify_replay.py` to check the frozen replay contract. Run `python3 -m unittest discover -s tests -v` for the wider suite. Optional dependency skips are reported separately. Hardware clients, production identity providers, cross-machine partitions and a 1 TB workload require independent validation.
