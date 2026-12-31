Download the `.exe` file and run it. One file, nothing else to install.

- Fix: continuing a failed upgrade was refused with "the database is open normally" although the upgrade was not finished. The step now checks the containers and restarts the database in upgrade mode.
- No other step changed. Steps already done stay done.

The upgrade step has not been run to the end against a real Oracle server by the program.
