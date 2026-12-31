Download the `.exe` file and run it. One file, nothing else to install.

- New step "Check for known upgrade blockers" (read only, every container): broken column names in SYS/XDB views, running privilege captures, Multimedia synonyms left without Multimedia.
- New step "Drop broken Multimedia synonyms" (ORA-65047 at the end of the upgrade).
- A failed run that was started from the beginning can now be continued: untick the option and run the upgrade step again.
- The step numbers after the failover step move by two. Steps already done stay done.

The upgrade step has not been run against a real Oracle server by the program. The program still refuses a primary database.
