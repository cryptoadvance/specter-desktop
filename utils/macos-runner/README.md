# One job on an Apple Silicon Mac (experimental, #2819)

This provisions a disposable GitHub runner, not a release. Nothing here changes
public CI. Never register the workstation itself or use unreviewed PR code.

## Once, on an approved isolated Mac

1. Use a standard account, macOS 15+ and Homebrew. Keep the lid open, allow tens
   of GB for the image and clone. Install [Tart](https://tart.run/quick-start/):

   ```sh
   brew install openai/tools/tart gh python
   ```

   Have the administrator check [Softnet](https://github.com/cirruslabs/softnet)
   installation and privileges before enabling it. Do not run this launcher as root.
   No NAT fallback. Softnet restricts private IPv4 but can still allow gateway,
   inbound and public traffic. Require independent firewall controls blocking host
   services, work networks and VPN routes; verify these before using `--isolated`.
   That flag is your confirmation, **not** a firewall. If unsure, use a dedicated Mac.
2. Use a trusted local macOS 15 image named `specter-sequoia` with the Tart guest
   agent running as a non-root user. For example, set `IMAGE` to a reviewed
   `ghcr.io/cirruslabs/macos-sequoia-base@sha256:...` reference with its actual digest:

   ```sh
   tart clone "${IMAGE:?set a reviewed image reference}" specter-sequoia
   tart run specter-sequoia --no-clipboard --net-softnet
   ```

   In the guest change any default password, disable remote login and sharing,
   check Xcode command line tools and install `brew install libusb python@3.10 node@22`.
   Make Node 22 available on PATH (the example assumes Apple Silicon Homebrew).
   Do not add accounts, secrets, wallets or a runner. Shut down the guest cleanly.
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

Before attempting Desktop packaging, separately review the source SHA, run and
both backend artifact IDs and hashes, then adapt `build-electron-macos` for an
unsigned private workflow. Do not copy release privileges or publish test outputs.

Offline tests: `python3 -m unittest -v` here. They simulate VM and JIT operations;
a real preflight and private smoke run are still required.
