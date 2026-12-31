Download `OracleUpgradeBuilder.exe` and run it. One file, nothing else to install.

Fail over mode: `remove database '<standby>';` is always tried first. On any error the program removes the standby by
hand with `sqlplus` on the primary: redo destination and its `log_archive_config` entry. The broker configuration file
cannot be edited with `sqlplus`; run `remove database` again when `dgmgrl` works.

The fail over path has not been run against a real Oracle server.
