# Extension inventory for the proposed instance policy (#2793)

This is the reviewed list for the default catalog, not a claim that the draft
already enforces it. The exact module/ID pairs live in `services/inventory.py`.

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
Review additions before enabling them. Unknown or mismatched identities must
stay off and be flagged for classification. Reject duplicate IDs at discovery;
a string match cannot authenticate installed code. Never use user selections
as evidence of admin consent or as wallet authorization.

## Instance selection and upgrades

Keep `config.json` → `services` as the sole instance selection. Since #1517
the general settings handler collected `service_<id>` fields for admins;
`set_active_services` passed the resulting IDs to `Specter.update_services`.
There is no populated default. The current general form has no such controls,
so saving unrelated settings could erase the selection. That save path no
longer writes it. Treat the instance config (including operator overrides)
as trusted; legacy IDs do not record historical module names. Preserve known
optional IDs, but require a matching reviewed module at use time. Never reuse
an ID for a different provider without revisiting this upgrade rule.

Missing or malformed lists grant nothing. Internal and unknown IDs in legacy
lists have no effect. `User.services` is separate and is not migrated. This
policy layer alone does not replace the draft's remaining per-user gates.
