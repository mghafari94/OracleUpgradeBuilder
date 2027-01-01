Download the `.exe` file and run it. One file, nothing else to install.

- New on the Method page: **Primary** (upgrade the production primary with a guaranteed restore point and a flashback way back)
  and **Standby after primary** (move a standby to 19c so that redo apply upgrades it).
- The primary plan has never run against a real primary with standbys. Restore point and flashback were tested on a 21c
  lab database; Data Guard, Oracle Restart and standby parts only with stubs. Rehearse on a copy first.
- Fix: the Finish step stopped with "CRS-0245: User doesn't have enough privilege" when moving the Oracle Restart registration. The program now reads the resource with root, tries its owner and the Grid user, and as the last way gives the database user rights on that one resource for the change and takes them away again.
- The Oracle Restart part is tested with stubs only: there is no Grid Infrastructure in the test lab.
