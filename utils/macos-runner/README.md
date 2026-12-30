# One job on an Apple Silicon Mac (experimental, #2819)

This provisions a disposable GitHub runner, not a release. Nothing here changes
public CI. Never register the workstation itself or use unreviewed PR code.

## Once, on an approved isolated Mac

1. Use a standard account, macOS 15+ and Homebrew. Keep the lid open, allow tens
   of GB for the image and clone. Install [Tart](https://tart.run/quick-start/):

   ```sh
   brew install openai/tools/tart gh python
   ```

   Softnet needs root to set up `vmnet`. Set the SUID bit on the root-owned
   binary rather than adding passwordless sudo: `/opt/homebrew` is writable by
   the user, so a sudoers entry for it would hand root to anything running as
   that user, while a replaced SUID binary loses the bit. Redo this after each
   `brew upgrade softnet`. Do not run this launcher as root.

   ```sh
   bin=$(brew --prefix softnet)/bin/softnet
   sudo chown root:wheel "$(readlink -f "$bin")"
   sudo chmod u+s "$(readlink -f "$bin")"
   ```

   To keep VMs off the system disk, point `TART_HOME` at an APFS volume
   (Tart's clones rely on APFS copy-on-write; exFAT turns each clone into a
   full copy).
   No NAT fallback. Softnet restricts private IPv4 but can still allow gateway,
   inbound and public traffic. Require independent firewall controls blocking host
   services, work networks and VPN routes; verify these before using `--isolated`.
   That flag is your confirmation, **not** a firewall. If unsure, use a dedicated Mac.
2. Build the local template `specter-sequoia` from a reviewed base image pinned
   by digest (tested with `sha256:9221c8e5…49738`, macOS 15.7.7):

   ```sh
   IMAGE=ghcr.io/cirruslabs/macos-sequoia-base@sha256:9221c8e58f8c16d20571fd17ea6ede7655cfb0256a9a5efc947bf81280949738 \
     ./make-template.sh
   ```

   It disables SSH and screen sharing, installs `libusb python@3.10 node@22`
   (the release job uses these instead of `setup-python`/`setup-node` on a
   self-hosted runner), replaces the default `admin` password with a random one
   stored in the host keychain and updates auto-login to match. The guest agent
   is a LaunchAgent: changing the password without auto-login leaves the next
   boot without a session and `tart exec` hangs. The script reboots once to
   prove the agent comes back. Do not add accounts, secrets, wallets or a runner.
3. From this directory try a fresh clone **without registration**:

   ```sh
   ./launch.py --isolated
   ```

   Expect a checksum check and runner version, then clone deletion. The guest
   fetches the pinned [runner](https://github.com/actions/runner/releases/tag/v2.339.1)
   each time. Review and update both version and asset SHA256 in `prepare.sh`
   when rotating releases. This pin only covers the initial download: the runner
   may subsequently auto-update to an unpinned version. Do not treat the pin as
   an end-to-end executable integrity guarantee.

## One attended job

Use a new private maintainer-only repository, no forks, no secrets (including
inherited ones), no OIDC trust, no additional workflows or pending jobs. Protect
workflow changes. Copy `smoke.yml.example` to `.github/workflows/smoke.yml` on its
protected default branch. Authenticate `gh` **on the host** with repository
administration write access for JIT runner management, ideally scoped to this repo.

```sh
./launch.py --isolated OWNER/PRIVATE-REPO
```

When prompted by the waiting message, run **Actions → Disposable Mac smoke test →
Run workflow** from the default branch. The label is for routing, not authorization:
any eligible job could claim this runner. The launcher checks visibility but not
workflow policy. Only the single-use JIT config goes through `tart exec` stdin;
the guest must be trusted. No host paths, SSH or clipboard sharing are requested.
Check **Actions** for actual success, not the listener exit code.

Ctrl-C or a 60-minute listener timeout triggers cleanup. Check `tart list` and
Settings → Actions → Runners after each run. After an interrupted clone, crash,
API failure or forced exit, stop and delete **only** the printed `specter-…`
clone with `tart stop NAME` and `tart delete NAME`, and remove its exact runner
entry if still present. Cancel any pending workflow separately.

## Release fallback: the macOS jobs of a release run

When GitHub's `macos-15` pool cannot take `Build specterd (macOS arm64)` or
`Build Electron (macOS)` of a release run, a maintainer can build them here.
They stay in the same run, so `create-release`, `SHA256SUMS`, PyPI and Docker
continue as usual. Only tags whose `release.yml` reads `vars.MACOS_RUNS_ON`
can be rescued this way. (Intel macOS is no longer built; Homebrew dropped
Intel and the x64 Python links Intel Homebrew libraries, so it could not be
reproduced here.)

```sh
./launch.py --isolated cryptoadvance/specter-desktop --release-run RUN_ID
```

`gh` needs repository admin rights (variables, runners, re-runs). Wait until
the run has **finished** (failed or cancelled): GitHub reads `vars` when an
attempt starts, so setting the variable during a running attempt has no effect
(observed on a fork: the job kept `macos-15`; after a re-run it got the label).
The launcher:

1. checks that `RUN_ID` is a finished tag-push run of `release.yml` whose
   Electron job has not succeeded;
2. creates `MACOS_RUNS_ON` holding a fresh `specter-mac-<uuid>` label (refuses
   if the variable already exists), re-runs the failed jobs and deletes the
   variable as soon as the new attempt exists;
3. serves each re-run macOS job in `needs` order (specterd if it failed, then
   Electron), one disposable VM per job, booted only once the job waits for the
   label. Before registering it refuses to start if any other job waits for
   the label, then runs a one-job JIT runner with only that label and checks
   that the job ran on this VM and succeeded;
4. cancels the run if anything fails after the hand-off, since nothing else
   will ever take the label (otherwise the next job waits 24 h). Re-run later.

Why a public repository is acceptable here: a runner takes any queued job that
matches its labels, and fork PRs run their own workflow files. A label that did
not exist when such a job was queued cannot match it, and the variable exists
only for the seconds between creating it and the re-run starting. Both jobs
run with `contents: read` and no persisted checkout token; on a self-hosted
runner they skip `setup-python`/`setup-node`, cache writes and Apple secrets.
The DMG is unsigned. specterd moves between the two VMs as a workflow artifact.

If the launcher is interrupted, check that `MACOS_RUNS_ON` is gone
(Settings → Secrets and variables → Actions → Variables) before anything else.

Offline tests: `python3 -m unittest -v` here. They simulate VM and JIT operations;
a real preflight and private smoke run are still required.
