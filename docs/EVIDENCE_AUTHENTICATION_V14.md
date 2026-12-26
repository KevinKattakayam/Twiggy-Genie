# Local recovery evidence authentication: V14

This is an opt-in local enhancement to the existing SQLite recovery laboratory, not a production disaster-recovery system. It authenticates already-captured identified cart evidence and minimal committed order placement/cancellation **event references**. It does not contain an order snapshot, reconstruct an order or proposal, authorize checkout, establish an external merchant outcome, or prove evidence completeness. The reference file, backup, evidence destination, and key directory used in tests were on the same host. Primary commit, file publication, and reference acknowledgment remain separate writes; unknown or uncaptured tail events cannot be inferred.

## Trust and keys

The operator-controlled recovery reference and an independently permission-protected local key directory are trust roots. A principal who can alter the trusted key directory, compromise the signing process, or replace both the trusted reference and trusted key configuration is outside this authentication boundary. The signed canonical message is domain-separated by record type and binds schema version, producer label, public-key identity, evidence identity and digest, stream identity, sequence, and recovery binding; cart signatures additionally bind the backup digest. The implementation uses Ed25519 from the existing pinned `cryptography` library. SHA-256 is used as a content/key identifier, not represented as a signature.

A trusted local operator explicitly creates an existing absolute, owner-owned mode-0700 key directory and enables authentication for an already enrolled recovery reference:

```
python -m backend.evidence_auth_v14 enable \
  --reference /absolute/path/to/reference.json \
  --key-directory /absolute/path/to/private-keys --evidence-directory /absolute/path/to/evidence \
  --producer deployment-name
export TWIGGY_EVIDENCE_KEY_DIRECTORY=/absolute/path/to/private-keys
```

The process creates raw Ed25519 private and public key files with mode 0600 and fsyncs them before updating the protected reference. Private keys never enter the database, source tree, exported evidence or command output. The public-key identifier is a SHA-256 fingerprint. Configure file backup, access and deletion policies appropriate to the deployment: losing private keys prevents new signing; losing historical public keys prevents historical verification. Secure deletion of keys, key distribution, revocation, external key management, encrypted storage, and an independent trust domain are not implemented. Local file permissions limit access but do not encrypt evidence or keys at rest. Key and evidence directories must be separate, outside the project source tree, and neither may contain the other. Their normalized no-symlink paths and device/inode identities are checked at configuration and before publication; the configured identities are pinned. These checks do not establish independent failure domains or guard against every possible mount arrangement.

Rotate only as a trusted operator while the reference is READY:

```
python -m backend.evidence_auth_v14 rotate \
  --reference /absolute/path/to/reference.json --key-directory /absolute/path/to/private-keys
```

The active key changes for new signatures; previous public keys are retained for historical verification. The operator must retain an old private key while unanchored exports might still need it. Signature files use an evidence/key-specific name so rotation after publication but before reference acknowledgment cannot overwrite a different signature. Orphan files may remain after interruption; review them under the operator's retention policy. A signed sidecar and its anchor are separate writes, and a missing key or sidecar fails closed rather than becoming a signed success.

## Verification and recovery

The cart coverage CLI accepts `--key-directory` and `--require-authenticated`. It reports authenticated counts only for verified observed exports and retains `tail=UNKNOWN`. Previously anchored unsigned events remain `UNSIGNED_LEGACY`; strict authenticated inspection rejects them. `reconstruct_fenced(..., key_directory=..., require_authenticated=True)` requires a valid signature and protected reference, checks the existing backup, revision and state preconditions, and leaves admission blocked. To recover explicitly trusted historical unsigned evidence after enabling authentication, an operator must deliberately pass `allow_unsigned_legacy=True`; that result is labeled `UNSIGNED_LEGACY`, never authenticated. Without an authentication policy or strict flag the pre-existing unsigned laboratory behavior is retained and labeled `UNSIGNED`.

For order events, `python -m backend.evidence_auth_v14 verify-order --reference ... --key-directory ... --evidence-directory ... --event-id ...` verifies a signed local event reference without opening the primary database. The result is historical and non-authorizing; it cannot establish merchant execution or order-state reconstruction. Existing already-acknowledged unsigned order events are not retroactively authenticated. The normal order worker verifies an enabled signature before acknowledging a newly exported event. These checks do not protect against loss of a commit before export or malicious activity by a principal that controls the designated trust roots.
