# RK3576 fingerprint TA release

Both requests are disabled in this change. An ordinary BSP build never requests a signature. Sign once for a changed unsigned TA or a new trust anchor. Reuse the exact reviewed ZIP for every image and subsequent release.

## Before enabling the workflows

- Protect `main` and require review of the two workflows, their helpers and the pin files. Restrict the `ta-signing` environment to protected main, require independent reviewers, prevent self-review and disable bypass. Limit environment use to this signing job. Review all changes to workflows that can name that environment, since the role trusts the environment subject.
- Provision the dedicated TA role and key separately after BL32 and SDK qualification. Authorize only the reviewed us-west-2 primary key. Pin its exact ARN and SHA-256 of SPKI DER through an independent trusted channel. Keep TA signing separate from OTA signing.
- Configure read-only, single-repository checkout tokens `TA_SOURCE_READ_TOKEN` for lapis-hwserviced and `TA_INFRA_READ_TOKEN` for lapis-ota-infra. Neither goes into the signing job.
- Restrict runner group `rk3576-ta-build` to the main-branch unsigned workflow. Use a clean ephemeral Linux x86-64 runner with Python 3.12+, Git and GNU Make. No cloud credentials or signing keys belong there. Stage approved, read-only archives in `/srv/lapis-ta-inputs/sha256/`. The file `<sdk_sha256>.tar` contains the ARM32 SDK export rooted at include, lib, mk, scripts and src, excluding keys. The file `<toolchain_sha256>.tar.xz` is the unmodified Arm GCC 10.3-2021.07 arm-none-linux-gnueabihf distribution, including its top-level directory.

## Build, review and approve

1. Review a change to `ci/fpc-ta-build.json`. Set integer `schema` to 1 and boolean `enabled` to true. Include the exact reviewed hwserviced `source_commit`, `sdk_sha256` and `toolchain_sha256`. All hashes are lowercase hex. Dispatch **RK3576 unsigned fingerprint TA** from main. The direct stripped ELF target avoids the SDK signing target. Confirm the exact ELF hash against an independent build before authorizing a key.
2. Review a separate change to `ci/fpc-ta-signing.json`. Copy those five fields, then add the reviewed 40-character `infra_commit` containing tools/ta-sign, `key_arn`, `public_key_sha256`, `input_sha256` of the ELF, `build_run_id`, `build_artifact_id` and `build_archive_sha256`. IDs are decimal strings. The unsigned build summary records the coordinates. Keep this request byte-identical for promotion and image selection.
3. Dispatch **RK3576 fingerprint TA signing** on main. No dispatch arguments are accepted. Compare the run summary and linked unsigned artifact against the reviewed commit. Verify the build origin, input, SDK, compiler, signer revision and public key. Approve only the matching job. Main moving invalidates a pending approval. The signing job checks the review job's immutable signer artifact, exact executable hash and unsigned input again before requesting the short-lived identity.
4. Record the successful run ID, artifact ID, ZIP digest and per-file digests. Promote `lapis-fpc-ta` with the separate image consumer before the requested 90-day Actions retention or any shorter repository limit. Preserve the exact archive in the private manifest at `ci/ta-artifacts/<sha256>.zip`. Keep historical archives. Review the receipt digest independently. The TA signature authenticates the image, while the reviewed receipt binds its build provenance.

## Interrupted requests

Use a fresh manual dispatch after a declined review. Re-running a workflow attempt is disabled. A previous started issuance step for this input and SPKI, or a matching promoted archive, blocks another request. If signing or upload may have started, reconcile the signing audit and original run before recovery. Recover the exact ZIP when available. An uncertain outcome requires a reviewed recovery decision. Preserve Actions run history through promotion. The duplicate check assumes that history is retained and the job and issuance step names stay stable. KMS does not guarantee exactly-once signing.
