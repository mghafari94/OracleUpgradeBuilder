Download `OracleUpgradeBuilder.exe` and run it. One file, nothing else to install.

New option on the Method page (fail over mode, off by default): if `dgmgrl` fails, stop the broker on the primary
(`dg_broker_start=false`) before the destination is changed with `sqlplus`, so the broker cannot restore it. Refused
while fast-start failover is not disabled. The broker is not started again by the program: start it, then run
`remove database '<standby>';` at once.

The fail over path has not been run against a real Oracle server.
