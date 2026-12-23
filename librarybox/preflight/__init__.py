"""Pre-boot / pre-install hardware checks for the Library Box appliance.

I14: memory capacity is measured, never assumed. `memtier` is the detector;
nothing outside this package is allowed to hardcode a RAM figure — every
capacity-dependent decision reads a tier name resolved here against
`policies.yaml`'s `hardware:` block.
"""
