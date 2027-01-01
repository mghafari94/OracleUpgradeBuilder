Download the `.exe` file and run it. One file, nothing else to install.

- New page "Components": detects the components of every container and shows which may be removed and why not.
- Workspace Manager (OWM) and Oracle Text (CONTEXT) can be removed when no user object uses them. XDB is mandatory and cannot be removed.
- Removal cannot be undone: have a backup or restore point. Best done before the upgrade, on the copy that is upgraded.
- Detection and removal were tested on an Oracle 21c XE lab, not on 12.2 or 19c.
- Includes the 3.8.4 fix of the Finish step (PDB upgrade refused with "[CDB$ROOT] is INVALID").
