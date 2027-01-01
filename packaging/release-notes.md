Download the `.exe` file and run it. One file, nothing else to install.

- Fix: the Finish step could not open PDB$SEED after the upgrade (ORA-16000 on OPEN READ ONLY). It now opens the seed read write once, closes it and opens it read only.
- No other step changed. Steps already done stay done.

The Finish step has not been run to the end against a real Oracle server by the program.
