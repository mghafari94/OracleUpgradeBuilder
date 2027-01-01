Download the `.exe` file and run it. One file, nothing else to install.

- New step after the upgrade, **Finish: parameter file, Oracle Restart and oratab**: replaces the upgrade-time pfile (the old one is kept), copies missing network files, moves the Oracle Restart registration and oratab to the 19c home, restarts the database and opens the PDBs.
- No other step changed. Steps already done stay done.

The new step has not been run against a real Oracle server by the program.
