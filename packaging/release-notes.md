Download `OracleUpgradeBuilder.exe` and run it. One file, nothing else to install.

- Clock step: works without an NTP server. Set the time by hand; the step writes it to the hardware clock and restarts
  nothing.
- An installation image (LINUX.X64_193000_..._home.zip) is refused in the Release Update slots, and the Grid patch step
  checks the zip before it replaces OPatch.

The fail over path has not been run against a real Oracle server.
