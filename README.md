# Pamir RK3576 Linux BSP

Manifest for the Pamir RK3576 Linux 6.1 BSP: a Debian Bookworm arm64 server
image with seamless A/B slots, runtime OTA, and a Nix-primary userland, produced
by the mkosi rootfs builder and assembled with Google's `repo` tool.

This repository hosts a single manifest. `repo init` selects `default.xml`
(which includes `rk3576-debian-ab.xml`) automatically; no `-m` flag is required.

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Sync the tree](#2-sync-the-tree)
3. [Build update.img](#3-build-updateimg)
4. [Flash](#4-flash)
5. [What the image provides](#5-what-the-image-provides)
6. [Updating the package pool](#6-updating-the-package-pool)

## 1. Prerequisites

### 1.1 repo tool

```bash
mkdir -p ~/.local/bin
curl https://storage.googleapis.com/git-repo-downloads/repo > ~/.local/bin/repo
chmod a+x ~/.local/bin/repo
export PATH="$HOME/.local/bin:$PATH"
```

### 1.2 GitHub CLI

Most BSP component repositories are private, and the cross-toolchain and mkosi
package pool are delivered as GitHub Release assets. Authenticate before syncing:

```bash
gh auth login          # or: export GH_TOKEN=<token>
```

### 1.3 Host environment

- Linux x86_64 host. Long-lived CI runners should use Debian Trixie or another
  distribution with Python 3.12 or newer available as `/usr/bin/python3`.
- The build tree must reside on an `ext4`, `xfs`, `btrfs`, `f2fs`, or `zfs`
  filesystem. `overlayfs`, NTFS, and network mounts are rejected.
- The build user must own the tree and have working `sudo`; image packing and
  the Nix bootstrap require it. Do not run the build itself under `sudo`.
- Network access is required at build time (debootstrap, the Nix release, and
  the Release-asset fetches).
- `qemu-user-static` binfmt must be registered: the rootfs is assembled in an
  arm64 chroot under qemu on the x86_64 host.

### 1.4 Host packages

```bash
sudo apt-get install -y \
    awscli bc binfmt-support binutils binutils-aarch64-linux-gnu bison \
    btrfs-progs build-essential ca-certificates cargo cryptsetup-bin cmake \
    coreutils cpio curl \
    debhelper debianutils debootstrap device-tree-compiler diffutils \
    devscripts dh-golang docker.io dosfstools dpkg-dev \
    e2fsprogs erofs-utils fakeroot f2fs-tools file findutils flex gcc g++ \
    gawk gh git golang-go grep gzip just libgmp-dev libmpc-dev \
    libncurses-dev libssl-dev lz4 make mkosi mount mtd-utils mtools \
    ntfs-3g openssl pkg-config python3 python-is-python3 qemu-user-static \
    reprepro rsync rustc scons sed squashfs-tools sudo systemd-container tar \
    uidmap unzip util-linux xz-utils zstd
```

`mkosi` is the rootfs builder and must be version 25 or newer; the tree is
tested against v26. On older distributions, install it from PyPI
(`pipx install mkosi`) or from backports.

`uv` maintains the BSP helper tooling environment. Install it on long-lived
build hosts:

```bash
tmp="$(mktemp)"
curl -fsSL https://astral.sh/uv/install.sh -o "$tmp"
UV_INSTALL_DIR="$HOME/.local/bin" sh "$tmp"
rm -f "$tmp"
```

The default Lapis configuration builds `lapis-ota`, `lapis-hwserviced`, and
`updateEngine` from source. Install a Rustup-managed stable toolchain with the
aarch64 target, then install the Rust packaging helpers:

```bash
tmp="$(mktemp)"
curl -fsSL https://sh.rustup.rs -o "$tmp"
sh "$tmp" -y --profile minimal --default-toolchain stable
rm -f "$tmp"
export PATH="$HOME/.cargo/bin:$PATH"
rustup toolchain install stable --profile minimal \
    --component rustfmt --component clippy \
    --target aarch64-unknown-linux-gnu
rustup default stable
cargo install --force cross cargo-deb
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Log out and back in, or restart the runner service, after changing Docker group
membership.

The SDK's `check-package.sh` reports any remaining missing tool on first run
with the exact `apt-get install` line to fix it.

For long-lived CI hosts, prefer the source-controlled dependency contract in
`bsp-tools/ci/build-deps.sh`. The runner bootstrap script installs that exact
package list plus the non-apt runner tools (`repo`, `uv`, Rustup, `cross`, and
`cargo-deb`). The preflight scripts verify host tools, kernel headers,
qemu-aarch64 binfmt, Docker, S3/GitHub auth, and post-sync BSP artifacts before
`all-release` starts.

## 2. Sync the tree

```bash
mkdir -p ~/pamir-rk3576 && cd ~/pamir-rk3576
repo init -u https://github.com/pamir-ai-pkgs/manifest -b main
repo sync -j"$(nproc)" --fetch-submodules --verify
```

`--verify` is required. The post-sync hook in `linux-rockchip-bsp-tools` runs
only under `--verify`, and it fetches the AArch64 cross-toolchain, the mkosi
package pool, and source-build submodules such as the `lapis-hwserviced` FPC
vendor crate. Without these flags, `repo sync` can still exit 0, but the
toolchain, `mkosi/packages/`, or source-build dependencies are absent and the
build fails.

The FPC vendor crate remains a Git submodule owned by `lapis-hwserviced`; do
not duplicate that gitlink as a manifest project. The verified post-sync hook
runs `git submodule update --init --recursive`, so the parent repo stays the
single source of truth for the submodule commit.

To fetch those assets by hand:

```bash
bsp-tools/fetch-prebuilts.sh        # cross-toolchain
mkosi/scripts/fetch-packages.sh     # mkosi package pool (latest release)
```

## 3. Build update.img

### CI images from an unpublished Nix build

Lapis can build and cache a closure before its required OS is offered through OTA.
Run `Nix Package Build (dev)` on Lapis main with the intended floor (for example,
`0.3.0-rc.1`), then run `Nix Image Seed (dev and SIT)` with that successful build
run ID. Neither workflow advances an update channel.

For a manual image build, provide the seed workflow's run ID as `nix_seed_run_id`.
For a tagged recipe, commit `ci/nix-image-seed.json` before creating the tag:

```json
{"seed_run_id": "SUCCESSFUL_SEED_WORKFLOW_RUN_ID"}
```

The manifest's `external/lapis` revision must equal the selected closure's source
commit. A dispatch input and committed seed pin must agree if both are present.
CI refuses untrusted/failed builds, source mismatches and an image version below
the closure's OS floor. The dev and secure legs receive dev- and SIT-signed
manifests for the same closure and version. Existing image signature/hash checks
remain mandatory; selection provenance is uploaded as `nix-seed-selection-dvt`.

Seed artifacts are retained for 30 days. Complete both the RC and final image
builds within that window. Later Nix publication selects the original **build**
run ID, not the seed run ID, and reuses its version and closure. Publication and
SIT promotion still require the appropriate channel's OS OTA prerequisite.
Without a seed input or pin, CI retains the existing published-bootstrap path.

### Fingerprint TA promotion and image assembly

The image switch in `ci/fpc-ta-artifact.json` defaults to
`{"schema":1,"enabled":false}`. Build, signing, promotion and activation are
separate reviews. The BSP release workflow never requests a TA signature.

**Promotion.** Use a clean checkout of this private manifest at the reviewed
signing request. Build `tools/ta-sign` from the exact reviewed
`lapis-ota-infra` main commit in `ci/fpc-ta-signing.json` with Go 1.26.11.
Prepare an external proposal file with the following fields only.

| Field | Value |
|---|---|
| `schema`, `enabled` | Integer 1 and boolean true |
| `run_id`, `artifact_id` | Decimal strings from the successful manual signing run on manifest main |
| `archive_sha256` | SHA-256 of the exact uploaded ZIP, without a prefix |
| `receipt_sha256`, `signed_sha256` | SHA-256 of the exact receipt and signed TA from that run |
| `signing_pin_sha256` | SHA-256 of the signing request JSON bytes at that run's commit |
| `mkosi_commit` | Full commit for the reviewed mkosi release that supports the staged tree |

Use lowercase hexadecimal for all hashes. While the Actions artifact is still
available, authenticate `gh` with read access and run the following command.

```bash
python3 ci/stage-fpc-ta.py promote /path/to/proposed-pin.json --verifier /path/to/ta-sign
```

The command validates GitHub provenance, every digest, receipt fields and the
offline signature. It creates `ci/ta-artifacts/<archive_sha256>.zip` and
the matching `.json` snapshot of the signing request. Preserve both files
unchanged. Submit the pair for review with the proposed pin, signing run URL
and artifact ID in the PR. Reviewers must independently check the successful
workflow and exact artifact digest before merging. Promotion leaves the
active image pin unchanged. Preserve historical pairs for rebuilds.

**Activation.** In a later reviewed change, pin the matching mkosi commit
in `rk3576-debian-ab.xml` and install the approved proposal as
`ci/fpc-ta-artifact.json`. Confirm the SDK supplies ARM64 libteec.so.1 and
the intended OP-TEE firmware trusts the public key before activation.

Use the matching workflow revision for a release. Each SDK's selected manifest
must match the workflow's image pin. CI builds the verifier from the archived
signing request's infrastructure commit and verifies the committed ZIP offline.
A new signing request or expiry of the original Actions upload leaves prior
images reproducible. Each selected leg stages only the UUID-named TA under
`$SDK_DIR/lapis-fpc-tee/` for mkosi to copy into `/usr/lib/optee_armtz/`.
The release job clears the dedicated staging directories on exit.

Run the offline consumer tests with `python3 ci/test-stage-fpc-ta.py`.

### Local build

```bash
./build.sh rockchip_rk3576_lapis_defconfig    # select the Lapis configuration
./build.sh                                     # U-Boot + kernel + rootfs + firmware
```

The flashable image is written to `rockdev/update.img`, alongside the
per-partition images (`MiniLoaderAll.bin`, `uboot.img`, `boot.img`,
`rootfs.img`, `userdata.img`). To repack only the image after a component
rebuild:

```bash
./build.sh updateimg
```

For CI releases, use the release target so the build system writes a structured
release directory:

```bash
./build.sh all-release:ci:<build-id>
```

The CI helper in `bsp-tools/ci/build-and-upload-release.sh` adds
`release-notes.md`, `github-release.v1.md`, `github-release.v1.json`,
`artifact-inventory.v1.json`, `build-info.v1.json`, `packages-lock.v1.json`,
`repo-projects.v1.json`, and `SHA256SUMS` to candidate/stable release
directories before uploading them to S3.

### CI/CD release flow

The manifest repository owns full BSP image builds. Component repositories should
run their own smaller checks; they do not trigger complete firmware builds
directly.

The workflow reads private BSP repositories through the repository secret
`PAMIR_GITHUB_TOKEN`. The token must have private `repo` read access across the
`pamir-ai-pkgs` BSP repositories. The EC2 runner's IAM role provides S3 access;
do not add AWS keys to GitHub secrets.

- Pushes to `main` do **not** build images. Component revisions in
  `rk3576-debian-ab.xml` are explicit pins; merging a component does not move them.
  Release candidate pins may remain on their release branch/tag without promotion to main.
- New builds target **DVT only**. Candidate and stable tags produce two images and
  signed RAUC bundles, serially: development and production (the existing `secure`
  configuration). EVT3 artifacts and historical tags remain available.
- Tag `rk3576-vX.Y.Z-rc.N`: build the pinned candidate and attach its artifacts to
  a GitHub prerelease. DVT development lives under
  `s3://lapis-os-artifacts/pamir-rk3576/candidates/<tag>-dvt/<run-id>-<attempt>/`;
  production lives under `<tag>-dvt-sec/<run-id>-<attempt>/` in the same directory.
  No automatic OTA publication occurs for an RC.
- Tag `rk3576-vX.Y.Z`: build a pinned final release. Development artifacts live
  under `s3://lapis-os-artifacts/pamir-rk3576/releases/<tag>-dvt/`, production
  under `<tag>-dvt-sec/`. Tag builds do not publish OS OTA offers. After validation,
  use **Publish existing DVT OTA**, or explicitly enable `publish_ota` on a stable
  manual build: development publishes to `lapis/dev`, production to `lapis/sit`,
  never `prod`.
- Manual image dispatch still supports `scratch`, `dev`, `candidate`, `stable`
  and historical `nightly` tags. Untagged scratch/dev runs build only a DVT dev
  image, without a RAUC bundle. Tagged runs build both postures and preserve
  the exact image version, including `-rc.N`.
- Candidate and stable builds require commit/tag-pinned component sources.
  The published manifest tag is immutable. An orchestration repair may execute
  from another branch while building that same pinned tag.
- DVT pointers use `dvt-latest.json`, `dvt-dev-latest.json` and
  `dvt-sec-latest.json`; GitHub checksum assets use `SHA256SUMS-dvt` and
  `SHA256SUMS-dvt-secure`. The first DVT leg creates the release notes; the
  production leg appends its rows.

### Publish an existing DVT OTA

Use **Actions → Publish existing DVT OTA**; this does not rebuild an image.
Select the release tag, original build ID (`RUN_ID-ATTEMPT`) and channel:
`dev` selects the DVT development bundle; `sit` selects production and accepts
final versions only. Verification-only is enabled by default; clear it to
publish after verification. RC versions retain their full `-rc.N` suffix.

The job downloads the release manifest/checksums and the matching bundle and
U-Boot from the artifact bucket. It checks source pins against the tag, hashes,
the RAUC signature against the pinned image CA, version and compatibility ID.
It builds/tests the publisher from the pinned BSP tools revision, using that
publisher's exact server-schema dependency. The native `lapis-ota-build` runner
role in account `322551983552`, `us-west-2`, supplies AWS access; no laptop SSO,
stored AWS key or cross-account assume-role is needed. The GitHub token also
needs read access to `Pamir-AI/lapis-ota-server` for that dependency.

After publishing, it verifies the signed live offer's bundle/U-Boot hashes and
that the installed version is not offered again. An already-live matching
release is a no-op; mismatched or newer offers stop publication. S3 objects and
DynamoDB release records remain immutable. A partially uploaded release that
has not been registered requires inspection before retrying; the publisher
will not silently overwrite its objects.

DVT still uses the shared `lapis` OTA identity: any remaining EVT3 devices on
the selected channel would receive the DVT offer. Retiring EVT3 builds does
not add device-side filtering. This workflow does not publish to `prod`.

### Nightly builds

**Paused:** the nightly workflow is disabled in GitHub and its cron trigger
has been removed. No rc.3 branch selection or new nightly infrastructure is
being introduced. The manual stager and historical tooling below are retained
for reference; they are not the current release process.

1. **Select.** In the manifest repository and in every component repository
   the manifest names, every open pull request that carries the `nightly`
   label, is not a draft, targets the default branch, and whose head commit's
   own CI is green (a commit with no checks at all counts as green). Attach
   the label to opt a pull request in; remove it to opt out. Pull requests
   sharing a head branch name across repositories travel together as one
   group, so a change that spans repositories is either in the nightly on
   every side or on none.
2. **Stage.** `ci/nightly-stage.py` creates `nightly/YYYY-MM-DD` from the
   default branch in all of those repositories (every one, whether or not it
   has a labelled pull request) and merges the selected groups in, server
   side, oldest group first. A merge conflict anywhere in a group rolls the
   group's repositories back to where the group found them and skips every
   member; the night continues with the rest. Rerunning the same date
   rebuilds the night rather than extending it: every nightly branch is
   moved back to its default branch as it stands now and the pull requests
   labelled now are merged again, so a rerun picks up fixes merged in
   between and drops pull requests that lost the label. That rebuild and
   the rollback are the only times a nightly branch moves backwards; earlier
   tags of the same date keep their artifacts, but the component commits
   they pin may no longer be reachable from any branch.
3. **Pin and tag.** The stager commits `rk3576-debian-ab.xml` on the manifest
   repository's nightly branch with every project pinned to its nightly
   commit (`revision="<sha>" upstream="refs/heads/nightly/YYYY-MM-DD"`), plus a
   `nightly.json` record of what went in and what was skipped, and tags that
   commit `rk3576-vX.Y.Z-nightly.N`. `X.Y.Z` is read from
   `bsp-tools/release/NEXT_VERSION` at the bsp-tools nightly tip; `N` is one
   more than the highest existing nightly tag for that version. Changing
   `NEXT_VERSION` after a release opens the next cycle and restarts the
   counter; the stager refuses to run if `rk3576-vX.Y.Z` is already tagged.
4. **Build.** The tag push triggers `rk3576-bsp-release.yml` as described
   above. The run's job summary lists the included and skipped pull requests.

Nightlies are not published to any OTA channel. Their RAUC bundles are on S3
under the prefixes above and attached to the GitHub prerelease.

Retention is 14 days. The scheduled run's `prune` job deletes `nightly/*`
branches older than that in every repository, then removes the expired
nightlies' `nightly/<tag>/` and `nightly/<tag>-sec/` S3 prefixes and their
GitHub prereleases. The newest nightly is always kept, and nightly tags are never
deleted: they are the version record and the counter.

Dispatch inputs: `date` reruns or pre-stages a specific day, `dry_run`
selects and reports without writing anything, `prune` runs the prune job on a
manual run. To rebuild an existing nightly, dispatch the release workflow with
channel `nightly` and the tag as `manifest_ref`.

For nightlies `PAMIR_GITHUB_TOKEN` additionally needs `contents: write` (branch
and tag creation, server-side merges) and `pull-requests: read` on the
manifest repository and on every repository the manifest names. The tag must
be pushed with that token, not the workflow's own `github.token`, or the push
triggers no build.

Local checks: `python3 ci/test-nightly-stage.py` exercises the stager against
an in-memory GitHub; `ci/test-resolve-params.sh` and
`.github/act/release-matrix/run-matrix.sh` cover the nightly channel of the
release workflow.

Candidate and stable GitHub Releases are lightweight publication records. They
attach `release-notes.md`, `github-release.v1.json`, `manifest.xml`,
`SHA256SUMS`, `artifact-inventory.v1.json`, `build-info.v1.json`,
`packages-lock.v1.json`, and `repo-projects.v1.json`. Full `update.img`,
`update-ab.img`, rootfs/userdata images, package payloads, kernel binaries,
logs, and validation evidence remain in private S3 and are linked from the
GitHub Release body and artifact inventory.

Source checkout caching is runner-local, not stored in GitHub Actions cache.
The self-hosted runner keeps a persistent `repo --mirror` checkout at
`/srv/bsp/repo-mirror` and channel workspaces under
`/srv/bsp/workspaces/pamir-rk3576-<channel>`; the secure EVT3 leg builds in
its own `pamir-rk3576-secure` workspace so its firmware and RAUC bundle can
never pick up the dev leg's outputs. The release driver refreshes the
mirror first, then initializes the workspace with
`--reference=/srv/bsp/repo-mirror` and runs `repo sync --current-branch
--fetch-submodules --optimized-fetch --prune --fail-fast --verify`. If a
workspace becomes dirty or corrupt, delete only that channel workspace; the
mirror remains the object cache for the replacement checkout.
Do not use `repo sync --force-checkout` by default, because release correctness
depends on failing when a runner worktree contains unexpected local changes.
Tool caches are separate from source checkouts: `XDG_CACHE_HOME=/srv/bsp/cache`
for mkosi, `UV_CACHE_DIR=/srv/bsp/uv-cache`, and
`PRE_COMMIT_HOME=/srv/bsp/pre-commit-cache`.

Only channel pointers are mutable:

```text
s3://lapis-os-artifacts/pamir-rk3576/channels/<channel>/latest.json
```

All build and release prefixes are immutable.

### Release metadata ownership

The workspace-level BSP changelog and source-controlled release templates live
in `bsp-tools/release/`. The manifest exposes them at the BSP root with
`linkfile` entries:

- `CHANGELOG.md` -> `bsp-tools/release/CHANGELOG.md`
- `RELEASE.md` -> `bsp-tools/release/README.md`

Generated CI release files are artifacts, not source files. Do not commit
generated release inventories, package locks, checksums, or release notes back
to the manifest.

## 4. Flash

Place the board in Maskrom mode (or Loader/rockusb mode), connect USB-C, then
flash the full image:

```bash
./rkflash.sh update                 # full update.img
```

Or use Rockchip's tool directly:

```bash
upgrade_tool uf rockdev/update.img
```

A full `update.img` flash provisions both A/B slots and the userdata partition.
Run `./rkflash.sh` with no arguments for the partition list and single-partition
reflashes.

## 5. What the image provides

- **Seamless A/B** — two rootfs slots (`system_a` / `system_b`) selected by
  U-Boot via the Android-style `slot_suffix`; OTA writes the inactive slot and
  switches on a healthy boot.
- **Runtime OTA** — `lapis-ota` drives `updateEngine` against the A/B slots;
  mark-success is automatic after a good boot.
- **Persistence** — `/var`, `/home`, `/root`, NetworkManager state, SSH host
  keys, machine-id, and the Nix store live in the `userdata` partition and
  survive slot switches; the rootfs slots remain reproducible.
- **Nix-primary userland** — the Nix store resides in `userdata`, outside the
  A/B pair, bind-mounted at `/nix`; user software is managed through Nix.

## 6. Updating the package pool

The mkosi package pool is published as a Release asset on `linux-rockchip-mkosi`
and is always fetched at its latest release; no tag or checksum is pinned. To
publish a new pool, rebuild the tarball and its `.sha256` and upload both to a
new Release under the same asset names. The next `repo sync --verify` picks it
up.
