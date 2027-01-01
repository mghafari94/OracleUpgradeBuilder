Download the `.exe` file and run it. One file, nothing else to install.

- Fix: upgrading a PDB that was left on 12.2 stopped with "[CDB$ROOT] is INVALID" although every component of the root was valid. Old error rows of an earlier run are now saved to a file and cleared with catctl.pl -F before the PDB is upgraded.
- No other step changed. Steps already done stay done.

Tested on a real Oracle 21c XE lab with a PDB$SEED marked as outdated: the refusal was reproduced and the Finish script ran to the end. It has not been tested on a 12.2 to 19c upgrade.
