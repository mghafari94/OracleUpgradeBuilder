# 3.11.0

New last step in every plan: **Remove the 12.2 home** (optional, no way back after it).

It deletes nothing unless all of this is true:
- the database runs on 19c and no guaranteed restore point is left (on a primary, no standby destination is deferred)
- no data, temp, redo or control file, parameter or wallet of the database is inside the old home
- no process runs from it; `/etc/oratab`, Oracle Restart, listener and parameter files do not point to it

Then it saves a compressed copy in the stage folder, moves the owner's shell profile and crontab to the 19c home
(old copies kept), detaches the home from the Oracle inventory and deletes it.
