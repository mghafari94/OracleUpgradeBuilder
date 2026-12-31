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


# 1. every script, with every heredoc body, parses
for stop, method in ((True, "autoupgrade"), (False, "autoupgrade"), (True, "dbua")):
    for s in steps.plan(steps.Project(address="x", ntp_server="ntp", stop_shipping=stop, method=method)):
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
proj = steps.Project(address="local", hostname=host, primary_hostname="someprimary", old_home=str(old), new_home=str(new),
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

shutil.rmtree(tmp)
print("%d of %d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
