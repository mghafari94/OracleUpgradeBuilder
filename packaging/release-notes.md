Download `OracleUpgradeBuilder.exe` and run it. One file, nothing else to install.

New: on the Method page you can choose **Fail over** instead of a snapshot standby. The standby leaves Data Guard and
becomes an independent database that is then upgraded. No restore point is needed (optional). There is no way back:
the standby has to be built again. The primary stays in production.

The fail over path has not been run against a real Oracle server.
