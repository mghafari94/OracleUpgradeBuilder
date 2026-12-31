Download `OracleUpgradeBuilder.exe` and run it. One file, nothing else to install.

Fixes in this version:
- Detection printed a wrong Grid home version (19.3 was shown as 19.33).
- A host name typed with its domain is accepted.
- The go / no-go step no longer fails because another standby has a broker warning.
- The clock step is recognised as done when chrony is synchronised and no NTP server is entered.

Not yet fully run against a real Oracle server.
