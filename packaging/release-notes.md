Download the `.exe` file and run it. One file, nothing else to install.

- New option on the Method page: "Upgrade again from the beginning, after a failed upgrade (AutoUpgrade)". The upgrade step then restarts the database in upgrade mode from the 19c home, clears the AutoUpgrade checkpoints and runs AutoUpgrade with `-mode upgrade`. Use it when a resumed upgrade keeps failing. It does not do every post-upgrade task; the end of the log shows oratab, Oracle Restart and the files of the new home.
- The status lines shown during the upgrade no longer repeat the failure of an earlier run.
- No other step changed. Steps already done stay done.

The upgrade step has not been run against a real Oracle server by the program.
