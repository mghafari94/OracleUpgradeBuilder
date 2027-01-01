Download the `.exe` file and run it. One file, nothing else to install.

- Fix: the Finish step still failed with CRS-0245 when the Oracle Restart resource belongs to the Grid user. When it cannot be changed in place, the program now saves its settings, removes it and adds it again from the 19c home as the database owner. If adding fails, the old registration is put back. The database itself is not touched.
- Fix: Finish now gives the 19c home an spfile when 12.2 had one and the database was left running on a pfile.
- Services are added again with name and PDB only; compare other service settings with the list printed in the log.
- The Oracle Restart part is tested with stubs only: there is no Grid Infrastructure in the test lab.
