# Oracle Upgrade Builder

Windows application to upgrade Oracle 12.2 (CDB, single instance, Oracle Restart, ASM) with Data Guard to 19c,
over SSH as root: a test on a standby, the primary itself, and the standbys that follow it.

## Download

Take `OracleUpgradeBuilder_vX.Y.Z.exe` from the latest release. It is a single file: no Python, no library and no other file
is needed on the PC. `SHA256SUMS_vX.Y.Z.txt` in the release holds its checksum.

## Result: a 16 TB database upgraded from 12.2 to 19c (1 January 2027)

A copy of a production database was upgraded with this application from **12.2.0.1 to 19.33**.

| Item | Value |
|---|---|
| Source | Physical standby, failed over to an independent database |
| Layout | CDB with one PDB, single instance, Oracle Restart, ASM, Oracle Linux 8.10 |
| Size | About 16 TB of tablespaces, about 15 TB used |
| Path | Fail over, then AutoUpgrade |
| Components | All VALID (RAC: OPTION OFF) in CDB$ROOT and the PDB |
| SQL patches | SUCCESS in CDB$ROOT and the PDB |
| Time zone file | Upgraded |
| compatible | 19.0.0 |
| Invalid objects | 248 on 12.2, 10 after the upgrade |

Of the 10 invalid objects, 9 were already invalid on 12.2 (application code). The other one is a view in CDB$ROOT that
cannot compile while `open_links=0`, which is set on the test copy.

The run was not free of problems. Some failures were fixed by hand during the work and then added to the application,
so the latest version has **not** been run from the first step to the last on a fresh copy.

## Tested and not tested

- **Run on a real server:** the fail over path with AutoUpgrade, the time zone, compatible, Multimedia cleanup and
  validate steps.
- **Not run on a real 12.2 primary with standbys:** the Primary and Standby after primary plans, including the way back.
  Rehearse them on a copy before production.
- **Not run on a real server:** the DBUA path, removal of the 12.2 home, and the new steps that put
  `job_queue_processes` back.

## Build

Every push to `main` with a new version number in `oub/__init__.py` publishes a release. To build by hand on Windows:
`build_windows.bat`. From source: `pip install -r requirements.txt` then `python run.py`.

## Use

1. **Server**: address and root password, then "Detect from server" reads host names, SID, homes and TNS alias. Check, then Save.
2. **Files**: 19c database home zip, OPatch, `autoupgrade.jar`, and either one combo patch zip or the database RU and Grid RU zips.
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
  before the failover is optional.

- **Primary**: go / no-go checks (recent RMAN backup, no gap on the standbys), stop redo shipping, guaranteed restore
  point, upgrade, finish, validate. Way back: flashback to the restore point and open on 12.2.
- **Standby after primary**: connect to each standby, move it to the 19c home and let redo apply bring it to 19c.
  Then run "Start redo shipping again" with the primary.

The primary plan has **never run against a real 12.2 primary with standbys**. Rehearse it on a copy before production.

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

## job_queue_processes

The value is saved and set to 0 before the upgrade, so no database job starts. A later step puts it back; on the primary
the way back does it too. On a test copy the step is optional: the copy holds the jobs of production.

## Multimedia leftovers

19c has no Oracle Multimedia. One step drops the ORD*/SI_* public synonyms left in a PDB or PDB$SEED without a target.
It changes nothing where ORDSYS exists, and stops if an application object uses Multimedia.
