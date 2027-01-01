# Oracle Upgrade Builder

Windows application to upgrade Oracle 12.2 (CDB, single instance, Oracle Restart, ASM) with Data Guard to 19c,
over SSH as root: a test on a standby, the primary itself, and the standbys that follow it.

## Download

Take `OracleUpgradeBuilder_vX.Y.Z.exe` from the latest release. It is a single file: no Python, no library and no other file
is needed on the PC. `SHA256SUMS_vX.Y.Z.txt` in the release holds its checksum.

## Status: read first

The program has **not** been run against a real Oracle server or a real SSH connection.
Checked on Linux: every generated script parses; the job runner, host and role guards, detection, snapshot
conversion and upgrade steps ran against stub Oracle programs; the window was driven headlessly. Every release build
runs a self check of the exe on Windows.
The installer, opatchauto, chrony, DGMGRL, AutoUpgrade, DBUA and the return to 12.2 are **untested**.

## Build

Every push to `main` with a new version number in `oub/__init__.py` publishes a release. To build by hand on Windows:
`build_windows.bat`. From source: `pip install -r requirements.txt` then `python run.py`.

## Use

1. **Server**: standby address, host names, homes, TNS alias for DGMGRL, NTP server. Save.
2. **Files**: 19c database home zip, OPatch, database RU, Grid RU, `autoupgrade.jar`.
3. **Method**: AutoUpgrade or DBUA (silent), and the options (restore point, time zone, recompile and so on).
4. Enter the root SSH password and the SYS password at the top. They are not saved.
5. **Upgrade**: run the steps in order. Read the script shown on the right first. Changing steps ask you to type the
   standby host name.
6. After reopening the program, press **Read progress**.

## Logs and failures

- Live log at the bottom, with elapsed time of the running step.
- Every run is also saved on the PC in `%APPDATA%\OracleUpgradeBuilder\logs`.
- **Show step log** reads the log kept on the server in `/var/lib/oub/<project>/<step>/log`.
- **Server logs**: alert, broker, AutoUpgrade, opatchauto and installer logs, with an "Errors only" filter.
- A failed step is marked, shows its error and what to check. Fix the cause and run it again.
- **Stop waiting** does not stop the job on the server. Run the step again to re-attach.

## Work already done

Run step 00 first. It is read only: it lists the Data Guard members and marks the steps that are already done, so
they are not repeated. Files already on the server can be given on the Files page as server:/full/path.zip.
Software unzipped in the 19c home but not installed is used as it is.

## Standby mode (Method page)

- **Snapshot standby**: test the upgrade, then return the server to a 12.2 physical standby.
- **Fail over**: the standby is removed from the broker configuration and activated as an independent database (if `remove database` fails, the redo destination and the `log_archive_config` entry are removed with `sqlplus` on the primary; an option stops the broker on the primary first), then
  upgraded. The primary stays in production. There is no return: the standby has to be built again. A restore point
  before the failover is optional. This path has only been run against stub Oracle programs.

- **Primary**: go / no-go checks (recent RMAN backup, no gap on the standbys), stop redo shipping, guaranteed restore
  point, upgrade, finish, validate. Way back: flashback to the restore point and open on 12.2.
- **Standby after primary**: connect to each standby, move it to the 19c home and let redo apply bring it to 19c.
  Then run "Start redo shipping again" with the primary.

The primary plan has **never run against a real 12.2 primary with standbys**. Its restore point and flashback SQL ran on a
single 21c database (same home); the Oracle Restart, ASM, Data Guard and standby parts ran against stubs or not at all.
Rehearse it on a copy before production.

## Restore points

The options only control the restore point of the upgrade tool. The snapshot standby restore point is the way back
and cannot be switched off. The DBUA path has not been run against a real DBUA.

## Differences from the manual runbook

- Database links are blocked with `open_links=0` instead of being dropped, and restored at the end.
- Redo shipping to the standby is turned off during the test (broker `LogShipping=OFF`), so a 12.2 primary does not
  ship to a 19c standby. Keep the archived logs on the primary, or the standby needs an incremental roll forward.
- `oracle-database-preinstall-19c` is not installed automatically.

## Components page

Detects the database components in every container. Only Workspace Manager and Oracle Text can be removed, and only when no user object uses them. XDB is mandatory since 12c. Removal cannot be undone.

## Removing the 12.2 home

The last step of each plan removes the old home after checking that nothing uses it. Run it only when the application works well on 19c: after it there is no downgrade or flashback to 12.2. A compressed copy stays in the stage folder.

## Time zone and compatible

The time zone step upgrades CDB$ROOT and each PDB. The compatible step drops guaranteed restore points and sets compatible=19.0.0: run it on every standby before the primary. There is no way back to 12.2 afterwards.

## Invalid objects

The list of invalid objects is saved while the database is on 12.2 (in the AutoUpgrade directory, `oub_<project>/`). Validate recompiles and shows only the new ones.
