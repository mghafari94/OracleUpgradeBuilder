Download the `.exe` file and run it. One file, nothing else to install.

- Fix: the Finish step stopped with "PDB$SEED is not upgraded and valid (or not open)" without showing why. It now opens the PDBs (PDB$SEED read only), shows the CATPROC state of every container and, when a container is upgraded but not validated yet, runs utlrp before going on.
- No other step changed. Steps already done stay done.

The Finish step has not been run to the end against a real Oracle server by the program.
