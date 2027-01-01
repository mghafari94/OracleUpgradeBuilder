Download the `.exe` file and run it. One file, nothing else to install.

- Fix: PDB$SEED was left on 12.2 although the upgrade reported success, and the Finish step could not open it (ORA-16000). The Finish step now checks every container and upgrades only a PDB that is still on 12.2, then recompiles and opens the seed read only.
- No other step changed. Steps already done stay done.

The Finish step has not been run to the end against a real Oracle server by the program.
