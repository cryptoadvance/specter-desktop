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
list (not an extension's self-reported name), and duplicate IDs are rejected.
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
provider. `User.services` is separate and is not migrated. This policy layer
alone does not replace the draft's remaining per-user gates.
