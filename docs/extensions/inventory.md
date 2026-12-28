# Extension inventory for the proposed instance policy (#2793)

The internal IDs and exact modules are reviewed in `services/inventory.py`.
Every other extension discovered from a configured module is non-internal and
requires instance-wide admin opt-in; no second hardcoded allowlist is needed.

* Internal: `devhelp` (development tools), `electrum` (device integration),
  `notifications` (including the broadcaster), `spectrum` (node integration).
  Specter maintains these service implementations in this source tree under
  `src/cryptoadvance/specterext/`. ElectrumService declares the local Electrum
  device module; SpectrumService is local even though its backend is a dependency.
  When available in a deployment these services need no opt-in and have no
  admin disable switch. Deployment availability and endpoint auth still apply.
* Non-internal: `exfund`, `faucet`, `liquidissuer`, `stacktrack`,
  `timelockrecovery`. Their service implementations come from separate
  distributions pinned in `requirements.in` (`cryptoadvance-liquidissuer`
  and `specterext-<id>` for the others). Treat them as off until an admin
  opts in for the instance, even when bundled under the same namespace.

These are explicit policy decisions, not rules inferred from package location.
Internal module/ID mismatches and attempts to reuse a reserved internal ID
stay off. External modules must originate from the trusted configured discovery
list (not an extension's self-reported name). Invalid identities are skipped
before construction/controller import. Duplicate IDs abort startup, including
those of unclassified extensions; administrators should resolve collisions in
their configured extension list rather than silently accepting either module.
A string match does not authenticate installed code. Never use user selections
as evidence of admin consent or as wallet authorization.

## Instance selection and upgrades

Keep `config.json` → `services` as the sole instance selection. Since #1517
the general settings handler collected `service_<id>` fields for admins;
`set_active_services` passed the resulting IDs to `Specter.update_services`.
There is no populated default. The current general form has no such controls,
so saving unrelated settings could erase the selection. That save path no
longer writes it. Treat the instance config (including operator overrides)
as trusted; legacy IDs do not record historical module names. Persist only
currently discovered non-internal IDs. A previously selected unknown ID stays
inactive until its configured provider is again installed; never reuse an ID
for a different provider without revisiting this upgrade rule.

Missing or malformed lists grant nothing. Internal IDs in legacy lists have
no opt-in effect; unknown IDs have no effect without a matching discovered
provider. `User.services` is not used as instance authorization. On first load
of a legacy user record without `hidden_services`, absent `opt_out` IDs from
loaded or cataloged extensions are preserved as hidden menu choices. Routes,
callbacks, template injection, the sidebar and device choices now read the
instance policy instead of the legacy per-user selection; existing user
wallet/data authorization still applies. With login disabled, there is no
admin who can change the selection through the chooser. A disabled
non-internal extension is denied functional routes immediately, but full
unloading/re-enabling across an existing process requires a manual restart.
Jobs registered through the supplied `scheduler.add_job` are gated again at
execution, but a job already executing when disabled can finish. Extensions
cannot register jobs through the facade's `task`, `scheduler` or `modify_job`
shortcuts; those bypass the `add_job` guard and are unsupported. `add_job`,
`get_job`, and `get_jobs` return read-only job metadata, not mutable APScheduler
Job objects. The admin chooser refuses to disable an extension while any
user's saved devices require it; remove/migrate dependent wallets and devices
first.
Manual config changes or uninstall can still leave saved extension devices
unavailable, without converting or deleting their JSON. Unknown persisted
device types are also kept unavailable rather than guessed as `GenericDevice`:
without a registered class, the loader cannot safely distinguish a legacy
unknown type from an extension device. Extensions that start their own threads
or reach directly into the underlying scheduler are trusted in-process code,
not sandboxed by this policy. Stored devices from
a disabled extension remain on disk but are unavailable until it is enabled
and the process restarts; they must never be treated as generic devices.
Wallets referencing those devices are likewise unavailable while disabled;
their wallet JSON and Core data remain intact and load again after re-enable
and restart. An already-loaded wallet fails closed when its device disappears.
The guarded job callable cannot be serialized into a persistent jobstore;
only the default in-memory scheduler is supported for extension jobs.
Configured disabled source modules are read as literal catalog declarations
without importing them. `SERVICES_LOAD_FROM_CWD=True` is ignored by the instance-policy manager:
development extensions must have explicit trusted module origins in
`EXTENSION_LIST`. The standalone reflection helper remains available to
development tools but is not an opt-in or security boundary.
