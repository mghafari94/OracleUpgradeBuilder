# 3.12.0

Two new steps.

- **Upgrade the time zone file (CDB and PDBs)**, after the upgrade and before the test. PDB$SEED cannot be changed.
- **Set compatible=19.0.0**. In the fail over plan it comes before the test. In the primary and standby plans it comes
  near the end: every standby first, then the primary. After it there is no way back to 12.2.
