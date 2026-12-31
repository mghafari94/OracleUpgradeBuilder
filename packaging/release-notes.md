Download `OracleUpgradeBuilder.exe` and run it. One file, nothing else to install.

Fail over mode: if `dgmgrl` cannot use the broker on the primary, the program now stops redo shipping to this standby
with `sqlplus` on the primary. The broker configuration cannot be edited that way: run
`remove database '<standby>';` on the primary as soon as `dgmgrl` works. If the broker puts the destination back, the
standby is not activated.

The fail over path has not been run against a real Oracle server.
