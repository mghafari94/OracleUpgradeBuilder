Download the `.exe` file and run it. One file, nothing else to install.

- Fix of "Upgrade again from the beginning": AutoUpgrade could not restart the database because `during_upgrade_pfile_catctl.ora` was missing in the folder of the new job (ORA-01078). The step now puts it there.
- A normal (not from the beginning) run is refused while a run from the beginning is unfinished.
- When AutoUpgrade fails, the errors of the job are printed at the end of the log.
- No other step changed. Steps already done stay done.

The upgrade step has not been run against a real Oracle server by the program.
