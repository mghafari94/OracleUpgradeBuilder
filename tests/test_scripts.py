"""Tests with stub Oracle programs: syntax of every script, the job runner and the safety guards. Run as root on Linux."""
import os, pwd, shutil, socket, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oub import steps  # noqa: E402
from oub.hosts import HostCfg  # noqa: E402
from oub.runner import Runner, StepError  # noqa: E402
from oub.transport import LocalTransport  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print("PASS" if ok else "FAIL", name, "" if ok else detail)


# the program has no defaults for a server: the tests give their own
SAMPLE = dict(name="cdgraca", hostname="cdgraca", primary_hostname="cdgracv", sid="cdgraca", db_unique_name="cdgraca",
              connect_id="cdgraca", old_home="/u02/app/oracle/product/12.2.0/dbhome_1",
              new_home="/u02/app/oracle/product/19.0.0/dbhome_1", grid_home="/u01/app/grid/product/19.3.0/grid",
              stage_dir="/u02/stage", au_dir="/u02/autoupgrade")


def project(**kw):
    return steps.Project(**dict(SAMPLE, **kw))


# 1. every script, with every heredoc body, parses
for stop, method, mode in ((True, "autoupgrade", "snapshot"), (False, "autoupgrade", "snapshot"), (True, "dbua", "snapshot"),
                           (True, "autoupgrade", "failover"), (True, "dbua", "failover")):
    for s in steps.plan(project(address="x", ntp_server="ntp", stop_shipping=stop, method=method, standby_mode=mode,
                                      opt_failover_grp=mode == "failover")):
        if not s.script:
            continue
        r = subprocess.run(["bash", "-n"], input=s.script, text=True, capture_output=True)
        check("syntax %s" % s.id, r.returncode == 0 and not r.stderr, r.stderr)
        bodies, tag, buf = [], None, []
        for line in s.script.splitlines():
            if tag is None and "bash -s <<'" in line:
                tag, buf = line.split("bash -s <<'")[1].split("'")[0], []
            elif tag and line == tag:
                bodies.append("\n".join(buf)); tag = None
            elif tag:
                buf.append(line)
        for b in bodies:
            r = subprocess.run(["bash", "-n"], input=b, text=True, capture_output=True)
            check("syntax %s (user part)" % s.id, r.returncode == 0 and not r.stderr, r.stderr)

# 2. stub server
tmp = Path(tempfile.mkdtemp()); os.chmod(tmp, 0o755)
user = "oubtest"
try:
    pwd.getpwnam(user)
except KeyError:
    subprocess.run(["useradd", "-m", user], check=True)
old, new, grid = tmp / "db12", tmp / "db19", tmp / "grid"
for home in (old, new, grid):
    (home / "bin").mkdir(parents=True)
state = tmp / "state"; state.mkdir(); (state / "role").write_text("PHYSICAL STANDBY"); (state / "grp").write_text("0")


def stub(path, text):
    path.write_text("#!/bin/bash\n" + text); path.chmod(0o755)


stub(old / "bin/sqlplus", 'in=$(cat)\ncase "$in" in\n *database_role*) cat %s/role; echo ;;\n *restore_point*) cat %s/grp; echo ;;\n *open_links*) echo 0 ;;\n *) echo "$in" >> %s/sql.log ;;\nesac\n' % (state, state, state))
stub(old / "bin/oracle", ""); stub(grid / "bin/crsctl", "")
stub(old / "bin/dgmgrl", 'in=$(cat)\necho "$in" | grep -v "^connect" >> %s/dg.log\ncase "$in" in *"to snapshot standby"*) echo "SNAPSHOT STANDBY" > %s/role; echo 1 > %s/grp ;; esac\necho ok\n' % (state, state, state))
subprocess.run(["chown", "-R", user, str(tmp)], check=True)

host = socket.gethostname().split(".")[0]
proj = project(address="local", hostname=host, primary_hostname="someprimary", old_home=str(old), new_home=str(new),
                     grid_home=str(grid), au_dir=str(tmp / "au"), stage_dir=str(tmp / "stage"), ntp_server="ntp")
log = []


def run(project, step_id, password="pw"):
    step = next(s for s in steps.plan(project) if s.id == step_id)
    del log[:]
    r = Runner(LocalTransport(), HostCfg("local"), "t", log.append, sys_password=password, state_dir=str(tmp / "jobs"), poll=0.2)
    try:
        r.run(step.id, step.script, step.needs_password)
        return ""
    except StepError as exc:
        return str(exc)


# guards
from dataclasses import replace
err = run(replace(proj, hostname="otherhost"), "s10_snapshot")
check("refuses a wrong host", "expects otherhost" in err, err)
err = run(replace(proj, primary_hostname=host, hostname="x"), "s10_snapshot")
check("refuses the primary", "PRIMARY" in err, err)
check("nothing sent to the broker after a refusal", not (state / "dg.log").exists())
err = run(proj, "s12_au_deploy")
check("deploy refused on a physical standby", "expected SNAPSHOT STANDBY" in err, err)
(state / "role").write_text("SNAPSHOT STANDBY")
(tmp / "stage/autoupgrade_jar").mkdir(parents=True); (tmp / "stage/autoupgrade_jar/a.jar").write_text("")
(new / "jdk/bin").mkdir(parents=True); stub(new / "jdk/bin/java", "echo 'Jobs finished [1]'\n")
err = run(proj, "s12_au_deploy")
check("deploy refused without restore point", "restore point" in err, err)
(state / "grp").write_text("1")
err = run(proj, "s12_au_deploy")
check("deploy runs with snapshot standby and restore point", err == "", err + "\n" + "\n".join(log[-15:]))
stub(new / "jdk/bin/java", "echo 'Jobs finished [0]'; echo 'Jobs failed [1]'\n")
err = run(proj, "s12_au_deploy")
check("failed AutoUpgrade job is reported", "failed job" in err, err)
au_status = 'd=$(dirname "$4")/logs/cfgtoollogs/upgrade/auto/status; mkdir -p $d; printf "[Status]        %s\\n" > $d/status.log\n'
stub(new / "jdk/bin/java", au_status % "FAILURE")
err = run(proj, "s11_au_analyze")
check("analyze with a manual error fails the step", "cannot fix" in err, err + "\n".join(log[-6:]))
stub(new / "jdk/bin/java", au_status % "SUCCESS")
err = run(proj, "s11_au_analyze")
check("clean analyze passes", err == "", err + "\n".join(log[-6:]))
(state / "role").write_text("PHYSICAL STANDBY"); (state / "grp").write_text("0")
err = run(proj, "s10_snapshot", password="")
check("password required", "password" in err, err)
err = run(proj, "s10_snapshot", password="S3cretPw")
check("convert to snapshot standby", err == "", err + "\n" + "\n".join(log[-15:]))
check("redo shipping switched off", "LogShipping='OFF'" in (state / "dg.log").read_text())
kept = "".join(p.read_text(errors="replace") for p in (tmp / "jobs").rglob("*") if p.is_file())
check("password not in job files, logs or console", "S3cretPw" not in kept + "\n".join(log))
r = Runner(LocalTransport(), HostCfg("local"), "t", log.append, state_dir=str(tmp / "jobs"))
st = r.states(["s10_snapshot", "s12_au_deploy", "s13_validate"])
check("progress read back", st == {"s10_snapshot": "done", "s12_au_deploy": "failed", "s13_validate": ""}, st)

# options and the DBUA path
def script(project, step_id):
    return next(s for s in steps.plan(project) if s.id == step_id).script


off = script(proj, "s12_au_deploy")
on = script(replace(proj, opt_grp=True, opt_drop_grp=True, opt_timezone=False, au_extra="upg1.tune_setting=x"), "s12_au_deploy")
check("GRP off by default", "upg1.restoration=no" in off)
check("options reach the AutoUpgrade config", all(x in on for x in ("upg1.restoration=yes", "upg1.drop_grp_after_upgrade=yes", "upg1.timezone_upg=no", "upg1.tune_setting=x")))
rs = script(replace(proj, opt_au_restart=True), "s12_au_deploy")
check("a normal run picks deploy", "MODE=deploy" in off and "-clear_recovery_data" not in off)
check("from the beginning: upgrade mode after clearing checkpoints", "MODE=upgrade" in rs and rs.index("startup upgrade") < rs.index("-clear_recovery_data") < rs.index('-mode "$MODE"'))
check("managed key refused", any("set by the program" in m for m in replace(proj, au_extra="upg1.sid=zz").problems()))
check("shell text refused", any("must look like" in m for m in replace(proj, au_extra="upg1.a=$(reboot)").problems()))
check("no jar needed for DBUA", "autoupgrade_jar" not in [f[0] for f in steps.needed_files(replace(proj, method="dbua"))])
dp = replace(proj, method="dbua", opt_timezone=False)
stub(new / "bin/dbua", 'echo "$*" >> %s/dbua.log\n' % state)
stub(new / "bin/sqlplus", 'in=$(cat)\ncase "$in" in\n *version*) echo 19.33.0.0.0 ;;\n *CATPROC*) echo VALID ;;\nesac\n')
os.chmod(state, 0o777)
(state / "role").write_text("SNAPSHOT STANDBY"); (state / "grp").write_text("0")
err = run(dp, "s12_dbua_upgrade")
check("DBUA refused without restore point", "restore point" in err and not (state / "dbua.log").exists(), err)
(state / "grp").write_text("1")
tab = Path("/etc/oratab"); before = tab.read_text() if tab.exists() else None
tab.write_text("%s:%s:N\n" % (proj.sid, old))
err = run(dp, "s12_dbua_upgrade")
sent = (state / "dbua.log").read_text() if (state / "dbua.log").exists() else ""
check("DBUA runs with the chosen options", err == "" and "-createGRP false -upgradeTimezone false -recompile_invalid_objects true" in sent, err + sent + "\n".join(log[-10:]))
tab.write_text(before) if before is not None else tab.unlink()

# detection of work already done
(grid / "OPatch").mkdir(exist_ok=True)
stub(grid / "OPatch/opatch", "echo '1;Database Release Update : 19.21.0.0.0 (1)'\n")
(new / "runInstaller").write_text("")
(state / "role").write_text("SNAPSHOT STANDBY"); (state / "grp").write_text("1")
err = run(proj, "s00_detect")
out = "\n".join(log)
check("detect runs", err == "", err + out[-1500:])
check("patched Grid is recognised", "OUB-DONE s07_gi_apply" in out and "OUB-NOFILE gi_ru_zip" in out, out[-1500:])
check("unzipped software is recognised", "OUB-NOFILE db_zip" in out and "OUB-DONE s08_db_home" not in out)
check("snapshot standby is recognised", "OUB-DONE s10_snapshot" in out, out[-1500:])
(state / "role").write_text("PHYSICAL STANDBY"); (state / "grp").write_text("0")
stub(grid / "OPatch/opatch", "echo '1;Database Release Update : 19.3.0.0.0 (1)'\n")
run(proj, "s00_detect"); out = "\n".join(log)
check("unpatched Grid version is printed correctly", "Grid home is at 19.3:" in out and "19.33" not in out, out[-800:])
check("unpatched Grid and physical standby are not marked done", "OUB-DONE s07" not in out and "OUB-DONE s10" not in out)

# a tool that reads stdin must not swallow the checks that follow it
(state / "role").write_text("SNAPSHOT STANDBY"); (state / "grp").write_text("1")
tab_before = tab.read_text() if tab.exists() else None
tab.write_text("%s:%s:N\n" % (proj.sid, old))
stub(new / "bin/dbua", "cat >/dev/null\n")
stub(new / "bin/sqlplus", 'in=$(cat)\ncase "$in" in\n *version*) echo 12.2.0.1.0 ;;\nesac\n')
err = run(dp, "s12_dbua_upgrade")
check("unfinished DBUA run is still reported when DBUA reads stdin", "did not finish" in "\n".join(log), err + "\n".join(log[-8:]))
tab.write_text(tab_before) if tab_before is not None else tab.unlink()

# broker warnings of other members must not stop the go / no-go checks
(state / "role").write_text("PHYSICAL STANDBY")
stub(old / "bin/sqlplus", 'in=$(cat)\ncase "$in" in\n *database_role*) echo "PHYSICAL STANDBY" ;;\n *compatible*) echo 12.2.0 ;;\n *db_recovery_file_dest*) echo +FRA ;;\n *dest_role*) echo prim ;;\nesac\n')
own = state / "own"; own.write_text("SUCCESS"); own.chmod(0o666)
stub(old / "bin/dgmgrl", 'case "$*" in\n *"show configuration"*) printf "Configuration Status:\\nWARNING\\n" ;;\n *prim*) printf "Database Status:\\nSUCCESS\\n" ;;\n *) printf "Database Status:\\n"; cat %s ;;\nesac\n' % own)
run(proj, "s02_gate"); out = "\n".join(log)
check("other standby warnings are only a warning", "FAIL  this standby" not in out and "PASS  this standby" in out and "WARN  broker configuration is WARNING" in out and "PASS  primary prim" in out, out[-900:])
own.write_text("ERROR")
run(proj, "s02_gate"); out = "\n".join(log)
check("an error on this standby fails", "FAIL  this standby is ERROR" in out, out[-900:])

# fail over: detach, then activate
steps.BROKER_WAIT = 0
fo = replace(proj, standby_mode="failover")
ids = [s.id for s in steps.plan(fo)]
check("fail over plan", "s10_failover" in ids and "s10_snapshot" not in ids and not [i for i in ids if i.startswith(("s16", "s17", "s18"))], ids)
d = state / "fo"; d.mkdir(); d.chmod(0o777)


def fo_reset(primary_reachable=True):
    for n, v in (("role", "PHYSICAL STANDBY"), ("broker", "TRUE"), ("lac", "DG_CONFIG=(a,b)"), ("dest", "log_archive_dest_2"),
                 ("member", "1"), ("sql", ""), ("dg", ""), ("srv", ""), ("reach", "1" if primary_reachable else "0"), ("pri", ""), ("sqlreach", "1" if primary_reachable else "0"),
                 ("pdest", 'log_archive_dest_2|service="x" db_unique_name="%s" valid_for=(all_roles)' % proj.db_unique_name), ("back", "0"), ("who", "prim|PRIMARY"), ("fsfo", "DISABLED"), ("rmfail", "0"), ("pcfg", "nosend, dg_config=(prim,%s,%sx,other)" % (proj.db_unique_name, proj.db_unique_name))):
        (d / n).write_text(v); (d / n).chmod(0o666)


stub(old / "bin/sqlplus", r"""in=$(cat); d=%s
case "$in" in *"as sysdba"*)
  printf '%%s\n' "$in" | sed 's/^connect sys\/.*@/connect @/' >> $d/pri
  [ "$(cat $d/sqlreach)" = 1 ] || { echo "ORA-12541: TNS:no listener"; exit 1; }
  case "$in" in
   *database_role*) cat $d/who ;;
   *"set log_archive_config="*) printf '%%s\n' "$in" | grep "set log_archive_config" > $d/pcfg ;;
   *log_archive_config*) cat $d/pcfg ;;
   *fs_failover_status*) cat $d/fsfo ;;
   *"set log_archive_dest_2="*) [ "$(cat $d/back)" = 1 ] || : > $d/pdest ;;
   *regexp_like*) cat $d/pdest ;;
  esac
  exit 0 ;;
esac
printf '%%s\n' "$in" >> $d/sql
case "$in" in
 *"activate physical standby"*) echo PRIMARY > $d/role ;;
 *"dg_broker_start=false"*) echo FALSE > $d/broker ;;
 *"set log_archive_dest_2="*) : > $d/dest ;;
 *"set log_archive_config="*) echo NODG_CONFIG > $d/lac ;;
 *regexp_like*) cat $d/dest ;;
 *"select database_role from"*) cat $d/role ;;
 *"name='dg_broker_start'"*) cat $d/broker ;;
 *"name='log_archive_config'"*) cat $d/lac ;;
 *"name='open_links'"*) echo 0 ;;
 *dest_role*) echo prim ;;
esac
""" % d)
stub(old / "bin/dgmgrl", r"""d=%s
if [ $# -ge 3 ]; then echo "  DGConnectIdentifier = 'primtns'"; exit 0; fi
in=$(cat); echo "$in" | sed 's/^connect sys\/.*@/connect @/' >> $d/dg
[ "$(cat $d/reach)" = 1 ] || { echo "ORA-12541: no listener"; exit 1; }
case "$in" in *"remove database"*) [ "$(cat $d/rmfail)" = 1 ] && { echo "ORA-16627: refused"; exit 1; }; echo 0 > $d/member; echo Removed; exit 0 ;; esac
echo "Configuration - cfg"; echo "  prim - Primary database"
[ "$(cat $d/member)" = 1 ] && echo "    %s - Physical standby database"
true
""" % (d, proj.db_unique_name))
stub(old / "bin/srvctl", 'echo "$*" >> %s/srv\n' % d)
fo_reset(False)
err = run(fo, "s10_failover")
check("fail over stops when the primary cannot be reached at all", "cannot connect to the primary either" in "\n".join(log) and (d / "role").read_text().strip() == "PHYSICAL STANDBY" and "alter" not in (d / "sql").read_text(), "\n".join(log[-10:]))
def by_sql(project=None, **files):
    fo_reset(False); (d / "sqlreach").write_text("1")
    for n, v in files.items():
        (d / n).write_text(v)
    err = run(project or fo, "s10_failover")
    return "\n".join(log), (d / "role").read_text().strip(), (d / "pri").read_text()


out, role, pri = by_sql()
check("without dgmgrl the destination is stopped by sqlplus", role == "PRIMARY" and "log_archive_dest_state_2=defer" in pri and "set log_archive_dest_2=''" in pri, out[-1500:])
check("manual way reminds about the broker configuration", "still listed in the broker configuration" in out)
out, role, pri = by_sql(back="1")
check("destination put back by the broker stops the fail over", role == "PHYSICAL STANDBY" and "destination is back" in out, out[-900:])
out, role, pri = by_sql(who="other|PRIMARY")
check("wrong database behind the alias is not touched", role == "PHYSICAL STANDBY" and "alter" not in pri, out[-900:])
out, role, pri = by_sql(pdest='log_archive_dest_2|service="x" async')
check("destination without DB_UNIQUE_NAME is left for the user", role == "PHYSICAL STANDBY" and "alter" not in pri, out[-900:])
out, role, pri = by_sql(pdest='log_archive_dest_3|service="y" db_unique_name="%sx"' % proj.db_unique_name)
check("a similar database name is not touched", "set log_archive_dest" not in pri and "%sx" % proj.db_unique_name in pri.split("set log_archive_config=")[-1], pri)
out, role, pri = by_sql(reach="1", rmfail="1")
check("remove database error falls back to sqlplus", role == "PRIMARY" and "ORA-16627" in out and "set log_archive_dest_2=''" in pri, out[-1500:])
want = "set log_archive_config='nosend, dg_config=(prim,%sx,other)'" % proj.db_unique_name
check("only this standby leaves log_archive_config", want in pri, pri)
out, role, pri = by_sql(pcfg="dg_config=(x,%s)" % proj.db_unique_name)
check("unexpected log_archive_config is not changed", role == "PHYSICAL STANDBY" and "set log_archive_config=" not in pri, out[-900:])
check("primary broker is left running unless chosen", "dg_broker_start" not in by_sql()[2])
stopper = replace(fo, opt_stop_pri_broker=True)
out, role, pri = by_sql(stopper)
check("chosen: primary broker stopped before the destination change", role == "PRIMARY" and 0 < pri.find("dg_broker_start=false") < pri.find("set log_archive_dest_2=''"), out[-900:])
out, role, pri = by_sql(stopper, fsfo="SYNCHRONIZED")
check("fast-start failover blocks stopping the primary broker", role == "PHYSICAL STANDBY" and "alter" not in pri, out[-900:])
fo_reset()
err = run(fo, "s10_failover")
sql, dg = (d / "sql").read_text(), (d / "dg").read_text()
check("fail over runs", err == "" and (d / "role").read_text().strip() == "PRIMARY", err + "\n".join(log[-15:]))
check("removed through the primary", "connect @primtns" in dg and "remove database '%s';" % proj.db_unique_name in dg, dg)
check("destinations cleared before activation", 0 < sql.find("set log_archive_dest_2=''") < sql.find("activate physical standby"), sql[-900:])
check("no restore point unless chosen", "create restore point" not in sql)
check("Oracle Restart role changed", "-role PRIMARY" in (d / "srv").read_text())
err = run(fo, "s12_au_deploy")
check("upgrade allowed on the detached copy without restore point", "run the failover step first" not in "\n".join(log) and "restore point" not in err, "\n".join(log[-10:]))
(d / "lac").write_text("DG_CONFIG=(a,b)")
err = run(fo, "s12_au_deploy")
check("upgrade refused on a primary that was not detached", "run the failover step first" in "\n".join(log), "\n".join(log[-8:]))
err = run(fo, "s10_failover")
check("a primary that was not detached is refused", "was not detached" in "\n".join(log))
fo_reset()
run(replace(fo, opt_failover_grp=True), "s10_failover")
sql = (d / "sql").read_text()
check("restore point before activation when chosen", 0 < sql.find("create restore point") < sql.find("activate physical standby"), sql[-600:])

fo_reset()
(d / "role").write_text("PRIMARY"); (d / "broker").write_text("FALSE"); (d / "lac").write_text("NODG_CONFIG")
err = run(fo, "s00_detect")
check("detect marks a finished fail over", "OUB-DONE s10_failover" in "\n".join(log), err + "\n".join(log[-12:]))
(d / "lac").write_text("DG_CONFIG=(a,b)")
run(fo, "s00_detect")
check("detect warns on a primary it did not detach", "did not detach" in "\n".join(log), "\n".join(log[-12:]))

check("grid home image refused as Grid RU", steps.wrong_files({"gi_ru_zip": "C:\\x\\LINUX.X64_193000_grid_home.zip"}) != [])
check("patch zips accepted", steps.wrong_files({"gi_ru_zip": "C:\\x\\p40121665_190000_Linux-x86-64.zip", "db_ru_zip": "server:/u02/p1_190000_Linux-x86-64.zip"}) == [])
two = {"db_ru_zip": "C:\\a\\db.zip", "gi_ru_zip": "C:\\a\\gi.zip"}
for files, used, unused in ((two, ["db_ru_zip", "gi_ru_zip"], ["combo_zip"]),
                            (dict(two, combo_zip="C:\\a\\combo.zip"), ["combo_zip"], ["db_ru_zip", "gi_ru_zip"])):
    pr = project(address="x", files=files)
    keys = {f[0]: f[2] for f in steps.needed_files(pr)}
    check("files asked for with %s" % used, all(keys.get(k) for k in used) and not set(unused) & set(keys), keys)
    sc_ = {s.id: s.script for s in steps.plan(pr)}
    gi_dir, db_dir = ("combo_zip", "combo_zip") if "combo_zip" in used else ("gi_ru_zip", "db_ru_zip")
    check("patch steps read the chosen zips %s" % used, 'GRU="$STAGE_DIR/%s"' % gi_dir in sc_["s06_gi_prepare"]
          and '"$STAGE_DIR"/%s/*.zip' % db_dir in sc_["s08_db_home"] and "@@" not in sc_["s06_gi_prepare"] + sc_["s08_db_home"])
# detection of the Server page, on a fake server
from oub import detect
d_ = Path(tempfile.mkdtemp()); os.chmod(d_, 0o755)
root, ora, grd, ora19 = d_ / "root", d_ / "u02/app/oracle/product/12.2.0/dbhome_1", d_ / "u01/grid", d_ / "u02/app/oracle/product/19.0.0/dbhome_1"
for x in (root / "etc/oracle", d_ / "inv/ContentsXML", ora / "bin", ora / "inventory/ContentsXML", grd / "bin", d_ / "bin"):
    x.mkdir(parents=True)
(root / "etc/oratab").write_text("+ASM:%s:N\nprod:%s:N\n" % (grd, ora))
(root / "etc/oraInst.loc").write_text("inventory_loc=%s\ninst_group=oinstall\n" % (d_ / "inv"))
(root / "etc/oracle/olr.loc").write_text("olrconfig_loc=/x\ncrs_home=%s\n" % grd)
(d_ / "inv/ContentsXML/inventory.xml").write_text('<HOME NAME="g" LOC="%s" TYPE="O" IDX="1" CRS="true"/>\n<HOME NAME="o" LOC="%s" TYPE="O" IDX="2"/>\n' % (grd, ora))
(ora / "inventory/ContentsXML/comps.xml").write_text('<COMP NAME="oracle.server" VER="12.2.0.1.0" BUILD="x">\n')


def fake(path, text):
    path.write_text("#!/bin/bash\n" + text); path.chmod(0o755)


fake(d_ / "bin/hostname", "echo vm1\n")
fake(d_ / "bin/ps", "cat %s/pmon\n" % d_)
fake(d_ / "bin/pgrep", "exit 1\n")
fake(d_ / "bin/runuser", 'shift 3\nexec "$@"\n')
fake(ora / "bin/oracle", "")
fake(ora / "bin/sqlplus", "cat >/dev/null; cat %s/row\n" % d_)
fake(ora / "bin/tnsping", 'case "$1" in proddb) echo "(ADDRESS = (PROTOCOL = TCP)(HOST = prodhost.example.com)(PORT = 1521))"; echo "OK (0 msec)";; stb) echo "OK (1 msec)";; *) echo TNS-03505;; esac\n')


def detected(row, pmon="ora_pmon_prod\n", sid=""):
    (d_ / "row").write_text(row); (d_ / "pmon").write_text(pmon)
    r = subprocess.run(["bash", "-c", detect.script(sid, str(root))], capture_output=True, text=True,
                       env=dict(os.environ, PATH="%s:%s" % (d_ / "bin", os.environ["PATH"])))
    return detect.parse(r.stdout), r.stdout + r.stderr


(v, notes, sids, role, dests), out = detected("Q|stb|PHYSICAL STANDBY|proddb|proddb|0|DG_CONFIG=(A,B)\n")
check("detect reads every field of a standby", set(v) == set(detect.KEYS), out)
check("detect values", (v.get("hostname"), v.get("primary_hostname"), v.get("sid"), v.get("connect_id"), v.get("old_home"), v.get("new_home"), v.get("grid_home"))
      == ("vm1", "prodhost", "prod", "stb", str(ora), str(ora19), str(grd)) and v.get("stage_dir") == str(d_ / "u02/stage"), out)
(v, notes, sids, role, dests), out = detected("Q|stb|PRIMARY|||3|DG_CONFIG=(A,B)\n")
check("detect on a primary", (v.get("primary_hostname"), role, dests) == ("vm1", "PRIMARY", 3), out)
(v, notes, sids, role, dests), out = detected("Q|stb|PRIMARY|||0|NODG_CONFIG\n")
check("detect does not invent the primary of a detached copy", "primary_hostname" not in v, out)
(v, notes, sids, role, dests), out = detected("ORA-01507\n")
check("detect leaves database settings empty when it cannot query", "db_unique_name" not in v and "old_home" in v, out)
(v, notes, sids, role, dests), out = detected("", pmon="ora_pmon_a\nasm_pmon_+ASM\nora_pmon_b\n")
check("detect asks which database", sids == ["a", "b"] and "sid" not in v, out)
check("no server values are built in", all(not getattr(steps.Project(), k) for k in detect.KEYS + ("name",)))

clock = next(s for s in steps.plan(project(address="x")) if s.id == "s05_clock")
check("clock step without NTP only writes the hardware clock", clock.script.index("run hwclock --systohc") < clock.script.index("stop has"))

# combo patch layout
import subprocess
combo = tmp / "combo"
def patch(rel, text):
    d = combo / rel / "etc/config"; d.mkdir(parents=True)
    (d / "inventory.xml").write_text("<patch_description>%s : 19.33</patch_description>\n" % text)
patch("40121665/111", "OJVM RELEASE UPDATE")
for rel, text in (("222", "Database Release Update"), ("333", "OCW RELEASE UPDATE"), ("444", "ACFS RELEASE UPDATE")):
    patch("40121665/999/" + rel, text)
def sh(code):
    return subprocess.run(["bash", "-c", "set -u -o pipefail\n" + steps.PATCH_FUNCS + code], capture_output=True, text=True).stdout.strip()
check("GI RU found inside the combo", sh("gi_ru_dir %s" % combo) == str(combo / "40121665/999"), sh("gi_ru_dir %s" % combo))
for want, rel in (("Database Release Update", "999/222"), ("OCW Release Update", "999/333"), ("OJVM Release Update", "111")):
    got = sh("one_patch %s '%s'" % (combo, want))
    check("combo part: " + want, got == str(combo / "40121665" / rel), got)
check("no GI RU in an image", sh("gi_ru_dir %s || echo none" % (combo / "40121665/111")) == "none")

# OPatch minimum version
import zipfile
for ver, ok in (("12.2.0.1.51", False), ("12.2.0.1.52", True), ("12.2.0.1.100", True)):
    z = tmp / ("opatch_%s.zip" % ver)
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("OPatch/version.txt", "OPATCH_VERSION:%s\n" % ver)
    got = sh("say() { :; }; die() { echo DIE; exit 1; }; need_opatch %s && echo OK" % z)
    check("OPatch " + ver, got == ("OK" if ok else "DIE"), got)

# opatchauto must not start in /root or /
for st in steps.plan(proj):
    if st.id in ("s06_gi_prepare", "s07_gi_apply"):
        check(st.id + " leaves /root before opatchauto", 0 <= st.script.find('cd "$STAGE_DIR/gi_ru"') < st.script.find('OPatch/opatchauto" apply'))

# ORACLE_BASE and a repeated software install
base = tmp / "obase"; old = base / "product/12.2.0/db"; (old / "bin").mkdir(parents=True)
stub(old / "bin/orabase", 'if [ "${ORACLE_HOME:-}" = "%s" ]; then echo "%s"; else echo "Oracle home environment variable not set"; fi\n' % (old, base))
pre = 'runuser() { shift 3; "$@"; }; ORA_USER=x; OLD_HOME=%s; NEW_HOME=%s/product/19.0.0/db\n' % (old, base)
check("ORACLE_BASE from orabase", sh(pre + "oracle_base") == str(base), sh(pre + "oracle_base"))
stub(old / "bin/orabase", "echo 'Oracle home environment variable not set'\n")
check("ORACLE_BASE never takes a message", sh(pre + "oracle_base") == str(base), sh(pre + "oracle_base"))
(base / "product/19.0.0/db/inventory/oneoffs/222").mkdir(parents=True)
h = base / "product/19.0.0/db"
check("applied patch is seen in the home", sh("in_home %s /x/222 && echo yes" % h) == "yes")
check("missing patch is not", sh("in_home %s /x/333 || echo no" % h) == "no")

# room in the recovery area before an upgrade
import subprocess
fra = steps.ORA_FUNCS[steps.ORA_FUNCS.index("fra_check()"):]


def run_fra(row, asm, mode):
    code = ('set -euo pipefail\nsay() { echo "$*"; }; die() { echo "DIE $*"; exit 1; }\n'
            'sqv() { case "$1" in *asm_diskgroup*) echo "%s" ;; *) echo "%s" ;; esac; }\n' % (asm, row)) + fra + "fra_check " + mode
    r = subprocess.run(["bash", "-c", code], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


rc, o = run_fra("+FRA|3072|500|0", "2000", "stop")
check("enough recovery area passes", rc == 0 and "PASS" in o and "room for new files 2000 GB" in o, o)
rc, o = run_fra("+FRA|3072|3000|0", "2000", "stop")
check("full recovery area stops the upgrade", rc == 1 and "72 GB free" in o, o)
rc, o = run_fra("+FRA|3072|3000|500", "2000", "stop")
check("reclaimable space counts", rc == 0 and "PASS" in o, o)
rc, o = run_fra("+FRA|3072|500|0", "-5", "stop")
check("full disk group stops the upgrade", rc == 1, o)
rc, o = run_fra("+FRA|3072|3000|0", "2000", "warn")
check("analyze only warns", rc == 0 and "WARN" in o, o)
rc, o = run_fra("ORA-01034: ORACLE not available", "", "stop")
check("unreadable recovery area does not block a resume", rc == 0 and "WARN" in o, o)
check("the upgrade steps check the recovery area", all("fra_check stop" in script(replace(proj, method=m), i) for m, i in (("autoupgrade", "s12_au_deploy"), ("dbua", "s12_dbua_upgrade"))))

# upgrade again from the beginning
stub(new / "bin/sqlplus", 'in=$(cat)\necho "$in" >> %s/sql.log\ncase "$in" in\n *open_mode*"<>"*) echo 0 ;;\n *"status from v"*) cat %s/inst ;;\n *database_role*) echo "SNAPSHOT STANDBY" ;;\n *guarantee*) echo 1 ;;\nesac\n' % (state, state))
stub(new / "bin/srvctl", "echo srvctl $*\n")
stub(new / "jdk/bin/java", 'echo "$*" >> %s/java.log; echo "Jobs finished [1]"\n' % state)
rp = replace(proj, opt_au_restart=True)
(state / "inst").write_text("OPEN")
err = run(rp, "s12_au_deploy")
check("from the beginning refuses a database that is open normally", "not in upgrade mode" in err and not (state / "java.log").exists(), err)
(state / "inst").write_text("OPEN MIGRATE")
err = run(rp, "s12_au_deploy")
check("from the beginning needs the upgrade pfile", "never started the upgrade" in err, err)
pfdir = tmp / "au/logs" / rp.sid / "temp"; pfdir.mkdir(parents=True, exist_ok=True)
(pfdir / ("during_upgrade_pfile_%s.ora" % rp.sid)).write_text("cluster_database=FALSE\n")
(new / "dbs").mkdir(exist_ok=True); os.chmod(new / "dbs", 0o777)
err = run(rp, "s12_au_deploy")
ran = (state / "java.log").read_text() if (state / "java.log").exists() else ""
check("from the beginning runs", err == "", err + "\n" + "\n".join(log[-15:]))
check("checkpoints cleared, then upgrade mode", "-clear_recovery_data" in ran.splitlines()[0] and "-mode upgrade" in ran.splitlines()[-1], ran)
check("upgrade pfile copied to the new home", (new / "dbs" / ("init%s.ora" % rp.sid)).exists())

# the job folder of a run in upgrade mode gets the pfile that catctl needs
stub(new / "jdk/bin/java", 'case "$*" in *"-mode upgrade"*) d=$(dirname "$4")/logs/cdgraca/104; mkdir -p $d; sleep 4; [ -f $d/dbupgrade/during_upgrade_pfile_catctl.ora ] && echo "Jobs finished [1]" || echo "Jobs failed [1]" ;; *"-mode deploy"*) echo "Jobs finished [1]" ;; esac\n')
# on a real server the Oracle owner creates these folders
subprocess.run(["chown", "-R", user, str(tmp / "au")], check=True)
err = run(rp, "s12_au_deploy")
check("pfile is put into the folder of the new job", err == "" and (tmp / "au/logs/cdgraca/104/dbupgrade/during_upgrade_pfile_catctl.ora").exists(), err + "\n".join(log[-10:]))
subprocess.run(["chown", "-R", user, str(tmp / "au")], check=True)
(tmp / "au/upgrade_mode").write_text(""); os.chmod(tmp / "au/upgrade_mode", 0o666)
(state / "java.log").write_text(""); os.chmod(state / "java.log", 0o666)
stub(new / "jdk/bin/java", 'echo "$*" >> %s/java.log; echo "Jobs finished [1]"\n' % state)
err = run(proj, "s12_au_deploy")
ran = (state / "java.log").read_text()
check("an unfinished run is continued in upgrade mode without clearing", err == "" and "-mode upgrade" in ran and "-clear_recovery_data" not in ran, err + ran)
stub(Path(proj.old_home) / "bin/sqlplus", 'in=$(cat)\ncase "$in" in\n *database_role*) echo "SNAPSHOT STANDBY" ;;\n *restore_point*) echo 1 ;;\nesac\n')
err = run(proj, "s12_au_deploy")
check("after success the normal deploy is back", err == "" and "-mode deploy" in (state / "java.log").read_text().splitlines()[-1], err)

# the database was left open normally by the failed run
(tmp / "au/upgrade_mode").write_text(""); os.chmod(tmp / "au/upgrade_mode", 0o666)
(state / "inst").write_text("OPEN"); os.chmod(state / "inst", 0o666)
(state / "java.log").write_text("")
op = 'in=$(cat)\ncase "$in" in\n *"startup upgrade"*) echo "OPEN MIGRATE" > %s/inst ;;\n *"from v\\$containers"*) printf "CDB\\$ROOT\\nPDB1\\n" ;;\n *dba_registry*) echo 0 ;;\n *open_mode*"<>"*) echo 0 ;;\n *"status from v"*) cat %s/inst ;;\n *database_role*) echo "SNAPSHOT STANDBY" ;;\n *guarantee*) echo 1 ;;\nesac\n' % (state, state)
stub(new / "bin/sqlplus", op); stub(Path(proj.old_home) / "bin/sqlplus", op)
err = run(proj, "s12_au_deploy")
ran = (state / "java.log").read_text()
check("an unfinished run is continued although the database is open normally", err == "" and "-mode upgrade" in ran, err + ran + "\n".join(log[-10:]))

# known blockers
bl = 'in=$(cat)\necho "$in" >> %s/sql.log\ncase "$in" in\n *"from v\\$containers"*) printf "CDB\\$ROOT\\nPDB1\\n" ;;\n *"select object_name from dba_objects"*) [ -f %s/syn ] && echo ORA_SI_MKSTILLIMAGE ;;\n *"select count(*) from dba_objects"*) [ -f %s/syn ] && echo 1 || echo 0 ;;\n *"drop public synonym"*) rm -f %s/syn ;;\n *"select count(*)"*) echo 0 ;;\nesac\n' % (state, state, state, state)
stub(new / "bin/sqlplus", bl); stub(Path(proj.old_home) / "bin/sqlplus", bl)
(state / "syn").write_text("")
err = run(proj, "s11_blockers")
check("check reports the broken synonym", "fix the FAIL" in err and any("ORA_SI_ public synonym" in x for x in log), err + "\n".join(log[-20:]))
err = run(proj, "s11_fix_synonyms")
check("fix drops it", err == "" and not (state / "syn").exists(), err + "\n".join(log[-10:]))
err = run(proj, "s11_blockers")
check("check is clean afterwards", err == "", err + "\n".join(log[-20:]))

# finish after the upgrade
(tmp / "au/upgrade_mode").unlink(missing_ok=True)
fin = 'in=$(cat)\necho "$in" >> %s/sql.log\ncase "$in" in\n *"from v\\$containers"*) printf "CDB\\$ROOT\\nPDB1\\n" ;;\n *"select open_mode from v"*) echo "READ ONLY" ;;\n *listagg*) ;;\n *dba_registry*) [ -f %s/upg ] && echo "UPGRADED 19.0.0.0.0" || echo "VALID 19.0.0.0.0" ;;\nesac\n' % (state, state)
stub(new / "bin/sqlplus", fin)
stub(new / "bin/srvctl", 'echo "$*" >> %s/fsrv\ncase "$1" in\n config) [ -f %s/moved ] && echo "Oracle home: %s" || { echo PRCD-1229; exit 1; } ;;\n upgrade) touch %s/moved ;;\nesac\n' % (state, state, new, state))
sid = proj.sid
(new / "network/admin").mkdir(parents=True, exist_ok=True)
oh = Path(proj.old_home); (oh / "network/admin").mkdir(parents=True, exist_ok=True); (oh / "network/admin/tnsnames.ora").write_text("A=B\n")
(oh / "dbs").mkdir(exist_ok=True); (oh / "dbs" / ("init%s.ora" % sid)).write_text("compatible='12.2.0'\nold=1\n")
(new / "dbs" / ("spfile%s.ora" % sid)).unlink(missing_ok=True)
cur = new / "dbs" / ("init%s.ora" % sid); cur.write_text("cluster_database=FALSE\n")
subprocess.run(["chown", "-R", user, str(new), str(oh)], check=True)
tab_before = tab.read_text() if tab.exists() else None
tab.write_text("%s:%s:N\n" % (sid, oh))
err = run(proj, "s12_finish")
srv = (state / "fsrv").read_text()
check("finish runs", err == "", err + "\n".join(log[-25:]))
check("upgrade pfile replaced and saved", "old=1" in cur.read_text() and Path(str(cur) + ".upgrade_time").exists(), cur.read_text())
check("registration moved and database started", "upgrade database" in srv and "start database" in srv, srv)
check("oratab points to 19c", tab.read_text().startswith("%s:%s:N" % (sid, new)), tab.read_text())
check("tnsnames copied", (new / "network/admin/tnsnames.ora").exists())


# Oracle Restart: the registration cannot be changed in place, so it is removed and added again
reg_file = Path("/var/lib/oub/%s/registration.env" % proj.name)
reg_had = reg_file.read_text() if reg_file.exists() else None


def restart_case(remove_works=True, add_works=True, start="12"):
    for f in ("fsrv", "crs.log", "reg"):
        (state / f).unlink(missing_ok=True)
    if start:
        (state / "reg").write_text(start)
    oh = str(proj.old_home)
    srv = """d=@D@; me=$(cd "$(dirname "$0")/.." && pwd); echo "$(id -un) $me $*" >> $d/fsrv
home=""; [ -f $d/reg ] && { [ "$(cat $d/reg)" = 12 ] && home=@OLD@ || home=@NEW@; }
case "$1 $2" in
 "config database") [ -n "$home" ] || { echo "PRCD-1120 : not found"; exit 1; }
    [ "$home" = "$me" ] || { echo PRCD-1229; exit 1; }
    printf 'Database unique name: cdgraca\nDatabase name: CDBRAC\nOracle home: %s\nSpfile: @OLD@/dbs/spfilecdgraca.ora\nStart options: open\nDatabase role: PRIMARY\nDisk Groups: DATA,FRA\nDatabase instance: cdgraca\n' "$me" ;;
 "config service") printf 'Service name: app\nPluggable database name: PDB1\n' ;;
 "upgrade database") echo "CRS-0245: no privilege"; exit 1 ;;
 "remove database") @REMOVE@ ;;
 "add database") [ "$me" = @OLD@ ] && echo 12 > $d/reg || { @ADD@; } ;;
esac
""".replace("@D@", str(state)).replace("@OLD@", oh).replace("@NEW@", str(new)).replace("@REMOVE@", "rm -f $d/reg" if remove_works else 'echo CRS-0245; exit 1').replace("@ADD@", "echo 19 > $d/reg" if add_works else "echo PRCR-1071; exit 1")
    stub(new / "bin/srvctl", srv)
    stub(Path(proj.old_home) / "bin/srvctl", srv)
    stub(grid / "bin/crsctl", 'd=%s\necho "$*" >> $d/crs.log\ncase "$*" in\n "stat res"*) [ -f $d/reg ] && printf "NAME=ora.cdgraca.db\\nACL=owner:nobody:rwx\\n" ;;\n "delete resource"*) rm -f $d/reg ;;\nesac\ntrue\n' % state)
    subprocess.run(["chown", "-R", user, str(new), str(state), str(proj.old_home)], check=True)
    return run(proj, "s12_finish")


def read(name):
    return (state / name).read_text() if (state / name).exists() else ""


reg_file.unlink(missing_ok=True)
err = restart_case()
added = [l for l in read("fsrv").splitlines() if " add database " in l]
check("registration removed and added again from the 19c home by the oracle user", err == "" and read("reg").strip() == "19" and len(added) == 1 and added[0].startswith("%s %s " % (user, new)), err + read("fsrv") + "\n".join(log[-20:]))
check("settings of the old registration are kept", added and all(k in added[0] for k in ("-dbname CDBRAC", "-instance cdgraca", "-role PRIMARY", "-diskgroup DATA,FRA", "-startoption open")) and "-spfile" not in added[0], str(added))
check("services are added again", "add service -db cdgraca -service app -pdb PDB1" in read("fsrv"), read("fsrv"))
err = restart_case(remove_works=False)
check("a resource srvctl cannot remove is deleted with root", err == "" and "delete resource ora.cdgraca.db" in read("crs.log") and read("reg").strip() == "19", err + read("crs.log") + "\n".join(log[-20:]))
err = restart_case(add_works=False)
check("when adding fails the old registration comes back", "only the Oracle Restart registration" in "\n".join(log) and read("reg").strip() == "12", read("fsrv") + "\n".join(log[-20:]))
err = restart_case(start="")
check("a registration lost by an interrupted run is added from the saved copy", err == "" and read("reg").strip() == "19", err + read("fsrv") + "\n".join(log[-20:]))
if reg_had is None:
    reg_file.unlink(missing_ok=True)
else:
    reg_file.write_text(reg_had)
stub(grid / "bin/crsctl", "")
stub(new / "bin/srvctl", 'echo "Oracle home: %s"\n' % new)
subprocess.run(["chown", "-R", user, str(new), str(state)], check=True)

# upgraded but not validated yet: utlrp runs, then the step goes on
(state / "upg").write_text(""); os.chmod(state / "upg", 0o666)
(new / "rdbms/admin").mkdir(parents=True, exist_ok=True); (new / "perl/bin").mkdir(parents=True, exist_ok=True)
stub(new / "perl/bin/perl", 'echo "$*" >> %s/perl.log; rm -f %s/upg\n' % (state, state))
subprocess.run(["chown", "-R", user, str(new), str(state)], check=True)
err = run(proj, "s12_finish")
check("an UPGRADED container is recompiled and validated", err == "" and "utlrp.sql" in (state / "perl.log").read_text(), err + "\n".join(log[-20:]))
(state / "upg").write_text("")
stub(new / "perl/bin/perl", "true\n")
err = run(proj, "s12_finish")
check("still not valid after utlrp stops", "still not VALID" in "\n".join(log), "\n".join(log[-10:]))
(state / "upg").unlink()

# PDB$SEED that the upgrade left on 12.2 is upgraded alone
sd = """in=$(cat); d=@D@
case "$in" in
 *"open upgrade"*) echo MIGRATE > $d/seed ;;
 *"open read write"*) echo "READ WRITE" > $d/seed ;;
 *"open read only"*) [ -f $d/old ] || echo "READ ONLY" > $d/seed ;;
 *"close immediate"*) echo MOUNTED > $d/seed ;;
 *"select open_mode from v"*) cat $d/seed ;;
 *'from v$containers'*) printf 'CDB$ROOT\\nPDB$SEED\\n' ;;
 *listagg*) [ -f $d/badcomp ] && echo "XDB INVALID" ;;
 *'count(*) from sys.registry$error'*) cat $d/nerr ;;
 *upg_summary*) echo 0 ;;
 *'container=PDB$SEED'*dba_registry*) [ -f $d/old ] && echo 'ORA-04063: view "SYS.DBA_REGISTRY" has errors' || echo "VALID 19.0.0.0.0" ;;
 *dba_registry*) echo "VALID 19.0.0.0.0" ;;
esac
""".replace("@D@", str(state))
stub(new / "bin/sqlplus", sd)
stub(new / "bin/dbupgrade", 'echo "$*" >> %s/dbup.log; rm -f %s/old\n' % (state, state))
(state / "seed").write_text("MOUNTED"); (state / "old").write_text(""); os.chmod(state / "seed", 0o666)
(state / "nerr").write_text("0"); os.chmod(state / "nerr", 0o666)
subprocess.run(["chown", "-R", user, str(new), str(state)], check=True)
err = run(proj, "s12_finish")
sent = (state / "dbup.log").read_text() if (state / "dbup.log").exists() else ""
check("only the PDB left on 12.2 is upgraded", err == "" and sent.count("\n") == 1 and "-c PDB$SEED -l" in sent, err + sent + "\n".join(log[-25:]))
check("seed ends read only", (state / "seed").read_text().strip() == "READ ONLY")
(state / "old").write_text(""); (state / "seed").write_text("MOUNTED")
stub(new / "bin/dbupgrade", "true\n")
err = run(proj, "s12_finish")
check("a PDB still on 12.2 after dbupgrade stops the step", "still not upgraded" in "\n".join(log), "\n".join(log[-12:]))
(state / "old").unlink(); (state / "seed").write_text("READ ONLY")
(state / "dbup.log").unlink()
err = run(proj, "s12_finish")
check("nothing is upgraded when every container is on 19", err == "" and not (state / "dbup.log").exists(), err + "\n".join(log[-10:]))

# old errors of CDB$ROOT are cleared before a PDB is upgraded
def root_case(nerr, perl, badcomp=False):
    (state / "old").write_text(""); (state / "seed").write_text("MOUNTED"); (state / "nerr").write_text(nerr)
    for f in ("dbup.log", "perl.log", "badcomp"):
        (state / f).unlink(missing_ok=True)
    if badcomp:
        (state / "badcomp").write_text("")
    stub(new / "perl/bin/perl", perl)
    stub(new / "bin/dbupgrade", 'echo "$*" >> %s/dbup.log; rm -f %s/old\n' % (state, state))
    subprocess.run(["chown", "-R", user, str(new), str(state)], check=True)
    return run(proj, "s12_finish")


clearing = 'echo "$*" >> %s/perl.log; case "$*" in *" -F "*) echo 0 > %s/nerr ;; esac\n' % (state, state)
err = root_case("20", clearing)
ran = (state / "perl.log").read_text() if (state / "perl.log").exists() else ""
check("old root errors are saved and cleared, then the PDB is upgraded", err == "" and "catctl.pl -F -c CDB$ROOT" in ran and (state / "dbup.log").exists(), err + ran + "\n".join(log[-20:]))
err = root_case("20", "true\n")
check("errors that stay stop before dbupgrade", "still has 20 error" in "\n".join(log) and not (state / "dbup.log").exists(), "\n".join(log[-12:]))
err = root_case("20", clearing, badcomp=True)
check("an invalid root component stops: nothing cleared", "not valid" in "\n".join(log) and not (state / "perl.log").exists(), "\n".join(log[-12:]))
err = root_case("0", clearing)
check("no cleanup when the root has no errors", err == "" and " -F " not in ((state / "perl.log").read_text() if (state / "perl.log").exists() else ""), err)
(state / "badcomp").unlink(missing_ok=True); (state / "old").unlink(missing_ok=True); (state / "seed").write_text("READ ONLY")
stub(new / "bin/sqlplus", fin)
cur.write_text("compatible='12.2.0'\nmine=1\n")
err = run(proj, "s12_finish")
check("a second run keeps an edited pfile", err == "" and "mine=1" in cur.read_text(), err + cur.read_text())
(tmp / "au/upgrade_mode").write_text("")
err = run(proj, "s12_finish")
check("finish refused while the upgrade is unfinished", "not finished" in "\n".join(log), "\n".join(log[-8:]))
(tmp / "au/upgrade_mode").unlink()
tab.write_text(tab_before) if tab_before is not None else tab.unlink()

# ------------------------------------------------------------- primary and follower standby
from oub import primary as pri
for mode in ("primary", "redo"):
    for method in ("autoupgrade", "dbua"):
        pp = replace(proj, standby_mode=mode, method=method)
        for s in steps.plan(pp):
            if s.script:
                r = subprocess.run(["bash", "-n"], input=s.script, capture_output=True, text=True)
                check("%s %s %s has valid syntax" % (mode, method, s.id), r.returncode == 0, r.stderr)
ids = [s.id for s in steps.plan(replace(proj, standby_mode="primary"))]
check("primary plan: no clock, isolate, snapshot or failover step", not {"s05_clock", "s09_isolate", "s10_snapshot", "s10_failover"} & set(ids), str(ids))
check("primary plan: defer and restore point come before the upgrade", ids.index("p10_defer") < ids.index("p11_grp") < ids.index("s12_au_deploy"), str(ids))
check("primary mode allows the host entered as primary", not replace(proj, standby_mode="primary", hostname=host, primary_hostname=host).problems())
err = run(replace(proj, standby_mode="primary", hostname="otherhost"), "p11_grp")
check("primary mode still refuses a wrong host", "expects otherhost" in err, err)
err = run(replace(proj, standby_mode="redo", primary_hostname=host, hostname="x"), "r10_switch")
check("the follower step refuses the primary", "PRIMARY" in err, err)

# redo shipping: the old settings are saved once, then every destination is deferred
(state / "role").write_text("PRIMARY")
ps = """in=$(cat); d=%s
echo "$in" >> $d/psql
case "$in" in
 *"log_archive_dest_state_'||"*|*STATE_*) echo STATE_2=enable ;;
 *"defer scope"*) : > $d/deferred ;;
 *"name='log_archive_dest_state_2'"*) [ -f $d/deferred ] && echo defer || echo enable ;;
 *"name='dg_broker_start'"*) echo FALSE ;;
 *"regexp_like(name"*) echo log_archive_dest_2 ;;
 *database_role*) echo PRIMARY ;;
 *"count(*)"*) echo 0 ;;
esac
""" % state
stub(Path(proj.old_home) / "bin/sqlplus", ps)
subprocess.run(["chown", "-R", user, str(tmp)], check=True)
dg_file = Path("/var/lib/oub/%s/dg_before.env" % proj.name)
had = dg_file.read_text() if dg_file.exists() else None
dg_file.unlink(missing_ok=True)
err = run(replace(proj, standby_mode="primary"), "p10_defer")
saved = dg_file.read_text() if dg_file.exists() else ""
check("old Data Guard settings saved and the destination deferred", err == "" and "STATE_2=enable" in saved and "BROKER=FALSE" in saved and (state / "deferred").exists(), err + saved + "\n".join(log[-15:]))
err = run(replace(proj, standby_mode="primary"), "p10_defer")
check("a second run keeps the saved settings", dg_file.read_text() == saved, dg_file.read_text())
if had is None:
    dg_file.unlink(missing_ok=True)
else:
    dg_file.write_text(had)

shutil.rmtree(tmp)
# components page: what may be removed
from oub import components as comp
rows = {r["id"]: r for r in comp.parse("\n".join((
    "OUBCOMP|CDB$ROOT|XDB|VALID|19.0.0.0.0|0", "OUBCOMP|CDB$ROOT|OWM|VALID|19.0.0.0.0|0",
    "OUBCOMP|PDB1|OWM|VALID|19.0.0.0.0|3", "OUBCOMP|CDB$ROOT|CONTEXT|VALID|19.0.0.0.0|0",
    "OUBCOMP|PDB1|CATPROC|VALID|19.0.0.0.0|0")))}
check("XDB and CATPROC are never removable", not rows["XDB"]["removable"] and not rows["CATPROC"]["removable"])
check("a used component is not removable", not rows["OWM"]["removable"] and rows["OWM"]["used"] == ["PDB1: 3"])
check("an unused Oracle Text is removable", rows["CONTEXT"]["removable"])
for bad in (["XDB"], ["OWM", "JAVAVM"], []):
    try:
        comp.remove_script(proj, bad); ok = False
    except ValueError:
        ok = True
    check("no removal script for %s" % bad, ok)
for name, text in (("detect", comp.detect_script(proj)), ("remove", comp.remove_script(proj, ["CONTEXT", "OWM"]))):
    r = subprocess.run(["bash", "-n"], input=text, capture_output=True, text=True)
    check("%s script has valid syntax" % name, r.returncode == 0, r.stderr)

# the program's own self check, as the build runs it on the exe
sc = Path(tempfile.mkdtemp()) / "sc.txt"
r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent.parent / "run.py"), "--self-check", str(sc)],
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(sc.parent)), capture_output=True, text=True,
                   timeout=120)
if not sc.exists() and "ImportError: lib" in r.stderr:
    print("SKIP the program's self check: no GUI libraries here (the Windows build runs it on the exe)")
else:
    check("the program's self check passes", r.returncode == 0, sc.read_text() if sc.exists() else r.stderr)


print("%d of %d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
