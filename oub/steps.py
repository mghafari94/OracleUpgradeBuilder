"""The upgrade plan of runbook v4, one bash script per step.

Every script that changes something checks first that it runs on the expected standby host and that the database is
in the expected role, and stops otherwise.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List

from . import primary as pri
from .shell import as_user, q

# installer files: key, label, required
FILES = (("db_zip", "19c database home (LINUX.X64_193000_db_home.zip)", True),
         ("opatch_zip", "Latest OPatch (p6880880_*.zip)", True),
         ("combo_zip", "Combo patch zip (OJVM + GI Release Update): replaces the next two", False),
         ("db_ru_zip", "Database Release Update zip (19.21 or later)", True),
         ("gi_ru_zip", "Grid Infrastructure Release Update zip (same level)", True),
         ("autoupgrade_jar", "Latest autoupgrade.jar", True))


@dataclass
class Project:
    name: str = "cdgraca"
    address: str = ""
    ssh_port: int = 22
    auth: str = "password"
    key_file: str = ""
    hostname: str = "cdgraca"                 # short host name the scripts insist on
    primary_hostname: str = "cdgracv"         # the scripts refuse to run there
    sid: str = "cdgraca"
    db_unique_name: str = "cdgraca"           # also the broker database name
    connect_id: str = "cdgraca"               # tnsnames alias used for DGMGRL with SYS
    old_home: str = "/u02/app/oracle/product/12.2.0/dbhome_1"
    new_home: str = "/u02/app/oracle/product/19.0.0/dbhome_1"
    grid_home: str = "/u01/app/grid/product/19.3.0/grid"
    stage_dir: str = "/u02/stage"
    au_dir: str = "/u02/autoupgrade"
    ntp_server: str = ""
    stop_shipping: bool = True                # snapshot mode only
    standby_mode: str = "snapshot"            # snapshot (test, can return) | failover (independent copy, no return)
    opt_failover_grp: bool = False            # restore point before the failover
    opt_stop_pri_broker: bool = False         # sqlplus path only: dg_broker_start=false on the primary
    method: str = "autoupgrade"               # autoupgrade | dbua
    opt_grp: bool = False                     # the upgrade tool's own restore point (not the snapshot standby one)
    opt_timezone: bool = True
    opt_recompile: bool = True
    opt_dict_stats: bool = True               # AutoUpgrade only
    opt_drop_grp: bool = False                # AutoUpgrade only
    opt_au_restart: bool = False              # AutoUpgrade only: after a failed upgrade, run it again from the beginning
    au_extra: str = ""                        # AutoUpgrade only, lines like upg1.name=value
    files: Dict[str, str] = field(default_factory=dict)

    def save(self, path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path) -> "Project":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    def problems(self) -> List[str]:
        out = []
        if not self.address:
            out.append("Server address is empty.")
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", self.name):
            out.append("Project name: letters, digits, _ and - only.")
        for label, value in (("Host name", self.hostname), ("Primary host name", self.primary_hostname),
                             ("SID", self.sid), ("DB unique name", self.db_unique_name), ("TNS alias", self.connect_id)):
            if not re.fullmatch(r"[A-Za-z0-9_\-.$#]+", value):
                out.append("%s is empty or has invalid characters." % label)
        if self.standby_mode != "primary" and self.hostname.lower() == self.primary_hostname.lower():
            out.append("The standby host name must differ from the primary host name.")
        for label, value in (("12.2 home", self.old_home), ("19c home", self.new_home), ("Grid home", self.grid_home),
                             ("Stage folder", self.stage_dir), ("AutoUpgrade folder", self.au_dir)):
            if not re.fullmatch(r"/[A-Za-z0-9_\-./]+", value) or value.count("/") < 2:
                out.append("%s must be a full path." % label)
        if self.standby_mode not in ("snapshot", "failover", "primary", "redo"):
            out.append("Unknown standby mode.")
        if self.method not in ("autoupgrade", "dbua"):
            out.append("Unknown upgrade method.")
        if self.method == "autoupgrade":
            if self.opt_drop_grp and not self.opt_grp:
                out.append("Dropping the restore point needs AutoUpgrade's own restore point to be on.")
            for line in self.au_lines():
                m = re.fullmatch(r"upg1\.([a-z_]+)=([A-Za-z0-9_\-./,:]+)", line)
                if not m:
                    out.append("Extra AutoUpgrade line must look like upg1.name=value: %s" % line)
                elif m.group(1) in MANAGED:
                    out.append("This AutoUpgrade parameter is set by the program: upg1.%s" % m.group(1))
        if self.old_home == self.new_home:
            out.append("The 19c home must differ from the 12.2 home.")
        return out


    def au_lines(self) -> List[str]:
        return [x.strip() for x in self.au_extra.splitlines() if x.strip()]

    def au_config(self) -> List[str]:
        """The AutoUpgrade config lines that depend on the chosen options."""
        def yn(v):
            return "yes" if v else "no"
        return ["upg1.restoration=%s" % yn(self.opt_grp), "upg1.drop_grp_after_upgrade=%s" % yn(self.opt_drop_grp),
                "upg1.timezone_upg=%s" % yn(self.opt_timezone), "upg1.run_utlrp=%s" % yn(self.opt_recompile),
                "upg1.dictionary_stats_before=%s" % yn(self.opt_dict_stats)] + self.au_lines()


# one combo patch zip holds both Release Updates: when it is chosen, these two are neither asked for nor uploaded
RU_FILES = ("db_ru_zip", "gi_ru_zip")


def wrong_files(files: dict) -> list:
    """An installation image chosen where a Release Update is wanted."""
    return ["%s: %s is an installation image, not a Release Update" % (key, Path(files[key].replace("\\", "/")).name)
            for key in (("combo_zip",) if files.get("combo_zip") else RU_FILES)
            if re.search(r"(?i)linux\.x64_\d+_\w*home[^/\\]*\.zip$", files.get(key, ""))]


def needed_files(p: "Project"):
    combo = bool(p.files.get("combo_zip"))
    unused = RU_FILES if combo else ("combo_zip",)
    return [(key, label, required or key == "combo_zip") for key, label, required in FILES
            if key not in unused and (p.method == "autoupgrade" or key != "autoupgrade_jar")]


# config keys the program writes itself
MANAGED = ("sid", "source_home", "target_home", "restoration", "drop_grp_after_upgrade", "timezone_upg",
           "run_utlrp", "dictionary_stats_before")


@dataclass
class Step:
    id: str
    title: str
    phase: str
    help: str                      # what the step does and what to check when it fails
    script: str = ""
    kind: str = "script"           # script | upload | manual
    confirm: str = ""              # non-empty: the user must type the host name before it runs
    needs_password: bool = False
    repeatable: bool = False       # read-only, may be run at any time


# ------------------------------------------------------------------ common shell
# A combo patch holds <combo>/<OJVM RU> and <combo>/<GI RU>/<DB RU, OCW RU, ...>: find the parts in the unzipped tree.
PATCH_FUNCS = r"""
gi_ru_dir() { local d n
  for d in "$1"/*/ "$1"/*/*/; do
    d=${d%/}; [[ ${d##*/} =~ ^[0-9]+$ ]] || continue
    n=$(find "$d" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*' | wc -l)
    [ "$n" -ge 3 ] && { printf '%s\n' "$d"; return 0; }
  done
  return 1
}
patch_dirs() { local f hit="" any=""
  while IFS= read -r f; do
    grep -qiE "<patch_description>[^<]*$2" "$f" && hit+="${f%/etc/config/inventory.xml}"$'\n'
    grep -qiE "$2" "$f" && any+="${f%/etc/config/inventory.xml}"$'\n'
  done < <(find "$1" -path '*/etc/config/inventory.xml' | sort)
  printf '%s' "${hit:-$any}"
}
need_opatch() { local v
  v=$(unzip -p "$1" OPatch/version.txt 2>/dev/null | sed -n 's/^OPATCH_VERSION:\([0-9.]*\).*/\1/p')
  [ -n "$v" ] || { say "WARN  cannot read the OPatch version inside $1"; return 0; }
  [ "$(printf '%s\n' 12.2.0.1.52 "$v" | sort -V | head -1)" = 12.2.0.1.52 ] || die "OPatch $v is too old: the Release Update needs 12.2.0.1.52 or later (patch 6880880). Nothing was changed."
  say "OPatch $v"
}
backup_grid() { local f="$STAGE_DIR/grid_home_before_patch.tar.gz" inv rc=0
  [ -s "$f" ] && { say "Grid home backup already exists: $f"; return 0; }
  inv=$(awk -F= '$1=="inventory_loc"{print $2}' /etc/oraInst.loc)
  say "backing up the Grid home and the central inventory to $f"
  tar -czpf "$f.part" "$GRID_HOME" "$inv" 2>/dev/null || rc=$?
  [ "$rc" -le 1 ] || { rm -f "$f.part"; die "backup failed (tar $rc), check the free space in $STAGE_DIR. Nothing was changed."; }
  mv "$f.part" "$f"
}
# orabase needs ORACLE_HOME, otherwise it prints a message instead of a path: accept only an existing folder
oracle_base() { local b
  b=$(runuser -u "$ORA_USER" -- env ORACLE_HOME="$OLD_HOME" "$OLD_HOME/bin/orabase" 2>/dev/null | tail -1)
  case "$b" in /*) [ -d "$b" ] && { printf '%s\n' "$b"; return 0; } ;; esac
  case "$NEW_HOME" in */product/*) b=${NEW_HOME%%/product/*}; [ -d "$b" ] && { printf '%s\n' "$b"; return 0; } ;; esac
  return 1
}
# OPatch keeps one folder per applied patch in the home, also in a home that is not installed yet
in_home() { [ -d "$1/inventory/oneoffs/${2##*/}" ]; }
one_patch() { local r; r=$(patch_dirs "$1" "$2")
  [ -n "$r" ] && [ "$(printf '%s\n' "$r" | wc -l)" = 1 ] || return 1
  printf '%s\n' "$r"
}
"""


def _head(p: Project) -> str:
    names = ("hostname", "primary_hostname", "sid", "db_unique_name", "connect_id", "old_home", "new_home",
             "grid_home", "stage_dir", "au_dir", "ntp_server", "name")
    out = "".join("%s=%s\n" % (n.upper(), q(getattr(p, n))) for n in names)
    out += r"""
ORIG=/var/lib/oub/$NAME/originals.env
H=$(hostname -s)
@@REFUSE@@[ "${H,,}" = "${HOSTNAME,,}" ] || die "host name is $H but the project expects $HOSTNAME. Nothing was done."
REMOVED=""; [ -f "/var/lib/oub/$NAME/old_home_removed" ] && [ ! -e "$OLD_HOME/bin/oracle" ] && REMOVED=1
[ -n "$REMOVED" ] || [ -x "$OLD_HOME/bin/oracle" ] || die "no 12.2 home at $OLD_HOME"
[ -x "$GRID_HOME/bin/crsctl" ] || die "no Grid home at $GRID_HOME"
if [ -n "$REMOVED" ]; then ORA_USER=$(stat -c %U "$NEW_HOME/bin/oracle"); else ORA_USER=$(stat -c %U "$OLD_HOME/bin/oracle"); fi
GRID_USER=$(stat -c %U "$GRID_HOME/bin")
[ "$GRID_USER" = root ] && GRID_USER=$(stat -c %U "$GRID_HOME/bin/kfod" 2>/dev/null || echo grid)
CUR_HOME=""
PMON=$(pgrep -f "^ora_pmon_${SID}\$" | head -1)
if [ -n "$PMON" ]; then exe=$(readlink "/proc/$PMON/exe" 2>/dev/null); case "$exe" in */bin/oracle) CUR_HOME=${exe%/bin/oracle} ;; esac; fi
if [ -z "$CUR_HOME" ]; then CUR_HOME=$(awk -F: -v s="$SID" '$1==s {print $2; exit}' /etc/oratab 2>/dev/null); fi
CUR_HOME=${CUR_HOME:-$OLD_HOME}
[ -z "$REMOVED" ] || CUR_HOME=$NEW_HOME
say "host=$H sid=$SID home=$CUR_HOME oracle_user=$ORA_USER grid_user=$GRID_USER"
"""
    refuse = '[ "${H,,}" = "${PRIMARY_HOSTNAME,,}" ] && die "this is the PRIMARY server ($H). Nothing was done."\n'
    return out.replace("@@REFUSE@@", "" if p.standby_mode == "primary" else refuse)


FRA_MIN_GB = 100   # free room in the recovery area that an upgrade needs before it starts

# helpers available inside a child script that runs as the Oracle owner
ORA_FUNCS = r"""
export ORACLE_HOME="$CUR_HOME" ORACLE_SID="$SID" LD_LIBRARY_PATH="$CUR_HOME/lib" PATH="$CUR_HOME/bin:$PATH"
sq() {   # SQL from stdin, stops at the first error
  { printf 'whenever sqlerror exit failure\nwhenever oserror exit failure\nset lines 200 pages 500 trimspool on tab off feedback on\n'; cat; printf '\nexit\n'; } \
    | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba"
}
sqv() {  # one value
  printf 'set pages 0 feedback off heading off\n%s\nexit\n' "$1" | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -v '^$' | tail -1
}
role() { sqv 'select database_role from v$database;'; }
detached() { [ "$(sqv "select upper(value) from v\$parameter where name='log_archive_config';")" = NODG_CONFIG ]; }
remote_dests() { printf "set pages 0 feedback off\nselect name from v\$parameter where regexp_like(name,'^log_archive_dest_[0-9]+\$') and upper(value) like '%%SERVICE=%%';\nexit\n" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | grep -oE '^log_archive_dest_[0-9]+'; }
fra_check() {  # $1 = stop | warn : room in the recovery area for the redo of the upgrade
  local row name lim used rec free dg asm min=@@FRAMIN@@
  row=$(sqv "select name||'|'||round(space_limit/1073741824)||'|'||round(space_used/1073741824)||'|'||round(space_reclaimable/1073741824) from v\$recovery_file_dest;") || row=""
  if ! printf '%s\n' "$row" | grep -qE '^[^|]+\|[0-9]+\|[0-9]+\|[0-9]+$'; then
    say "WARN  recovery area: cannot read v\$recovery_file_dest (${row:-no row}); check its free space yourself"; return 0
  fi
  IFS='|' read -r name lim used rec <<<"$row"
  free=$((lim - used))
  case "$name" in +*)
    dg=${name#+}; dg=${dg%%/*}
    asm=$(sqv "select trunc(usable_file_mb/1024) from v\$asm_diskgroup where name=upper('$dg');") || asm=""
    if printf '%s\n' "$asm" | grep -qE '^-?[0-9]+$'; then
      say "disk group $dg: $asm GB usable"; [ "$asm" -ge "$free" ] || free=$asm
    fi ;;
  esac
  free=$((free + rec))
  say "recovery area $name: limit $lim GB, used $used GB, reclaimable $rec GB, room for new files $free GB (at least $min GB wanted)"
  if [ "$free" -ge "$min" ]; then say "PASS  recovery area"
  elif [ "$1" = stop ]; then die "recovery area has $free GB free, less than $min GB: free space or enlarge it, then run this step again"
  else say "WARN  recovery area has $free GB free, less than $min GB: the upgrade step will refuse to start"
  fi
}
""".replace("@@FRAMIN@@", str(FRA_MIN_GB))

_ENV = ('CUR_HOME="$CUR_HOME" SID="$SID" OLD_HOME="$OLD_HOME" NEW_HOME="$NEW_HOME" GRID_HOME="$GRID_HOME" '
        'STAGE_DIR="$STAGE_DIR" AU_DIR="$AU_DIR" DBU="$DB_UNIQUE_NAME" CONNECT_ID="$CONNECT_ID" '
        'OUB_SYS_PW="${OUB_SYS_PW:-}" NAME="$NAME"')


def _ora(body: str) -> str:
    return as_user("ORA_USER", ORA_FUNCS + body, _ENV)


def _dgmgrl(commands: str) -> str:
    """Broker commands as SYSDG through the TNS alias. The password goes through stdin only."""
    return r"""
dg() { { printf 'connect sys/"%s"@%s\n' "$OUB_SYS_PW" "$CONNECT_ID"; printf '%s\n' "$@"; printf 'exit\n'; } | "$ORACLE_HOME/bin/dgmgrl" -silent 2>&1; }
""" + commands


def _ready(p: Project) -> str:
    """Shell lines that stop unless this database is the one that may be upgraded."""
    if p.standby_mode == "primary":
        return pri.READY
    if p.standby_mode == "failover":
        return '[ "$(role)" = PRIMARY ] && detached || die "run the failover step first: only the detached copy is upgraded"'
    return 'r=$(role); [ "$r" = "SNAPSHOT STANDBY" ] || die "role is \'$r\', expected SNAPSHOT STANDBY"'


def _need_grp(p: Project) -> str:
    if p.standby_mode == "primary":
        return pri.HAS_GRP
    if p.standby_mode == "failover":
        return ""
    return ('[ "$(sqv "select count(*) from v\\$restore_point where guarantee_flashback_database=\'YES\';")" -ge 1 ] '
            '|| die "no guaranteed restore point: refusing to upgrade"')


BROKER_WAIT = 60   # seconds to see whether the broker puts a destination back

# Stop redo shipping to this standby by SQL on the primary. The password goes through stdin only.
_PRIMARY_SQL = r"""
psq() { { printf 'whenever sqlerror exit failure\nset pages 0 lines 4000 feedback off heading off define off\nconnect sys/"%s"@%s as sysdba\n' "$OUB_SYS_PW" "$CONNECT_ID"; cat; printf 'exit\n'; } | "$ORACLE_HOME/bin/sqlplus" -L -s /nolog; }
pri_dests() { psq <<SQL
select name||'|'||value from v\$parameter where regexp_like(name,'^log_archive_dest_[0-9]+\$') and regexp_like(value,'service *=','i');
SQL
}
names_me() { grep -iE "db_unique_name *= *\"?$DBU(\"|[ ,)]|\$)"; }
drop_from_dg_config() {
  cur=$(psq <<'SQL'
select value from v$parameter where name='log_archive_config';
SQL
) || die "cannot read log_archive_config of the primary; not activating"
  cur=$(printf '%s\n' "$cur" | grep -i 'dg_config' | head -1)
  list=$(printf '%s' "$cur" | grep -ioE 'dg_config *= *\([^)]*\)' | sed 's/.*(//; s/).*//' | tr ',' '\n' | tr -d ' "' | grep -v '^$')
  printf '%s\n' "$list" | grep -qixF "$DBU" || return 0
  rest=$(printf '%s\n' "$list" | grep -vixF "$DBU")
  printf '%s\n' "$rest" | grep -qixF "$pdb" || die "unexpected log_archive_config on the primary: $cur; not changed"
  new=$(printf '%s' "$cur" | sed "s/[Dd][Gg]_[Cc][Oo][Nn][Ff][Ii][Gg] *= *([^)]*)/dg_config=($(printf '%s\n' "$rest" | paste -sd, -))/")
  say "on the primary: log_archive_config was $cur"
  say "on the primary: log_archive_config becomes $new"
  psq <<SQL || die "cannot change log_archive_config on the primary; check it by hand"
alter system set log_archive_config='$new' scope=both sid='*';
SQL
}
primary_by_sql() {
  who=$(psq <<'SQL'
select db_unique_name||'|'||database_role from v$database;
SQL
) || die "sqlplus cannot connect to the primary either; nothing was changed. $who"
  printf '%s' "$who" | grep -qiE "^$pdb\|PRIMARY[[:space:]]*\$" || die "$CONNECT_ID is not the primary $pdb (it answered: $who); nothing was changed"
  all=$(pri_dests) || die "cannot read the destinations of the primary; nothing was changed"
  printf '%s\n' "$all"
  mine=$(printf '%s\n' "$all" | names_me | cut -d'|' -f1)
  if [ -z "$mine" ]; then
    printf '%s\n' "$all" | grep -i 'service *=' | grep -qivE 'db_unique_name *=' && die "a destination on the primary has no DB_UNIQUE_NAME: check by hand which one is $DBU; nothing was changed"
    say "no destination on the primary names $DBU"
  else
@@STOP@@  for d in $mine; do
    n=${d##*_}
    say "on the primary: deferring and clearing $d"
    psq <<SQL || die "cannot change $d on the primary; check it by hand"
alter system set log_archive_dest_state_$n=defer scope=both sid='*';
alter system set log_archive_dest_$n='' scope=both sid='*';
SQL
  done
  fi
  drop_from_dg_config
  say "waiting @@WAIT@@ seconds to see that the destination stays empty"
  sleep @@WAIT@@
  all=$(pri_dests) || die "cannot check the primary again; not activating"
  printf '%s\n' "$all" | names_me >/dev/null && die "the destination is back (the broker on the primary restored it): run remove database '$DBU' on the primary, then run this step again; not activating"
  say "WARN  $DBU is still listed in the broker configuration: run remove database '$DBU' on the primary as soon as dgmgrl works"
}
"""


_STOP_PRI_BROKER = r"""  fsfo=$(psq <<'SQL'
select fs_failover_status from v$database;
SQL
) || die "cannot read the fast-start failover state; nothing was changed"
  printf '%s\n' "$fsfo" | grep -qE '^DISABLED[[:space:]]*$' || die "fast-start failover is not disabled ($fsfo): the broker on the primary is not stopped; nothing was changed"
  say "stopping the broker on the primary"
  psq <<'SQL' || die "cannot stop the broker on the primary"
alter system set dg_broker_start=false scope=both sid='*';
SQL
  say "WARN  THE BROKER ON THE PRIMARY $pdb IS NOW OFF. To turn it on: alter system set dg_broker_start=true scope=both sid='*'; then at once in dgmgrl: remove database '$DBU'; (the broker can restore the destination until you remove it)"
"""


def _failover_step(p: Project, add) -> None:
    grp = r"""
  sq <<'SQL' || die "cannot create the restore point"
create restore point BEFORE_FAILOVER_OUB guarantee flashback database;
SQL
""" if p.opt_failover_grp else ""
    add("s10_failover", "Fail over: make this standby an independent database", "Upgrade",
        "Removes this standby from the broker configuration on the primary (if remove database fails, it removes the "
        "redo destination and the log_archive_config entry by sqlplus on the primary), clears every redo destination of this server, then ACTIVATE PHYSICAL STANDBY DATABASE. The primary and the other standbys go on as "
        "before. There is no way back without a restore point: the standby has to be built again. The broker FAILOVER "
        "command is not used, because it would change the roles of the production configuration.",
        _ora(_dgmgrl(_PRIMARY_SQL.replace("@@STOP@@", _STOP_PRI_BROKER if p.opt_stop_pri_broker else "").replace("@@WAIT@@", str(BROKER_WAIT)) + r"""
r=$(role)
if [ "$r" = PRIMARY ]; then
  detached || die "this database is PRIMARY but was not detached by this program: check it yourself"
  say "already failed over"
else
  [ "$r" = "PHYSICAL STANDBY" ] || die "role is '$r'"
  [ "$(sqv "select value from v\$parameter where name='open_links';")" = 0 ] || die "run the database link step first"
  pdb=$(sqv "select db_unique_name from v\$dataguard_config where dest_role='PRIMARY DATABASE';")
  [ -n "$pdb" ] || die "cannot find the primary in v\$dataguard_config"
  pci=$("$ORACLE_HOME/bin/dgmgrl" -silent / "show database '$pdb' 'DGConnectIdentifier'" 2>&1 | sed -n "s/.*DGConnectIdentifier = '\(.*\)'.*/\1/p")
  [ -n "$pci" ] || pci=$(sqv "select value from v\$parameter where name='fal_server';" | cut -d, -f1)
  [ -n "$pci" ] || die "no connect identifier for the primary $pdb (broker and fal_server give none)"
  CONNECT_ID=$pci
  dg "remove database '$DBU';"
  out=$(dg "show configuration;"); printf '%s\n' "$out"
  if printf '%s' "$out" | grep -q "Configuration - " && ! printf '%s' "$out" | grep -qiE "^[[:space:]]*$DBU[[:space:]]+-[[:space:]]"; then
    say "$DBU is not in the broker configuration of $pdb"
  else
    say "WARN  remove database did not work (read the output above): removing by hand with sqlplus on the primary"
    primary_by_sql
  fi
  sq <<'SQL' || die "cannot switch the broker off"
alter system set dg_broker_start=false scope=both;
SQL
  for d in $(remote_dests); do
    printf "alter system set %s='' scope=both;\n" "$d" | sq || die "cannot clear $d"
  done
  [ -z "$(remote_dests)" ] || die "a redo destination still points to another server: not activating"
  sq <<'SQL' || die "cannot clear the Data Guard parameters"
alter system set log_archive_config='NODG_CONFIG' scope=both;
alter system set fal_server='' scope=both;
SQL
  detached || die "log_archive_config was not changed: not activating"
  "$ORACLE_HOME/bin/srvctl" stop database -db "$DBU" || die "cannot stop the database"
  "$ORACLE_HOME/bin/srvctl" start database -db "$DBU" -startoption mount || die "cannot mount the database"
  sq <<'SQL' || say "redo apply was not running"
alter database recover managed standby database cancel;
SQL
""" + grp + r"""
  sq <<'SQL' || die "activate failed: read the alert log"
alter database activate physical standby database;
alter database open;
SQL
fi
[ "$(role)" = PRIMARY ] || die "the database is not primary; read the output above"
"$ORACLE_HOME/bin/srvctl" modify database -db "$DBU" -role PRIMARY -startoption OPEN || die "cannot change the role in Oracle Restart"
sq <<'SQL'
alter pluggable database all open;
select database_role, open_mode from v$database;
select name, open_mode from v$pdbs;
select name, guarantee_flashback_database from v$restore_point;
SQL
""")), needs_password=True,
        confirm="This standby leaves Data Guard for good and becomes a separate read write database.")


# problems that stopped a real upgrade of this database, looked for container by container (the CDB views do not
# show the PDBs in upgrade mode)
_PER_CONTAINER = r"""
containers() { printf 'set pages 0 feedback off heading off\nselect name from v$containers order by con_id;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" | sed 's/[[:space:]]*$//' | grep -E '^[A-Za-z0-9_$#]+$'; }
inc() {  # $1 = container, $2 = query giving one value
  sqv "alter session set container=$1;
$2"
}
BAD_SYN="from dba_objects where owner='PUBLIC' and object_type='SYNONYM' and status='INVALID' and object_name like 'ORA\\_SI\\_%' escape '\\' and not exists (select 1 from dba_users where username='ORDSYS')"
"""

# used before a run from the beginning: the database must be in upgrade mode from the 19c home
_RESTART_UPGRADE_MODE = _PER_CONTAINER + r"""
# AutoUpgrade can leave the database open normally after a failed run, so "open" alone does not mean "upgraded"
if [ "$(sqv 'select status from v$instance;')" = OPEN ]; then
  [ -f "$AU_DIR/upgrade_mode" ] || die "the database is open normally, not in upgrade mode, and no unfinished run is recorded: nothing was changed"
  todo=0
  for c in $(containers); do
    [ "$(inc "$c" "select count(*) from dba_registry where comp_id='CATPROC' and status='VALID' and version like '19.%';")" = 1 ] || todo=1
  done
  [ "$todo" = 1 ] || { rm -f "$AU_DIR/upgrade_mode"; die "every container is already upgraded and valid: nothing was changed. Go on with Validate."; }
  say "the database is open normally but the upgrade is not finished"
fi
pgrep -a java | grep -i autoupgrade && die "AutoUpgrade is still running: nothing was changed"
pgrep -af '[c]atctl\.pl' && die "catctl is still running: nothing was changed"
pf="$AU_DIR/logs/$SID/temp/during_upgrade_pfile_$SID.ora"
[ -f "$pf" ] || die "no $pf: AutoUpgrade never started the upgrade here; untick 'from the beginning'"
if [ ! -f "$NEW_HOME/dbs/spfile$SID.ora" ] && [ ! -f "$NEW_HOME/dbs/init$SID.ora" ]; then
  cp "$pf" "$NEW_HOME/dbs/init$SID.ora" || die "cannot copy the upgrade pfile"
  say "copied $pf to $NEW_HOME/dbs/init$SID.ora"
fi
say "restarting the database in upgrade mode from the 19c home"
printf 'shutdown immediate\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" || true
sq <<'SQL' || say "read the errors above"
startup upgrade
alter pluggable database all open upgrade;
select status from v$instance;
select name, open_mode from v$pdbs;
SQL
[ "$(sqv 'select status from v$instance;')" = "OPEN MIGRATE" ] || die "the database did not open in upgrade mode"
[ "$(sqv "select count(*) from v\$pdbs where open_mode<>'MIGRATE';")" = 0 ] || die "not every PDB is open in upgrade mode"
"""

_AFTER_RESTART = r"""
say "===== post-upgrade tasks that upgrade mode may leave to you (nothing is changed here) ====="
grep "^$SID:" /etc/oratab || say "no oratab line for $SID"
"$ORACLE_HOME/bin/srvctl" config database -db "$DBU" || say "srvctl cannot show this database"
ls -l "$ORACLE_HOME/dbs" "$ORACLE_HOME/network/admin" || true
"""


_CHECK_BLOCKERS = _PER_CONTAINER + r"""
bad=0
list=$(containers) || list=""
[ -n "$list" ] || die "cannot list the containers: is the database open?"
for c in $list; do
  say "===== $c ====="
  n=$(inc "$c" "select count(*) from dba_tab_columns where owner in ('SYS','XDB') and regexp_like(column_name,'[[:cntrl:]]');")
  case "$n" in
    0) say "PASS  no broken column names in SYS and XDB" ;;
    *[!0-9]*|"") say "FAIL  cannot check (is $c open?): $n"; bad=1 ;;
    *) say "FAIL  $n column(s) of SYS or XDB have control characters in their name (the upgrade stopped on this with ORA-00904). Recreate the view before the upgrade:"; bad=1
       sq <<SQL || true
alter session set container=$c;
select owner, table_name, column_id, dump(column_name) from dba_tab_columns where owner in ('SYS','XDB') and regexp_like(column_name,'[[:cntrl:]]');
SQL
  esac
  n=$(inc "$c" "select count(*) from dba_priv_captures where enabled='Y' and name<>'ORA\$DEPENDENCY';")
  case "$n" in
    0) say "PASS  no privilege capture is running" ;;
    *[!0-9]*|"") say "WARN  cannot read dba_priv_captures: $n" ;;
    *) say "FAIL  $n privilege capture(s) enabled (a large one made the pre-upgrade fixups hang):"; bad=1
       sq <<SQL || true
alter session set container=$c;
col name for a30
select name, type, enabled from dba_priv_captures;
SQL
       say "      disable with dbms_privilege_capture.disable_capture('name'); drop_capture removes its captured data." ;;
  esac
  n=$(inc "$c" "select count(*) $BAD_SYN;")
  case "$n" in
    0) say "PASS  no broken Multimedia synonym" ;;
    *[!0-9]*|"") say "WARN  cannot check the synonyms: $n" ;;
    *) say "FAIL  $n ORA_SI_ public synonym(s) without Multimedia (ORA-65047 at the end of the upgrade): run the next step, which drops them"; bad=1 ;;
  esac
done
[ "$bad" = 0 ] || die "fix the FAIL lines above"
say "none of the known problems found"
"""

_FIX_SYNONYMS = _PER_CONTAINER + r"""
list=$(containers) || list=""
[ -n "$list" ] || die "cannot list the containers: is the database open?"
for c in $list; do
  [ "$c" = 'CDB$ROOT' ] && continue
  names=$({ printf 'set pages 0 feedback off heading off\nalter session set container=%s;\nselect object_name %s;\nexit\n' "$c" "$BAD_SYN"; } | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" | sed 's/[[:space:]]*$//' | grep -E '^ORA_SI_[A-Z0-9_]+$')
  if [ -z "$names" ]; then say "$c: nothing to drop"; continue; fi
  for n in $names; do
    say "$c: dropping public synonym $n (its object does not exist)"
    sq <<SQL || die "cannot drop $n in $c"
alter session set container=$c;
alter session set "_oracle_script"=true;
drop public synonym $n;
SQL
  done
done
"""


# Multimedia (ORDSYS) is gone in 19c. What can stay behind in a PDB is public synonyms that are common objects there
# but no longer exist in CDB$ROOT: no target, always invalid (ORA-65047 in utlrp).
_MULTIMEDIA = _PER_CONTAINER + r"""
lines() {  # $1 = container, $2 = query; one value per line. An empty result is not an error.
  local out
  out=$({ printf 'whenever sqlerror exit failure\nset pages 0 lines 400 tab off feedback off heading off define off\nalter session set container=%s;\n%s\nexit\n' "$1" "$2"; } \
    | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba") || { printf '%s\n' "$out"; return 1; }
  printf '%s\n' "$out" | sed 's/[[:space:]]*$//' | grep -v '^$'
  return 0
}
seed_mode() {  # $1 = read only | read write
  sq <<SQL
alter session set "_oracle_script"=true;
alter pluggable database pdb\$seed close immediate instances=all;
alter pluggable database pdb\$seed open $1;
SQL
}
seed_read_only() {
  [ "$(sqv "select open_mode from v\$pdbs where name='PDB\$SEED';")" = "READ ONLY" ] && return 0
  seed_mode 'read only' || say "FAIL  PDB\$SEED is not read only: open it read only by hand"
}
MM_NAME="(object_name like 'ORD%' or object_name like 'SI\\_%' escape '\\')"
STUB="from dba_objects o where o.owner='PUBLIC' and o.object_type='SYNONYM' and o.status='INVALID' and o.oracle_maintained='Y' and o.sharing='METADATA LINK' and $MM_NAME and not exists (select 1 from dba_synonyms s where s.owner='PUBLIC' and s.synonym_name=o.object_name) and not exists (select 1 from dba_users where username='ORDSYS')"
APP="(select username from dba_users where oracle_maintained='N')"
USES="select 'column '||owner||'.'||table_name||'.'||column_name||' uses '||data_type from dba_tab_columns where owner in $APP and data_type_owner in ('ORDSYS','PUBLIC') and (data_type like 'ORD%' or data_type like 'SI\\_%' escape '\\')
union all
select lower(type)||' '||owner||'.'||name||' uses '||referenced_name from dba_dependencies where owner in $APP and referenced_owner in ('ORDSYS','PUBLIC') and (referenced_name like 'ORD%' or referenced_name like 'SI\\_%' escape '\\') and referenced_name in (select object_name $STUB union select object_name from dba_objects where owner='ORDSYS');"
WORDS="(^|[^A-Za-z0-9_\$#])(ORDSYS\.|ORDIMAGE|ORDAUDIO|ORDVIDEO|ORDDOC|ORDDICOM|ORD_IMAGE|ORD_DICOM|SI_STILLIMAGE)([^A-Za-z0-9_\$#]|\$)"
SRC="select lower(type)||' '||owner||'.'||name||' line '||line||': '||substr(trim(replace(text,chr(10),' ')),1,120) from dba_source where owner in $APP and regexp_like(text,'$WORDS','i') and rownum <= 20;"
root=$(lines 'CDB$ROOT' "select object_name from dba_objects where owner='PUBLIC' and object_type='SYNONYM';") || die "cannot read CDB\$ROOT: nothing was changed"
[ -n "$root" ] || die "no public synonym found in CDB\$ROOT: nothing was changed"
pdbs=$(lines 'CDB$ROOT' "select name||'|'||open_mode from v\$pdbs order by con_id;") || die "cannot list the PDBs: nothing was changed"
for row in $(printf '%s\n' "$pdbs" | tr -d ' '); do
  c=${row%%|*}; mode=${row#*|}
  say "===== $c ====="
  n=$(lines "$c" "select count(*) from dba_users where username='ORDSYS';" | tr -dc '0-9')
  [ "$n" = 0 ] || { say "ORDSYS exists (or cannot be checked): nothing is changed in this container"; continue; }
  if [ "$mode" = READWRITE ] || [ "$mode" = MIGRATE ]; then
    src=$(lines "$c" "$SRC") || src="cannot read dba_source"
    [ -z "$src" ] || { say "WARN  application code that names Multimedia; it cannot work on 19c:"; printf '%s\n' "$src"; }
  fi
  found=$(lines "$c" "select object_name $STUB order by 1;") || die "cannot read $c (is it open?): $found"
  names=$(printf '%s\n' "$found" | grep -E '^(ORD|SI_)[A-Z0-9_$#]*$' | grep -vxF -f <(printf '%s\n' "$root"))
  if [ -z "$names" ]; then say "no leftover Multimedia synonym"; continue; fi
  count=$(printf '%s\n' "$names" | wc -l)
  used=$(lines "$c" "$USES") || die "cannot check what uses Multimedia in $c: nothing was dropped here"
  if [ -n "$used" ]; then
    printf '%s\n' "$used"
    die "$c: the application uses Multimedia (above), which 19c does not have. Nothing was dropped here."
  fi
  seed=""
  case "$mode" in
    READWRITE|MIGRATE) ;;
    *) [ "$c" = 'PDB$SEED' ] && [ "$mode" = READONLY ] || { say "WARN  $count leftover synonym(s), but $c is $mode: left as they are"; continue; }
       seed=1 ;;
  esac
  say "dropping $count leftover public synonym(s): no target, not in CDB\$ROOT, used by no application object"
  printf '%s\n' "$names"
  if [ -n "$seed" ]; then
    say "opening PDB\$SEED read write for this; it is put back to read only"
    trap seed_read_only EXIT
    seed_mode 'read write' || { seed_read_only; die "cannot open PDB\$SEED read write: nothing was dropped there"; }
  fi
  { printf 'alter session set container=%s;\nalter session set "_oracle_script"=true;\n' "$c"
    printf 'drop public synonym %s;\n' $names
  } | sq || say "read the errors above"
  if [ -n "$seed" ]; then seed_read_only; trap - EXIT; fi
  left=$(lines "$c" "select object_name $STUB;" | grep -cxF -f <(printf '%s\n' "$names"))
  [ "$left" = 0 ] || die "$c: $left synonym(s) could not be dropped"
  say "PASS  $c: $count leftover synonym(s) dropped"
done
"""


def _multimedia_step(add) -> None:
    add("s13_multimedia", "Remove Multimedia leftovers", "Test",
        "19c has no Oracle Multimedia. Drops the ORD*/SI_* public synonyms that stayed behind in a PDB without a target "
        "and without a counterpart in CDB$ROOT. PDB$SEED is opened read write for this and put back to read only. It first checks that no application object or column uses Multimedia and "
        "stops without dropping if one does.", _AU_PRE + _ora(_MULTIMEDIA), repeatable=True,
        confirm="Leftover Multimedia public synonyms are dropped in the PDBs. Nothing else is touched.")


# after the upgrade: what upgrade mode leaves out. Runs as the Oracle owner, with the 19c home.
# Runs as root before the finish script, which then restarts the database through Oracle Restart.
_RESTART_AS_ROOT = pri.REGISTRY_FUNCS + r"""
known() { conf "$NEW_HOME" | grep -E 'PRCD-1229|Oracle home:' >/dev/null; }
left=""
if [ -f "$AU_DIR/upgrade_mode" ] || [ ! -x "$NEW_HOME/bin/srvctl" ] || { ! known && [ ! -f "$REG" ]; }; then :   # the finish script reports these
elif ! registered_at "$NEW_HOME"; then
  say "===== Oracle Restart registration ====="
  if register "$NEW_HOME" "$NEW_HOME" upgrade database -db "$DB_UNIQUE_NAME" -o "$NEW_HOME"; then say "PASS  registration moved to the 19c home"
  else left=1; say "WARN  the registration is still on the 12.2 home: the rest of the step is done first"; fi
fi
"""


_FINISH = _PER_CONTAINER + r"""
[ ! -f "$AU_DIR/upgrade_mode" ] || die "the upgrade run is not finished: run the upgrade step first"
running() { pgrep -f "^ora_pmon_${SID}\$" >/dev/null; }
bounce_down() { running || return 0; printf 'shutdown immediate\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" || true; }
start_db() {  # through Oracle Restart when it knows the database, otherwise with sqlplus
  if "$ORACLE_HOME/bin/srvctl" config database -db "$DBU" >/dev/null 2>&1; then "$ORACLE_HOME/bin/srvctl" start database -db "$DBU"
  else printf 'whenever sqlerror exit failure\nstartup\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba"; fi
}
if ! running; then say "the database is down: starting it from the 19c home"; start_db || die "cannot start the database"; fi
plus() { "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba"; }
case "$(sqv 'select status from v$instance;')" in
  "OPEN MIGRATE") say "the database is still in upgrade mode: restarting it normally"; bounce_down; start_db || die "cannot start the database" ;;
  MOUNTED|STARTED) say "the database is not open: opening it"; printf 'alter database open;\nexit\n' | plus || true ;;
esac
# dictionary views of a PDB can be read only when it is open; PDB$SEED belongs in READ ONLY
printf 'alter pluggable database all open;\nexit\n' | plus || true
seed_mode() { sqv "select open_mode from v\$pdbs where name='PDB\$SEED';"; }
pdb_alter() {  # $1 = PDB, $2 = what to do. PDB$SEED can be changed only with _oracle_script
  printf 'alter session set "_oracle_script"=true;\nalter pluggable database %s %s;\nexit\n' "$1" "$2" | plus || true
}
if [ "$(seed_mode)" != "READ ONLY" ]; then
  say "PDB\$SEED is '$(seed_mode)': opening it read only"
  pdb_alter 'PDB$SEED' "close immediate"; pdb_alter 'PDB$SEED' "open read only"
  if [ "$(seed_mode)" != "READ ONLY" ]; then
    say "it does not open read only: opening it read write to look inside"
    pdb_alter 'PDB$SEED' "open read write"
  fi
fi
list=$(containers) || list=""
[ -n "$list" ] || die "cannot list the containers: is the database open?"
state() {  # sets: todo = PDBs still on 12.2, recompile = upgraded but not validated, wrong = cannot tell
  local c st; recompile=""; wrong=""; todo=""
  for c in $list; do
    st=$(inc "$c" "select status||' '||version from dba_registry where comp_id='CATPROC';")
    say "$c: CATPROC $st"
    case "$st" in
      "VALID 19."*) ;;
      "UPGRADED 19."*|"INVALID 19."*) recompile=1 ;;
      *" 12."*|*ORA-04063*) if [ "$c" = 'CDB$ROOT' ]; then wrong="$wrong $c"; else todo="$todo $c"; fi ;;
      *) wrong="$wrong $c" ;;
    esac
  done
}
state
[ -z "$wrong" ] || die "not upgraded, or cannot be read:$wrong (see the lines above). The parameter file, Oracle Restart and oratab were not changed."
if [ -n "$todo" ]; then
  pgrep -af '[c]atctl\.pl' && die "catctl is already running: nothing was changed"
  # catctl upgrades a PDB only when the root has no rows in registry$error and its own upgrade is recorded as ended
  bad=$(inc 'CDB$ROOT' "select listagg(comp_id||' '||status,', ') within group (order by comp_id) from dba_registry where status not in ('VALID','OPTION OFF','UPGRADED');")
  [ -z "$bad" ] || die "CDB\$ROOT has components that are not valid: $bad. Nothing was upgraded."
  root_left() {
    nerr=$(sqv "select count(*) from sys.registry\$error;"); nopen=$(sqv "select count(*) from sys.registry\$upg_summary where con_id=-1 and starttime=endtime;")
    case "$nerr$nopen" in *[!0-9]*|"") die "cannot read the upgrade state of CDB\$ROOT: $nerr $nopen" ;; esac
  }
  root_left
  if [ "$nerr" != 0 ] || [ "$nopen" != 0 ]; then
    flog="$AU_DIR/logs/$SID/finish_upgrade/root_cleanup_$(date +%Y%m%d_%H%M%S)"
    mkdir -p "$flog"
    say "CDB\$ROOT is valid but keeps $nerr error row(s) of an earlier run; saving them to $flog/registry_error.txt"
    sq > "$flog/registry_error.txt" <<'SQL' || die "cannot save registry$error; nothing was changed"
set long 100000 longchunksize 200 lines 250
select to_char(timestamp,'YYYY-MM-DD HH24:MI:SS') t, identifier, script, message from sys.registry$error order by timestamp;
SQL
    sq <<'SQL' || true
col identifier for a20
select identifier, count(*), to_char(min(timestamp),'MM-DD HH24:MI') first_seen, to_char(max(timestamp),'MM-DD HH24:MI') last_seen from sys.registry$error group by identifier;
SQL
    (cd "$ORACLE_HOME/rdbms/admin" && "$ORACLE_HOME/perl/bin/perl" catctl.pl -F -c 'CDB$ROOT' -l "$flog" catupgrd.sql) \
      || die "catctl -F failed: read the logs in $flog"
    root_left
    [ "$nerr" = 0 ] && [ "$nopen" = 0 ] || die "CDB\$ROOT still has $nerr error row(s) and $nopen unfinished upgrade record(s): read the logs in $flog"
    say "PASS  the old errors of CDB\$ROOT are cleared"
  fi
  for c in $todo; do
    log="$AU_DIR/logs/$SID/finish_upgrade/$(printf '%s' "$c" | tr -c 'A-Za-z0-9_' '_')_$(date +%Y%m%d_%H%M%S)"
    mkdir -p "$log"
    say "===== $c was never upgraded: upgrading only this PDB (logs in $log). This can take an hour. ====="
    pdb_alter "$c" "close immediate"; pdb_alter "$c" "open upgrade"
    [ "$(sqv "select open_mode from v\$pdbs where name='$c';")" = MIGRATE ] || die "$c does not open in upgrade mode (see above)"
    rc=0; "$ORACLE_HOME/bin/dbupgrade" -c "$c" -l "$log" || rc=$?
    for f in "$log"/upg_summary.log; do [ -f "$f" ] && cat "$f"; done
    [ "$rc" = 0 ] || die "dbupgrade of $c ended with code $rc: read the logs in $log"
    pdb_alter "$c" "close immediate"; pdb_alter "$c" "open read write"
  done
  state
  [ -z "$todo$wrong" ] || die "still not upgraded:$todo$wrong. Read the logs in $AU_DIR/logs/$SID/finish_upgrade"
  recompile=1
fi
if [ -n "$recompile" ]; then
  say "===== recompiling all containers (utlrp) ====="
  mkdir -p "$AU_DIR/logs/$SID/finish_utlrp"
  (cd "$ORACLE_HOME/rdbms/admin" && "$ORACLE_HOME/perl/bin/perl" catcon.pl -n 4 -e -l "$AU_DIR/logs/$SID/finish_utlrp" -b utlrp -d "$ORACLE_HOME/rdbms/admin" utlrp.sql) \
    || die "utlrp failed: read the logs in $AU_DIR/logs/$SID/finish_utlrp"
  printf 'alter pluggable database all open;\nexit\n' | plus || true
  state
  [ -z "$recompile$wrong$todo" ] || die "CATPROC is still not VALID after utlrp: read the logs in $AU_DIR/logs/$SID/finish_utlrp and dba_errors"
fi
for c in $list; do
  bad=$(inc "$c" "select listagg(comp_id,',') within group (order by comp_id) from dba_registry where status='INVALID';")
  [ -z "$bad" ] || die "$c: invalid components: $bad. The parameter file, Oracle Restart and oratab were not changed."
done
if [ "$(seed_mode)" != "READ ONLY" ]; then
  pdb_alter 'PDB$SEED' "close immediate"; pdb_alter 'PDB$SEED' "open read only"
  [ "$(seed_mode)" = "READ ONLY" ] || die "PDB\$SEED does not open read only (see the errors above and the alert log). The parameter file, Oracle Restart and oratab were not changed."
fi
say "PASS  PDB\$SEED is open read only"
say "PASS  every container is upgraded"

say "===== parameter file ====="
cur="$ORACLE_HOME/dbs/init$SID.ora"; tmpd="$AU_DIR/logs/$SID/temp"; new=""; changed=""
if [ -f "$ORACLE_HOME/dbs/spfile$SID.ora" ]; then say "PASS  the 19c home has an spfile: not changed"
elif [ ! -f "$cur" ] || cmp -s "$cur" "$tmpd/during_upgrade_pfile_$SID.ora"; then
  # the pfile of the upgrade itself has settings that are meant only for the upgrade: do not keep it
  for f in "$tmpd/after_upgrade_pfile_$SID.ora" "$OLD_HOME/dbs/init$SID.ora"; do [ -f "$f" ] && { new=$f; break; }; done
  [ -n "$new" ] || { ls -l "$tmpd" "$OLD_HOME/dbs" || true; die "no parameter file to replace the upgrade pfile with; nothing was changed"; }
  grep -qiE "compatible[[:space:]]*=[[:space:]]*'?12\.2" "$new" || die "$new does not keep compatible=12.2; nothing was changed"
  say "replacing the upgrade pfile with $new. Differences (< upgrade pfile, > new):"
  [ ! -f "$cur" ] || diff "$cur" "$new" || true
  [ ! -f "$cur" ] || cp -p "$cur" "$cur.upgrade_time" || die "cannot save $cur"
  cp "$new" "$cur" || die "cannot write $cur"
  changed=1
else say "PASS  $cur is not the upgrade pfile: not changed"
fi
# 12.2 ran with an spfile: give the 19c home one too, made from the pfile the database runs with now
if [ ! -f "$ORACLE_HOME/dbs/spfile$SID.ora" ] && [ -f "$OLD_HOME/dbs/spfile$SID.ora" ] && [ -f "$cur" ] \
   && ! grep -qiE '^([^#=]*\.)?spfile[[:space:]]*=' "$cur"; then
  printf "whenever sqlerror exit failure\ncreate spfile='%s' from pfile='%s';\nexit\n" "$ORACLE_HOME/dbs/spfile$SID.ora" "$cur" \
    | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" || die "cannot create the spfile"
  say "PASS  spfile created in the 19c home"; changed=1
fi

say "===== network files ====="
for f in tnsnames.ora sqlnet.ora; do
  src="$OLD_HOME/network/admin/$f"; dst="$ORACLE_HOME/network/admin/$f"
  if [ -s "$src" ] && [ ! -s "$dst" ]; then cp "$src" "$dst" && say "copied $f from the 12.2 home" || say "WARN  cannot copy $f"
    ! grep -qF "$OLD_HOME" "$dst" || say "WARN  $dst still points into the 12.2 home: check it"
  elif [ -s "$src" ] && ! cmp -s "$src" "$dst"; then say "WARN  $f differs from the 12.2 one and was not changed"
  else say "PASS  $f"; fi
done

say "===== Oracle Restart ====="
out=$("$ORACLE_HOME/bin/srvctl" config database -db "$DBU" 2>&1) || true
case "$out" in
  *PRCD-1229*) say "WARN  Oracle Restart still has the 12.2 home" ;;
  *"Oracle home: $ORACLE_HOME"*) say "PASS  already registered with the 19c home" ;;
  *) printf '%s\n' "$out"; say "WARN  Oracle Restart does not show this database with the 19c home: it may not start after a reboot" ;;
esac
[ -n "$changed" ] || { "$ORACLE_HOME/bin/srvctl" status database -db "$DBU" 2>/dev/null | grep -q 'is running' || changed=1; }

if [ -n "$changed" ]; then
  say "===== restart ====="
  bounce_down
  if ! start_db; then
    if [ -f "$cur.upgrade_time" ] && [ -n "$new" ]; then
      bounce_down; cp "$cur" "$cur.failed"; cp "$cur.upgrade_time" "$cur"; start_db || true
      die "the database did not start with $new (kept as $cur.failed); the previous pfile is back"
    fi
    die "the database did not start: read the alert log"
  fi
fi
sq <<'SQL' || die "cannot open the PDBs"
alter pluggable database all open;
SQL
sq <<'SQL' || true
select status from v$instance;
select name, open_mode, restricted from v$pdbs;
select con_name, state from dba_pdb_saved_states;
select name, value from v$parameter where name in ('compatible','spfile','job_queue_processes','open_links','cluster_database');
SQL
"$ORACLE_HOME/bin/srvctl" config database -db "$DBU" || true
"""


def _au_steps(p: Project, add, au_pre: str, cfg: str) -> None:
    add("s11_au_analyze", "AutoUpgrade: analyze", "Upgrade",
        "Checks the database and writes a report. Fix every ERROR before deploy. If it reports JOB_QUEUE_PROCESSES, "
        "decide whether to raise it for the upgrade; jobs will then be able to run.",
        au_pre + _ora(pri.INVALID_FUNCS + "save_invalid\n" + cfg + r"""
@@R@@
fra_check warn
rc=0; "$JAVA" -jar "$JAR" -config "$AU_DIR/${SID}.cfg" -mode analyze -noconsole || rc=$?
log=$(ls -t "$AU_DIR"/logs/cfgtoollogs/upgrade/auto/status/status.log 2>/dev/null | head -1); [ -n "$log" ] && cat "$log"
rep=$(find "$AU_DIR/logs/$SID" -name '*preupgrade*.log' 2>/dev/null | sort | tail -1); [ -n "$rep" ] && { say "----- $rep -----"; cat "$rep"; }
[ "$rc" = 0 ] || die "analyze ended with code $rc"
# AutoUpgrade exits 0 even when a check failed that it cannot fix itself
if [ -n "$log" ] && grep -qE '\[Status\][[:space:]]+FAILURE' "$log"; then
  die "analyze found errors that AutoUpgrade cannot fix: see 'manual intervention needed' above, fix them and run this step again"
fi
""").replace("@@R@@", _ready(p)), repeatable=True)

    add("s11_blockers", "Check for known upgrade blockers (read only)", "Upgrade",
        "Looks in every container for the problems that stopped a real upgrade: broken column names in SYS/XDB views, running "
        "privilege captures and Multimedia synonyms left without Multimedia. Run it before the upgrade.",
        au_pre + _ora(_CHECK_BLOCKERS), repeatable=True)
    add("s11_fix_synonyms", "Drop broken Multimedia synonyms", "Upgrade",
        "Only if the check reports them: drops ORA_SI_ public synonyms that are invalid while Multimedia (ORDSYS) does not "
        "exist. Nothing else is changed. It can also be run after a failed upgrade, before continuing it.",
        au_pre + _ora(_FIX_SYNONYMS), repeatable=True, confirm="Invalid ORA_SI_ public synonyms are dropped in the PDBs.")

    restart = p.opt_au_restart
    body = r"""
@@R@@
@@G@@
""".replace("@@R@@", _ready(p)).replace("@@G@@", _need_grp(p)) + cfg + r"""
fra_check stop
@@CLEAR@@
touch "$AU_DIR/run_start"
"$JAVA" -jar "$JAR" -config "$AU_DIR/${SID}.cfg" -mode @@MODE@@ -noconsole > "$AU_DIR/deploy_console.log" 2>&1 &
pid=$!; seen=0
# upgrade mode: catctl restarts the database with a pfile in the folder of the job, which AutoUpgrade does not
# create in that mode. Put it there as soon as the folder of this run appears.
place_pfile() {
  local d src
  for d in "$AU_DIR/logs/$SID"/[0-9]*; do
    [ -d "$d" ] && [ "$d" -nt "$AU_DIR/run_start" ] && [ ! -f "$d/dbupgrade/during_upgrade_pfile_catctl.ora" ] || continue
    src=$(ls -t "$AU_DIR/logs/$SID"/*/dbupgrade/during_upgrade_pfile_catctl.ora 2>/dev/null | head -1)
    [ -n "$src" ] || src="$AU_DIR/logs/$SID/temp/during_upgrade_pfile_$SID.ora"
    mkdir -p "$d/dbupgrade" && cp "$src" "$d/dbupgrade/during_upgrade_pfile_catctl.ora" && say "copied $src to $d/dbupgrade/during_upgrade_pfile_catctl.ora"
  done
}
# on a failure, show the errors of the job that ran
job_errors() {
  local f; f=$(ls -t "$AU_DIR/logs/$SID"/[0-9]*/autoupgrade_err.log 2>/dev/null | head -1)
  [ -n "$f" ] && [ "$f" -nt "$AU_DIR/run_start" ] && { say "----- last lines of $f -----"; grep -E 'ERROR|ORA-[0-9]|PLS-[0-9]|CAUSE|REASON' "$f" | tail -n 30; }
  return 0
}
show() { n=$(wc -l < "$AU_DIR/deploy_console.log"); [ "$n" -gt "$seen" ] && sed -n "$((seen+1)),${n}p" "$AU_DIR/deploy_console.log"; seen=$n; }
i=0
while kill -0 "$pid" 2>/dev/null; do
  sleep 1; i=$((i+1))
@@PLACE@@  [ $((i % 10)) = 0 ] && show
  # only a status file written by this run: the one of an earlier run still says why that run failed
  if [ $((i % 60)) = 0 ]; then f="$AU_DIR/logs/cfgtoollogs/upgrade/auto/status/status.log"; [ -f "$f" ] && [ "$f" -nt "$AU_DIR/run_start" ] && { say "----- status $(date +%T) -----"; tail -n 8 "$f"; }; fi
done
rc=0; wait "$pid" || rc=$?; show
[ "$rc" = 0 ] || { job_errors; die "AutoUpgrade ended with code $rc"; }
grep -qiE 'Jobs failed[[:space:]]*\[[1-9]' "$AU_DIR/deploy_console.log" && { job_errors; die "AutoUpgrade reports a failed job"; }
grep -qiE 'Jobs finished[[:space:]]*\[1\]' "$AU_DIR/deploy_console.log" || die "AutoUpgrade did not report one finished job; check its logs"
"""
    # from the beginning: always upgrade mode. Otherwise deploy, unless an unfinished run in upgrade mode exists:
    # then the database is brought back to upgrade mode and that job is continued.
    body = body.replace("@@CLEAR@@", r"""say "removing the checkpoints of the failed run (its logs stay)"
"$JAVA" -jar "$JAR" -config "$AU_DIR/${SID}.cfg" -clear_recovery_data </dev/null || die "cannot clear the AutoUpgrade recovery data" """.rstrip() if restart else "")
    body = body.replace("@@PLACE@@", "  place_pfile\n").replace("@@MODE@@", '"$MODE"')
    pick = r"""
MODE=@@FIRST@@
if [ "$MODE" = upgrade ]; then
@@START@@fi
"""
    if restart:
        pick = pick.replace("@@FIRST@@", "upgrade")
    else:
        pick = pick.replace("@@FIRST@@", 'deploy; [ ! -f "$AU_DIR/upgrade_mode" ] || MODE=upgrade')
    body = pick.replace("@@START@@", _RESTART_UPGRADE_MODE) + body.replace(
        'touch "$AU_DIR/run_start"', 'touch "$AU_DIR/run_start"\n[ "$MODE" != upgrade ] || touch "$AU_DIR/upgrade_mode"'
    ) + 'if [ "$MODE" = upgrade ]; then rm -f "$AU_DIR/upgrade_mode"\n' + _AFTER_RESTART + "fi\n"
    pre = au_pre + r"""
MODE_FILE="$AU_DIR/upgrade_mode"
if @@WANT@@; then
  [ -z "$PMON" ] || [ "$CUR_HOME" = "$NEW_HOME" ] || die "the instance runs from $CUR_HOME, so the upgrade has not started: untick 'from the beginning' on the Method page (or remove $MODE_FILE)"
  CUR_HOME=$NEW_HOME
fi
""".replace("@@WANT@@", "true" if restart else '[ -f "$MODE_FILE" ]')
    add("s12_au_deploy", "AutoUpgrade: upgrade to 19c" + (" (from the beginning)" if restart else ""), "Upgrade",
        "Upgrades CDB$ROOT, PDB$SEED and the PDB. It does not start when the recovery area has less than %d GB free. " % FRA_MIN_GB +
        ("FROM THE BEGINNING is selected: it restarts the database in upgrade mode from the 19c home, removes the checkpoints of "
         "AutoUpgrade and runs AutoUpgrade in upgrade mode. That mode does not do every post-upgrade task: read the end of the log. "
         "If this run fails, fix the cause, UNTICK the option and run the step again: it continues the same job." if restart else
         "In snapshot mode it refuses to start without a guaranteed restore point. This takes long; closing the application does "
         "not stop it. On failure read the AutoUpgrade logs on the Logs page, fix the cause and run the step again: AutoUpgrade resumes. "
         "An unfinished run in upgrade mode is continued in upgrade mode. If it keeps failing, tick 'from the beginning' on the Method page."),
        pre + _ora(pri.INVALID_FUNCS + "save_invalid\n" + body), confirm="This database will be upgraded to 19c." if not restart else
        "The database is restarted in upgrade mode and the whole upgrade runs again from the beginning.")
    add("s12_finish", "Finish: parameter file, Oracle Restart and oratab", "Upgrade",
        "Run after a successful upgrade. A PDB that was left on 12.2 is upgraded first. Then it replaces the upgrade-time pfile, copies missing network files, moves the Oracle Restart "
        "registration and oratab to the 19c home, restarts the database and opens the PDBs. It changes only what is not done yet.",
        au_pre + r"""
[ -z "$PMON" ] || [ "$CUR_HOME" = "$NEW_HOME" ] || die "the instance runs from $CUR_HOME: the upgrade is not done"
CUR_HOME=$NEW_HOME
""" + _RESTART_AS_ROOT + _ora(_FINISH) + r"""
if grep -q "^$SID:$NEW_HOME:" /etc/oratab; then say "PASS  /etc/oratab already has the 19c home"
else
  cp -p /etc/oratab /etc/oratab.before_oub || die "cannot save /etc/oratab"
  if grep -q "^$SID:" /etc/oratab; then sed -i "s|^$SID:[^:]*:|$SID:$NEW_HOME:|" /etc/oratab || die "cannot change /etc/oratab"
  else echo "$SID:$NEW_HOME:N" >> /etc/oratab; fi
  say "PASS  /etc/oratab changed (old copy: /etc/oratab.before_oub)"
fi
grep "^$SID:" /etc/oratab
[ -z "$left" ] || die "the database is upgraded and open, only the Oracle Restart registration is still on the 12.2 home. Send this log."
""", confirm="A PDB left on 12.2 is upgraded; the parameter file, Oracle Restart and oratab are changed and the database is restarted. "
                "If the Oracle Restart registration cannot be moved in place, it is removed and added again from the 19c home; the database itself is not touched by that.")


def _dbua_steps(p: Project, add) -> None:
    add("s11_dbua_prereq", "DBUA: prerequisite checks", "Upgrade",
        "dbua -silent -executePreReqs. Fix every error it reports before the upgrade. Logs: cfgtoollogs/dbua on the "
        "Server logs page.",
        _ora(pri.INVALID_FUNCS + "save_invalid\n" + r"""
@@R@@
fra_check warn
"$NEW_HOME/bin/dbua" -silent -executePreReqs -sid "$SID" -oracleHome "$OLD_HOME" || die "DBUA prerequisite checks failed"
""").replace("@@R@@", _ready(p)), repeatable=True)

    def flag(v):
        return "true" if v else "false"
    options = "-createGRP %s -upgradeTimezone %s -recompile_invalid_objects %s" % (
        flag(p.opt_grp), flag(p.opt_timezone), flag(p.opt_recompile))
    add("s12_dbua_upgrade", "DBUA: upgrade to 19c", "Upgrade",
        "Runs DBUA in silent mode. It does not start when the recovery area has less than %d GB free. " % FRA_MIN_GB +
        "In snapshot mode it refuses to start without the restore point. This takes long; "
        "closing the application does not stop it. On failure read the DBUA logs before doing anything else.",
        _ora(pri.INVALID_FUNCS + "save_invalid\n" + r"""
@@R@@
@@G@@
grep -q "^$SID:$OLD_HOME:" /etc/oratab || [ "$CUR_HOME" = "$NEW_HOME" ] || die "/etc/oratab needs the line $SID:$OLD_HOME:N"
fra_check stop
"$NEW_HOME/bin/dbua" -silent -sid "$SID" -oracleHome "$OLD_HOME" @@OPTIONS@@ || die "DBUA ended with an error"
export ORACLE_HOME="$NEW_HOME" LD_LIBRARY_PATH="$NEW_HOME/lib"
v=$(sqv 'select version from v$instance;'); case "$v" in 19.*) say "instance version $v" ;; *) die "instance version is '$v', the upgrade did not finish" ;; esac
[ "$(sqv "select status from dba_registry where comp_id='CATPROC';")" = VALID ] || die "CATPROC is not VALID"
""".replace("@@OPTIONS@@", options).replace("@@R@@", _ready(p)).replace("@@G@@", _need_grp(p))), confirm="This database will be upgraded to 19c.")


_VALIDATE = r"""
sq <<'SQL'
col comp_id for a12
col version for a14
col owner for a25
select version from v$instance;
select name, open_mode, restricted from v$pdbs;
select con_id, comp_id, version, status from cdb_registry order by 1,2;
select con_id, patch_id, action, status from cdb_registry_sqlpatch order by 1;
select con_id, owner, object_type, count(*) from cdb_objects where status='INVALID' group by con_id, owner, object_type order by 1,2,3;
select name, value from v$parameter where name in ('compatible','open_links','job_queue_processes');
SQL
say "databases registered in Oracle Restart (check there is no stale entry for this instance):"
"$ORACLE_HOME/bin/srvctl" config database
"""


_FRA_WATCH = r"""
sq <<'SQL'
col name for a20
select name, round(space_limit/1024/1024/1024) limit_gb, round(space_used/1024/1024/1024) used_gb, round(space_used/space_limit*100,1) pct from v$recovery_file_dest;
select name, guarantee_flashback_database, round(storage_size/1024/1024/1024,1) gb from v$restore_point;
SQL
"""


def _au_cfg(p: Project) -> str:
    return r"""
mkdir -p "$AU_DIR"
cat > "$AU_DIR/${SID}.cfg" <<CFG
global.autoupg_log_dir=$AU_DIR/logs
upg1.source_home=$OLD_HOME
upg1.target_home=$NEW_HOME
upg1.sid=$SID
""" + "".join(line + "\n" for line in p.au_config()) + r"""CFG
cat "$AU_DIR/${SID}.cfg"
JAVA="$NEW_HOME/jdk/bin/java"; JAR=$(ls "$STAGE_DIR"/autoupgrade_jar/*.jar | head -1); [ -n "$JAR" ] || die "autoupgrade.jar is not uploaded"
[ -x "$JAVA" ] || die "install the 19c home first"
"""


_AU_PRE = r"""
mkdir -p "$AU_DIR" && chown "$ORA_USER" "$AU_DIR" || die "cannot create $AU_DIR"
"""

_DG_FILE = '/var/lib/oub/$NAME/dg_before.env'


_JOBS_FILE = '/var/lib/oub/$NAME/jobs_before.env'

_JOBS_NOW = "select value from v\\$parameter where name='job_queue_processes';"


def _jobs_off_script() -> str:
    """Root: save job_queue_processes once, then set it to 0."""
    return ('F="%s"; mkdir -p "$(dirname "$F")"\n' % _JOBS_FILE +
            'if [ ! -f "$F" ]; then\n'
            '  v=$(' + _ora('sqv "%s"\n' % _JOBS_NOW).rstrip() + '\n) || die "cannot read job_queue_processes; nothing was changed"\n'
            """  printf '%s\\n' "$v" | grep -qE '^[0-9]+$' || die "cannot read job_queue_processes (got: $v); nothing was changed"\n"""
            """  printf 'JOB_QUEUE_PROCESSES_OLD=%s\\n' "$v" > "$F"\n"""
            'fi\nsay "saved value:"; cat "$F"\n'
            'grep -q "=0$" "$F" && say "WARN  the saved value is 0, so 0 is what will be put back. If it was set to 0 by hand before this step, '
            'write the real value into $F now."\n' + _ora(r"""
sq <<'SQL'
alter system set job_queue_processes=0 scope=both;
select name, value from v$parameter where name='job_queue_processes';
SQL
"""))


def _jobs_on_script(file: str) -> str:
    """Root: put the saved value back."""
    return ('F="%s"\n' % file +
            '[ -f "$F" ] || die "no saved value ($F): nothing was changed"\n'
            """v=$(sed -n 's/^JOB_QUEUE_PROCESSES_OLD=\\([0-9][0-9]*\\)$/\\1/p' "$F")\n"""
            '[ -n "$v" ] || die "no job_queue_processes value in $F: nothing was changed"\n'
            'say "putting back job_queue_processes=$v"\n' +
            as_user("ORA_USER", ORA_FUNCS + r"""
sq <<SQL
alter system set job_queue_processes=$JOBS scope=both;
select name, value from v\$parameter where name='job_queue_processes';
SQL
""", _ENV + ' JOBS="$v"'))


def _primary_before(add) -> None:
    add("p10_defer", "Stop redo shipping to the standbys", "Upgrade",
        "Stop the application first. Sends the last redo, disables the broker and defers every standby destination. The standbys "
        "stay on 12.2 as a second way back. The old settings are saved and put back after the standbys are on 19c.",
        'F="%s"; mkdir -p "$(dirname "$F")"\n' % _DG_FILE +
        'if [ ! -f "$F" ]; then\n'
        '  vals=$(' + _ora(pri.DEFER_READ).rstrip() + '\n) || die "cannot read the Data Guard settings; nothing was changed"\n'
        """  printf '%s\\n' "$vals" | grep -E '^(STATE_[0-9]+=[a-z]+|BROKER=(TRUE|FALSE))$' > "$F"\n"""
        '  grep -q "^BROKER=" "$F" || { rm -f "$F"; die "cannot save the Data Guard settings; nothing was changed"; }\n'
        'fi\nsay "saved settings:"; cat "$F"\n' + _ora(pri.DEFER),
        confirm="PRODUCTION: redo shipping to all standbys stops and the broker is disabled.")
    add("p11_grp", "Create the guaranteed restore point", "Upgrade",
        "The way back: flashback database to this point, then open on 12.2. It needs free space in the recovery area until it "
        "is dropped.", _ora(pri.CREATE_GRP))
    add("p12_jobs_off", "Save job_queue_processes and set it to 0", "Upgrade",
        "Saves the current value and sets 0, so no database job starts during the upgrade and the application test. "
        "A later step puts the saved value back.", _jobs_off_script(),
        confirm="PRODUCTION: database jobs stop starting until the value is put back.")


def _primary_after(add) -> None:
    _multimedia_step(add)
    add("s13_validate", "Validate the upgraded database", "Test",
        "Components, SQL patches and PDB state. All components should be VALID (or OPTION OFF). Then recompiles and lists only the objects that became invalid compared with the list saved on 12.2.",
        _AU_PRE + _ora(_VALIDATE + pri.INVALID_FUNCS + pri.INVALID_COMPARE), repeatable=True)
    add("s14_fra", "Watch FRA space", "Test", "Flashback logs and archived logs grow while the restore point exists. "
        "If the recovery area fills up, the database stops. Run often.", _ora(_FRA_WATCH), repeatable=True)
    add("s15_app_test", "Application test", "Test",
        "Test the application. This is the moment to decide: go on with 19c, or use the step 'Way back'. Data written "
        "after the restore point is lost if you go back.", kind="manual")
    add("p16_jobs_on", "Put job_queue_processes back", "Test",
        "Puts back the value saved before the upgrade. Jobs that are overdue start right away. Run it when the database "
        "may run its jobs again. Data written by jobs is lost too if you go back to 12.2 afterwards.",
        _jobs_on_script(_JOBS_FILE), confirm="PRODUCTION: database jobs start running again.")
    add("p20_enable", "Start redo shipping again", "Standbys",
        "Run only after EVERY standby was moved to the 19c home (choose 'Standby after primary' on the Method page and connect "
        "to each standby). Puts the destination states and the broker back.",
        r"""
[ -f "@@F@@" ] || die "the saved Data Guard settings are missing (@@F@@)"
DG_SAVED=$(tr '\n' ' ' < "@@F@@")
""".replace("@@F@@", _DG_FILE) + as_user("ORA_USER", ORA_FUNCS + pri.ENABLE, _ENV + ' DG_SAVED="$DG_SAVED"'),
        confirm="Redo shipping to the standbys starts. A standby that is still on 12.2 will stop applying.")
    add("p21_drop_grp", "Drop the restore point (no way back after this)", "Finish up",
        "When the application runs well on 19c. Frees the recovery area.", _ora(pri.DROP_GRP),
        confirm="After this the database can NOT be flashed back to 12.2.")
    add("p30_back", "Way back: flashback to 12.2", "Return",
        "Only if the upgrade has to be undone, before the restore point is dropped. Stops the database, moves Oracle Restart "
        "and oratab back to the 12.2 home, flashes back to the restore point and opens with RESETLOGS. Everything written after "
        "the restore point is lost. Then run 'Start redo shipping again'. Standbys that were already moved to 19c must be "
        "rebuilt or flashed back by hand.",
        pri.REGISTRY_FUNCS + _ora(pri.BACK_CHECK) + r"""
if registered_at "$NEW_HOME"; then
  asu "$ORA_USER" "$NEW_HOME" "$NEW_HOME/bin/srvctl" stop database -db "$DB_UNIQUE_NAME" || say "the database was not running"
  register "$OLD_HOME" "$NEW_HOME" downgrade database -db "$DB_UNIQUE_NAME" -oraclehome "$OLD_HOME" -targetversion 12.2.0.1 || say "WARN  Oracle Restart still has the 19c home: the flashback goes on, send this log"
  if conf "$OLD_HOME" | grep -q "^Spfile:.*$NEW_HOME"; then register_spfile=1; else register_spfile=""; fi
  [ -z "$register_spfile" ] || asu "$ORA_USER" "$OLD_HOME" "$OLD_HOME/bin/srvctl" modify database -db "$DB_UNIQUE_NAME" -spfile "$OLD_HOME/dbs/spfile$SID.ora" || say "WARN  set the spfile path of the registration by hand"
fi
printf 'shutdown immediate\nexit\n' | runuser -u "$ORA_USER" -- env ORACLE_HOME="$CUR_HOME" ORACLE_SID="$SID" "$CUR_HOME/bin/sqlplus" -L -s "/ as sysdba" || true
""" + _ora(pri.FLASHBACK) + r"""
oratab_home "$OLD_HOME"
if registered_at "$OLD_HOME"; then
  printf 'shutdown immediate\nexit\n' | runuser -u "$ORA_USER" -- env ORACLE_HOME="$OLD_HOME" ORACLE_SID="$SID" "$OLD_HOME/bin/sqlplus" -L -s "/ as sysdba" || true
  asu "$ORA_USER" "$OLD_HOME" "$OLD_HOME/bin/srvctl" start database -db "$DB_UNIQUE_NAME" || die "Oracle Restart cannot start the database: start it with sqlplus and send this log"
fi
F="@@JOBS@@"
v=$(sed -n 's/^JOB_QUEUE_PROCESSES_OLD=\([0-9][0-9]*\)$/\1/p' "$F" 2>/dev/null)
if [ -n "$v" ]; then
  say "putting back job_queue_processes=$v"
  printf 'alter system set job_queue_processes=%s scope=both;\nexit\n' "$v" | runuser -u "$ORA_USER" -- env ORACLE_HOME="$OLD_HOME" ORACLE_SID="$SID" "$OLD_HOME/bin/sqlplus" -L -s "/ as sysdba" || say "WARN  set job_queue_processes=$v by hand"
fi
""".replace("@@JOBS@@", _JOBS_FILE), confirm="PRODUCTION: everything written since the restore point is LOST and the database goes back to 12.2.")


def _remove_old_home(add, mode: str) -> None:
    add("z90_remove_home", "Remove the 12.2 home (no way back after this)", "Finish up",
        "Only when everything runs well on 19c. First checks that no process, database file, parameter, wallet, Oracle Restart "
        "resource, listener or oratab line uses the old home and that no guaranteed restore point is left. Then saves a "
        "compressed copy in the stage folder, moves the profile and cron entries of the owner to the 19c home, removes the "
        "home from the inventory and deletes it.",
        _ora(pri.REMOVE_CHECK_ROLE[mode] + pri.REMOVE_CHECK_DB) + pri.REMOVE_HOME,
        confirm="The 12.2 home is DELETED. The database can not be downgraded or flashed back to 12.2 any more.")


def _timezone_step(add) -> None:
    add("s12_timezone", "Upgrade the time zone file (CDB and PDBs)", "Upgrade",
        "Brings CDB$ROOT and every PDB to the newest time zone version of the 19c home with Oracle's utltz scripts. Each "
        "container is restarted. A container that is already there is skipped. PDB$SEED cannot be changed.",
        _ora(pri.TIMEZONE),
        confirm="The database and its PDBs are restarted in upgrade mode, one after the other. Sessions are disconnected.")


def _compatible_step(add, mode: str) -> None:
    standbys = pri.COMPAT_STANDBYS.strip() if mode == "primary" else ":"
    note = {"primary": " Run it on every standby first: it is checked here, over the network.",
            "redo": " On a standby run it BEFORE the primary.", "failover": ""}[mode]
    add("z80_compatible", "Set compatible=19.0.0 (no way back after this)", "Upgrade" if mode == "failover" else "Finish up",
        "compatible is one value for the whole container database, so every PDB gets it; each container is checked. "
        "Guaranteed restore points are dropped first and the database is restarted. After it there is no flashback or "
        "downgrade to 12.2." + note,
        _ora(pri.COMPATIBLE.replace("@@STANDBYS@@", standbys)), needs_password=mode == "primary",
        confirm="NO WAY BACK: restore points are dropped, compatible becomes 19.0.0 and the database is restarted.")


def _redo_steps(add) -> None:
    add("r10_switch", "Move this standby to 19c and apply the redo of the upgrade", "Upgrade",
        "Stops redo apply, copies password, parameter, broker and network files to the 19c home, moves the Oracle Restart "
        "registration and oratab, mounts from 19c and starts redo apply.",
        pri.REGISTRY_FUNCS + r"""
if [ "$CUR_HOME" != "$NEW_HOME" ]; then
""" + _ora(pri.SWITCH_PREPARE) + r"""
fi
CUR_HOME=$NEW_HOME
registered_at "$NEW_HOME" || register "$NEW_HOME" "$NEW_HOME" upgrade database -db "$DB_UNIQUE_NAME" -o "$NEW_HOME" || say "WARN  Oracle Restart still has the 12.2 home"
oratab_home "$NEW_HOME"
""" + _ora(pri.SWITCH_START), confirm="This standby is restarted from the 19c home.")
    add("r11_lag", "Check redo apply on this standby (read only)", "Test",
        "Lag and gap. It reaches zero after redo shipping was started again on the primary.", _ora(pri.STANDBY_LAG), repeatable=True)


def _detect_step(p: Project, add) -> None:
    """Read only, except that it brings along parameter values saved by an earlier version of this program."""
    up = ["s11_au_analyze", "s12_au_deploy"] if p.method == "autoupgrade" else ["s11_dbua_prereq", "s12_dbua_upgrade"]
    body = r"""
for old in /var/lib/oub_v3/*/originals_v3.env /var/lib/oub_v2/*/originals_v2.env /var/lib/oub_v1/*/originals_v1.env; do
  if [ ! -f "$ORIG" ] && [ -f "$old" ]; then mkdir -p "$(dirname "$ORIG")"; cp -p "$old" "$ORIG"; say "brought saved parameter values from $old"; fi
done
ORIG_OK=""; [ -f "$ORIG" ] && ORIG_OK=1
""" + as_user("ORA_USER", ORA_FUNCS + r"""
say "===== this database ====="
sq <<'SQL' || say "cannot query the database (is it started?)"
select name, db_unique_name, database_role, open_mode, cdb from v$database;
select version from v$instance;
SQL
say "===== all members of the Data Guard configuration ====="
sq <<'SQL' || say "cannot read v$dataguard_config"
col db_unique_name for a30
col parent_dbun for a30
select db_unique_name, parent_dbun, dest_role from v$dataguard_config;
SQL
"$ORACLE_HOME/bin/dgmgrl" -silent / "show configuration" 2>&1
for m in $(printf 'set pages 0 feedback off\nselect db_unique_name from v$dataguard_config;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | grep -E '^[A-Za-z0-9_$#]+ *$'); do
  say "--- $m"; "$ORACLE_HOME/bin/dgmgrl" -silent / "show database '$m' 'DGConnectIdentifier'" 2>&1
done
say "===== what is already done in the database ====="
r=$(role); say "role of this database: $r"
grp=$(sqv "select count(*) from v\$restore_point where guarantee_flashback_database='YES';")
ol=$(sqv "select value from v\$parameter where name='open_links';")
jq=$(sqv "select value from v\$parameter where name='job_queue_processes';")
v=$(sqv 'select version from v$instance;')
cp_=$(sqv "select status from dba_registry where comp_id='CATPROC';")
if [ "$ol" = 0 ] && [ "$jq" = 0 ]; then
  if [ -n "$ORIG_OK" ]; then echo "OUB-DONE s09_isolate open_links and job_queue_processes are 0"
  else say "open_links and job_queue_processes are 0 but the old values are not saved: note them yourself"; fi
fi
[ "$r" = "SNAPSHOT STANDBY" ] && [ "$grp" -ge 1 ] 2>/dev/null && echo "OUB-DONE s10_snapshot snapshot standby with a restore point"
case "$v" in 19.*) [ "$cp_" = VALID ] && { @@UPDONE@@ } ;; esac
@@PRIM@@
true
""", _ENV + ' ORIG_OK="$ORIG_OK"') + r"""
say "===== what is already done on the server ====="
ru_of() { runuser -u "$2" -- "$1/OPatch/opatch" lspatches -oh "$1" 2>/dev/null | grep -oE 'Database Release Update *: *19\.[0-9]+' | grep -oE '[0-9]+$' | sort -n | tail -1; }
say "preinstall package: $(rpm -q oracle-database-preinstall-19c 2>/dev/null || echo 'not installed')"
GI_OK=""; g=$(ru_of "$GRID_HOME" "$GRID_USER")
if [ -n "$g" ] && [ "$g" -ge 21 ]; then GI_OK=1; echo "OUB-DONE s06_gi_prepare Grid home is at 19.$g"; echo "OUB-DONE s07_gi_apply Grid home is at 19.$g"; echo "OUB-NOFILE gi_ru_zip"
elif [ -n "$g" ]; then say "Grid home is at 19.$g: it needs release update 19.21 or later (steps Grid patch)"
else say "Grid home release update: not readable or none"; fi
DB_OK=""; inv=$(awk -F= '$1=="inventory_loc"{print $2}' /etc/oraInst.loc 2>/dev/null)
if [ -x "$NEW_HOME/bin/oracle" ] && grep -q "LOC=\"$NEW_HOME\"" "$inv/ContentsXML/inventory.xml" 2>/dev/null; then
  d=$(ru_of "$NEW_HOME" "$ORA_USER"); echo "OUB-NOFILE db_zip"
  if [ -n "$d" ] && [ "$d" -ge 21 ]; then DB_OK=1; echo "OUB-DONE s08_db_home 19c home installed at 19.$d"; echo "OUB-NOFILE db_ru_zip"; echo "OUB-NOFILE opatch_zip"
  else say "the 19c home is installed but has no release update 19.21 or later: apply it before the upgrade"; fi
elif [ -f "$NEW_HOME/runInstaller" ]; then
  say "19c software is unzipped in $NEW_HOME but not installed: the install step will use it"; echo "OUB-NOFILE db_zip"
else say "no 19c software in $NEW_HOME"; fi
if command -v chronyd >/dev/null && [ -n "$NTP_SERVER" ]; then
  off=$(chronyd -Q -t 15 "server $NTP_SERVER iburst" 2>&1 | awk '/System clock wrong by/ {print $(NF-2)}' | tail -1)
  if [ -n "$off" ] && awk -v o="$off" 'BEGIN{exit !(o<0?-o<5:o<5)}'; then echo "OUB-DONE s05_clock offset $off s"; else say "clock offset: ${off:-NTP server did not answer}"; fi
elif chronyc tracking 2>/dev/null | grep -qE '^Leap status +: +Normal'; then echo "OUB-DONE s05_clock chrony is synchronised"
else say "clock: not synchronised by chrony. Enter an NTP server, or set the time by hand and run the clock step"; fi
[ -n "$GI_OK" ] && [ -n "$DB_OK" ] && echo "OUB-NOFILE combo_zip"
JAR_OK=""; ls "$STAGE_DIR"/autoupgrade_jar/*.jar >/dev/null 2>&1 && { JAR_OK=1; echo "OUB-NOFILE autoupgrade_jar"; }
[ -n "$GI_OK" ] && [ -n "$DB_OK" ] && { @@JARTEST@@; } && echo "OUB-DONE s04_upload nothing left to copy"
true
"""
    if p.standby_mode == "primary":
        prim = ('[ "$r" = PRIMARY ] && [ "$(sqv "select count(*) from v\\$restore_point where name=\'%s\';")" = 1 ] '
                '&& echo "OUB-DONE p11_grp the restore point exists"' % pri.GRP)
    elif p.standby_mode == "redo":
        prim = 'true'
    elif p.standby_mode == "failover":
        prim = ('[ "$r" = PRIMARY ] && { if detached; then echo "OUB-DONE s10_failover already an independent database"; '
                'else say "THIS IS A PRIMARY DATABASE that this program did not detach: it will not be upgraded."; fi; }')
    else:
        prim = '[ "$r" = "PRIMARY" ] && say "THIS IS A PRIMARY DATABASE: this program does not upgrade a primary."'
    body = body.replace("@@PRIM@@", prim)
    body = body.replace("@@UPDONE@@", " ".join('echo "OUB-DONE %s the database is already 19c";' % i for i in up))
    body = body.replace("@@JARTEST@@", '[ -n "$JAR_OK" ]' if p.method == "autoupgrade" else "true")
    add("s00_detect", "Detect roles, standbys and what is already done", "Prepare",
        "Read only. Lists every member of the Data Guard configuration and the role of this database, then marks the "
        "steps that are already done, including things you did by hand. Run it first, and again after manual work.",
        body, repeatable=True)


# ------------------------------------------------------------------ the plan
def plan(p: Project) -> List[Step]:
    head = _head(p)
    precheck = (Path(__file__).parent / "precheck_upgrade.sh").read_text(encoding="utf-8")
    steps: List[Step] = []

    def add(id_, title, phase, help_, body="", **kw):
        steps.append(Step(id_, title, phase, help_, (head + body) if body else "", **kw))

    primary, redo = p.standby_mode == "primary", p.standby_mode == "redo"
    # ---- prepare
    _detect_step(p, add)
    add("s01_precheck", "Precheck of this server (read only)", "Prepare",
        "Runs precheck and shows all results, including every container and the broker. Changes nothing.",
        as_user("ORA_USER", precheck, "", tag="OUBPRE"), repeatable=True)

    if primary:
        add("p02_gate", "Go / no-go checks of the primary (read only)", "Prepare",
            "Role, COMPATIBLE, ARCHIVELOG, recovery area, a recent RMAN backup, standby destinations without gap, fast-start "
            "failover and free space. Fix every FAIL before going on.", _ora(pri.GATE), repeatable=True)
    elif not redo:
        add("s02_gate", "Go / no-go checks (read only)", "Prepare",
        "Role, COMPATIBLE, FRA, broker status, free space and clock. Fix every FAIL before going on.",
            _ora(r"""
bad=0
check() { if [ "$1" = ok ]; then say "PASS  $2"; else say "FAIL  $2"; bad=1; fi; }
r=$(role); case "$r" in "PHYSICAL STANDBY") check ok "role is $r" ;; *) check no "role is '$r', expected PHYSICAL STANDBY" ;; esac
c=$(sqv "select value from v\$parameter where name='compatible';")
case "$c" in 12.2*) check ok "compatible=$c (never change it)" ;; *) check no "compatible=$c, expected 12.2.x" ;; esac
f=$(sqv "select value from v\$parameter where name='db_recovery_file_dest';")
[ -n "$f" ] && check ok "FRA is $f" || check no "no FRA configured"
out=$("$ORACLE_HOME/bin/dgmgrl" -silent / "show configuration" 2>&1); printf '%s\n' "$out"
# other standbys may have warnings: what matters here is this standby and the primary
cfg_st=$(printf '%s\n' "$out" | grep -A1 'Configuration Status' | grep -oE 'SUCCESS|WARNING|ERROR|DISABLED' | head -1)
[ "$cfg_st" = SUCCESS ] && check ok "broker configuration SUCCESS" || say "WARN  broker configuration is ${cfg_st:-unknown}: check the other members before you go on"
dbstatus() { local o; o=$("$ORACLE_HOME/bin/dgmgrl" -silent / "show database '$1'" 2>&1); printf '%s\n' "$o" >&2; printf '%s\n' "$o" | grep -A1 'Database Status' | grep -oE 'SUCCESS|WARNING|ERROR|DISABLED' | head -1; }
s=$(dbstatus "$DBU"); [ "$s" = SUCCESS ] && check ok "this standby is SUCCESS in the broker" || check no "this standby is ${s:-unknown} in the broker"
pdb=$(sqv "select db_unique_name from v\$dataguard_config where dest_role='PRIMARY DATABASE';")
s=$(dbstatus "$pdb"); case "$s" in SUCCESS) check ok "primary $pdb is SUCCESS in the broker" ;; WARNING) say "WARN  primary $pdb has warnings, read them above" ;; *) check no "primary $pdb is ${s:-unknown} in the broker" ;; esac
d=$(dirname "$NEW_HOME"); while [ ! -d "$d" ]; do d=$(dirname "$d"); done
g=$(df -BG --output=avail "$d" | tail -1 | tr -dc 0-9); [ "$g" -ge 40 ] && check ok "${g} GB free for the 19c home and staging" || check no "only ${g} GB free under $d, 40 GB wanted"
say "server date: $(date '+%F %T %Z')"; say "hardware clock: $(hwclock -r 2>/dev/null || echo 'not readable by this user')"
[ "$bad" = 0 ] || die "one or more checks failed"
"""), repeatable=True)

    add("s03_manual", "Confirm backup, DR and Oracle Support answer", "Prepare",
        "Confirm all of these yourself:\n"
        "1. The other standbys (cdgracn, cdgracb, cdgracd) are applying without errors.\n"
        "2. No application or report reads from this standby.\n"
        "3. A recent, validated RMAN backup of the database exists.\n"
        "4. Oracle Support (SR) confirmed the way back: flashback of an upgraded snapshot standby to 12.2.\n"
        "5. The primary keeps its archived logs long enough to resynchronise this standby after the test.",
        kind="manual")
    if primary:
        steps[-1].help = (
            "Confirm all of these yourself:\n"
            "1. A validated RMAN backup exists and you know how to restore it (second way back after the restore point).\n"
            "2. A change window is agreed: the application is down from the step that stops redo shipping until the test passed.\n"
            "3. The same upgrade was run from the beginning to the end on a copy of this database.\n"
            "4. Backup jobs that delete archived logs are off during the window: the standbys still need them.")
    elif redo:
        steps[-1].help = (
            "Confirm all of these yourself:\n"
            "1. The primary is upgraded to 19c and validated.\n"
            "2. The primary still has every archived log since redo shipping was stopped.\n"
            "3. The 19c home here will get the same release update as on the primary.")
    elif p.standby_mode == "failover":
        steps[-1].help = (
            "Confirm all of these yourself:\n"
            "1. The primary and the other standbys are healthy: after the failover this server protects nothing.\n"
            "2. No production connect string or service lists this server.\n"
            "3. No RMAN backup job (cron) on this server uses a shared catalog or backup media: the copy keeps the same DBID.\n"
            "4. A recent, validated RMAN backup of the database exists.\n"
            "5. You accept that this standby has to be built again afterwards.")

    add("s04_upload", "Copy installer files to the server", "Prepare",
        "Uploads the files chosen on the Files page. A broken upload resumes; every file is verified with SHA-256.",
        kind="upload")

    if not (primary or redo):   # it stops the database and Grid: never as part of a plan for the primary
        add("s05_clock", "Set the server clock (NTP or by hand)", "Prepare",
            "Stops the database and Grid, sets the time from the NTP server, then starts Grid again. Skipped when the "
            "clock is already right. Without an NTP server on the Server page, set the time by hand first: this step then "
            "only writes it to the hardware clock, so it survives a reboot, and restarts nothing.",
            r"""
if [ -z "$NTP_SERVER" ]; then
      say "no NTP server: the server time is taken as correct: $(date '+%F %T %Z')"
      say "hardware clock before: $(hwclock -r 2>&1)"
      run hwclock --systohc
      say "hardware clock after: $(hwclock -r 2>&1)"
      exit 0
fi
command -v chronyd >/dev/null || die "chrony is not installed"
off=$(chronyd -Q -t 15 "server $NTP_SERVER iburst" 2>&1 | tee /dev/stderr | awk '/System clock wrong by/ {print $(NF-2)}' | tail -1)
[ -n "$off" ] || die "the NTP server $NTP_SERVER did not answer; nothing was changed"
if awk -v o="$off" 'BEGIN{exit !(o<0?-o<5:o<5)}'; then say "the clock is already right (offset $off s)"; exit 0; fi
say "clock offset is $off seconds; stopping the database and Grid"
[ -f /etc/chrony.conf.before_oub ] || cp -p /etc/chrony.conf /etc/chrony.conf.before_oub
sed -i 's/^\(server\|pool\) /#&/' /etc/chrony.conf
grep -qx "server $NTP_SERVER iburst" /etc/chrony.conf || echo "server $NTP_SERVER iburst" >> /etc/chrony.conf
""" + as_user("ORA_USER", ORA_FUNCS + '"$CUR_HOME/bin/srvctl" stop database -db "$DBU" || say "database was not running"', _ENV)
            + r"""
run "$GRID_HOME/bin/crsctl" stop has
run systemctl restart chronyd
sleep 5
run chronyc makestep
sleep 2
run hwclock --systohc
say "server date is now $(date '+%F %T')"
run "$GRID_HOME/bin/crsctl" start has
sleep 60
""" + as_user("ORA_USER", ORA_FUNCS + '"$CUR_HOME/bin/srvctl" start database -db "$DBU" || say "already started"\nsleep 20\n'
                                  'sq <<\'SQL\'\nselect instance_name, status, database_role, open_mode from v$instance, v$database;\nSQL', _ENV),
            confirm="The database and Grid on the standby will be stopped and the clock changed.")

    # ---- software
    add("s06_gi_prepare", "Grid patch: new OPatch and conflict analysis", "Software",
        "Unpacks the Grid RU, backs up the Grid home to the staging folder, replaces OPatch (old one is kept) "
        "and runs opatchauto -analyze. "
        "Nothing is patched yet. On failure read the opatchauto log named in the output.",
        PATCH_FUNCS + r"""
GRU="$STAGE_DIR/@@GRID_RU@@"; OPZ="$STAGE_DIR/opatch_zip"
ls "$GRU"/*.zip >/dev/null 2>&1 || die "Grid RU zip is not uploaded"
rm -rf "$STAGE_DIR/gi_ru"; mkdir -p "$STAGE_DIR/gi_ru"; chown "$GRID_USER" "$STAGE_DIR/gi_ru"
run runuser -u "$GRID_USER" -- unzip -q -o "$(ls "$GRU"/*.zip | head -1)" -d "$STAGE_DIR/gi_ru"
P=$(gi_ru_dir "$STAGE_DIR/gi_ru") || die "no Grid Release Update inside this zip; OPatch was not changed"
say "Grid Release Update: $P"
need_opatch "$(ls "$OPZ"/*.zip | head -1)"
backup_grid
if [ ! -d "$GRID_HOME/OPatch.before_oub" ]; then run mv "$GRID_HOME/OPatch" "$GRID_HOME/OPatch.before_oub"; else rm -rf "$GRID_HOME/OPatch"; fi
run unzip -q -o "$(ls "$OPZ"/*.zip | head -1)" -d "$GRID_HOME"
run chown -R "$GRID_USER:$(stat -c %G "$GRID_HOME/bin")" "$GRID_HOME/OPatch"
cd "$STAGE_DIR/gi_ru" || die "cannot enter $STAGE_DIR/gi_ru"  # opatchauto refuses to run from /root or /
run "$GRID_HOME/OPatch/opatchauto" apply "$P" -oh "$GRID_HOME" -analyze
""".replace("@@GRID_RU@@", "combo_zip" if p.files.get("combo_zip") else "gi_ru_zip"))

    add("s07_gi_apply", "Grid patch: apply the Release Update", "Software",
        "opatchauto stops Grid and the database, patches the Grid home and starts them again. Takes a long time. "
        "If it fails, read cfgtoollogs/opatchauto in the Grid home; 'opatchauto resume' continues after a fix.",
        PATCH_FUNCS + r"""
P=$(gi_ru_dir "$STAGE_DIR/gi_ru") || die "run the Grid prepare step first"
say "Grid Release Update: $P"
cd "$STAGE_DIR/gi_ru" || die "cannot enter $STAGE_DIR/gi_ru"  # opatchauto refuses to run from /root or /
run "$GRID_HOME/OPatch/opatchauto" apply "$P" -oh "$GRID_HOME"
run runuser -u "$GRID_USER" -- "$GRID_HOME/OPatch/opatch" lspatches -oh "$GRID_HOME"
run "$GRID_HOME/bin/crsctl" stat res -t
""", confirm="Grid Infrastructure and the database on this server will be stopped and restarted%s." % (": PRODUCTION DOWNTIME" if primary else ""))

    add("s08_db_home", "Install the 19c database software with the RU", "Software",
        "Software only, in a new home. No database is touched. The OS groups are copied from the 12.2 home. "
        "If prerequisites fail, read the installActions log; missing packages come from oracle-database-preinstall-19c, "
        "which also changes kernel settings, so compare sysctl and limits before installing it.",
        PATCH_FUNCS + r"""
[ -x "$NEW_HOME/bin/oracle" ] && grep -q "LOC=\"$NEW_HOME\"" "$(awk -F= '$1=="inventory_loc"{print $2}' /etc/oraInst.loc)/ContentsXML/inventory.xml" && { say "the 19c home is already installed"; runuser -u "$ORA_USER" -- "$NEW_HOME/OPatch/opatch" lspatches -oh "$NEW_HOME"; exit 0; }
INV=$(awk -F= '$1=="inventory_loc"{print $2}' /etc/oraInst.loc); INVG=$(awk -F= '$1=="inst_group"{print $2}' /etc/oraInst.loc)
grp() { sed -n "s/^#define SS_$1_GRP \"\\(.*\\)\".*/\\1/p" "$OLD_HOME/rdbms/lib/config.c"; }
DBA=$(grp DBA); OPER=$(grp OPER); BKP=$(grp BKP); DGD=$(grp DGD); KMT=$(grp KMT); RAC=$(grp RAC)
[ -n "$DBA" ] || die "cannot read the OS groups from $OLD_HOME/rdbms/lib/config.c"
OBASE=$(oracle_base) || die "cannot find ORACLE_BASE of the 12.2 home; nothing was changed"
say "ORACLE_BASE: $OBASE"
UNZIPPED=""; [ -f "$NEW_HOME/runInstaller" ] && UNZIPPED=1
[ -z "$UNZIPPED" ] && [ -e "$NEW_HOME/bin/oracle" ] && die "$NEW_HOME holds an unfinished installation; check it and remove it by hand"
run mkdir -p "$NEW_HOME"; run chown "$ORA_USER:$INVG" "$(dirname "$NEW_HOME")" "$NEW_HOME"
rm -rf "$STAGE_DIR/db_ru"; mkdir -p "$STAGE_DIR/db_ru"; chown "$ORA_USER" "$STAGE_DIR/db_ru"
if [ -n "$UNZIPPED" ]; then say "using the software already unzipped in $NEW_HOME"; run chown -R "$ORA_USER:$INVG" "$NEW_HOME"
else run runuser -u "$ORA_USER" -- unzip -q -o "$(ls "$STAGE_DIR"/db_zip/*.zip | head -1)" -d "$NEW_HOME"; fi
need_opatch "$(ls "$STAGE_DIR"/opatch_zip/*.zip | head -1)"
run rm -rf "$NEW_HOME/OPatch"
run runuser -u "$ORA_USER" -- unzip -q -o "$(ls "$STAGE_DIR"/opatch_zip/*.zip | head -1)" -d "$NEW_HOME"
run runuser -u "$ORA_USER" -- unzip -q -o "$(ls "$STAGE_DIR"/@@DB_RU@@/*.zip | head -1)" -d "$STAGE_DIR/db_ru"
if ! RU=$(one_patch "$STAGE_DIR/db_ru" 'Database Release Update'); then
  find "$STAGE_DIR/db_ru" -path '*/etc/config/inventory.xml' -exec grep -HiE 'patch_description|Release Update' {} + | head -20
  die "cannot pick the Database Release Update inside this zip; nothing was installed"
fi
ONEOFFS=""
for want in 'OCW Release Update' 'OJVM Release Update'; do
  if x=$(one_patch "$STAGE_DIR/db_ru" "$want"); then ONEOFFS+="${ONEOFFS:+,}$x"; else say "not in this zip (or not unique): $want"; fi
done
say "Database Release Update: $RU"; say "also applied: ${ONEOFFS:-nothing}"
# a repeated run: leave out what an earlier run already put into the home
PATCH_ARGS=(); MISSING=""
in_home "$NEW_HOME" "$RU" || PATCH_ARGS+=(-applyRU "$RU")
IFS=, read -ra ONE <<< "$ONEOFFS"
for x in "${ONE[@]}"; do in_home "$NEW_HOME" "$x" || MISSING+="${MISSING:+,}$x"; done
[ -z "$MISSING" ] || PATCH_ARGS+=(-applyOneOffs "$MISSING")
[ "${#PATCH_ARGS[@]}" -gt 0 ] || say "all patches are already in the home: running the installer only"
RSP="$STAGE_DIR/db_install.rsp"
cat > "$RSP" <<RSPEOF
oracle.install.responseFileVersion=/oracle/install/rspfmt_dbinstall_response_schema_v19.0.0
oracle.install.option=INSTALL_DB_SWONLY
UNIX_GROUP_NAME=$INVG
INVENTORY_LOCATION=$INV
ORACLE_HOME=$NEW_HOME
ORACLE_BASE=$OBASE
oracle.install.db.InstallEdition=EE
oracle.install.db.OSDBA_GROUP=$DBA
oracle.install.db.OSOPER_GROUP=$OPER
oracle.install.db.OSBACKUPDBA_GROUP=${BKP:-$DBA}
oracle.install.db.OSDGDBA_GROUP=${DGD:-$DBA}
oracle.install.db.OSKMDBA_GROUP=${KMT:-$DBA}
oracle.install.db.OSRACDBA_GROUP=${RAC:-$DBA}
RSPEOF
chown "$ORA_USER" "$RSP"; cat "$RSP"
rc=0
cd /tmp; runuser -u "$ORA_USER" -- env CV_ASSUME_DISTID=OEL7.6 "$NEW_HOME/runInstaller" -silent -waitforcompletion -responseFile "$RSP" ${PATCH_ARGS[@]+"${PATCH_ARGS[@]}"} || rc=$?
[ "$rc" = 0 ] || [ "$rc" = 6 ] || die "runInstaller ended with code $rc"
run "$NEW_HOME/root.sh"
run runuser -u "$ORA_USER" -- "$NEW_HOME/OPatch/opatch" lspatches -oh "$NEW_HOME"
""".replace("@@DB_RU@@", "combo_zip" if p.files.get("combo_zip") else "db_ru_zip"))

    cfg = _au_cfg(p)
    au_pre = _AU_PRE
    # ---- upgrade
    if redo:
        _redo_steps(add)
        _compatible_step(add, "redo")
        _remove_old_home(add, "redo")
        return steps
    if primary:
        _primary_before(add)
        (_dbua_steps(p, add) if p.method == "dbua" else _au_steps(p, add, au_pre, cfg))
        _timezone_step(add)
        _primary_after(add)
        _compatible_step(add, "primary")
        _remove_old_home(add, "primary")
        return steps
    add("s09_isolate", "Block database links on the standby", "Upgrade",
        "Lists all database links, then sets open_links=0 and job_queue_processes=0 and restarts the standby, so the "
        "test copy cannot reach production or run jobs. The old values are saved and put back at the end. Links are "
        "not dropped. UTL_HTTP, mail and external jobs are not blocked by this: check the job list in the output.",
        _ora(r"""
r=$(role); [ "$r" = "PHYSICAL STANDBY" ] || die "role is '$r', expected PHYSICAL STANDBY"
sq <<'SQL'
col owner for a20
col db_link for a45
col host for a70
select con_id, owner, db_link, host from cdb_db_links order by 1,2,3;
select con_id, owner, job_name from cdb_scheduler_jobs where enabled='TRUE' and owner not in ('SYS','SYSTEM','ORACLE_OCM') order by 1,2,3;
select con_id, job, schema_user, broken, substr(what,1,80) what from cdb_jobs order by 1,2;
SQL
""") + r"""
mkdir -p "$(dirname "$ORIG")"
if [ ! -f "$ORIG" ]; then
""" + "  vals=$(runuser -u \"$ORA_USER\" -- env ORACLE_HOME=\"$CUR_HOME\" ORACLE_SID=\"$SID\" \"$CUR_HOME/bin/sqlplus\" -L -s / as sysdba <<'SQL'\n" \
    "set pages 0 feedback off\nselect upper(name)||'_OLD='||value from v$parameter where name in ('open_links','open_links_per_instance','job_queue_processes');\nexit\nSQL\n)\n" + r"""
  printf '%s\n' "$vals" | grep -E '^[A-Z_]+_OLD=[0-9]+$' > "$ORIG"
  [ "$(wc -l < "$ORIG")" = 3 ] || { rm -f "$ORIG"; die "could not read the current parameter values"; }
fi
say "saved values:"; cat "$ORIG"
""" + _ora(r"""
sq <<'SQL'
alter system set open_links=0 scope=spfile;
alter system set open_links_per_instance=0 scope=spfile;
alter system set job_queue_processes=0 scope=both;
SQL
"$ORACLE_HOME/bin/srvctl" stop database -db "$DBU" || die "cannot stop the database"
"$ORACLE_HOME/bin/srvctl" start database -db "$DBU" || die "cannot start the database"
sq <<'SQL'
select name, value from v$parameter where name in ('open_links','open_links_per_instance','job_queue_processes');
SQL
"""), confirm="The standby will be restarted with database links and jobs switched off.")

    if p.standby_mode == "failover":
        _failover_step(p, add)
    else:
        add("s10_snapshot", "Convert to snapshot standby", "Upgrade",
            "DGMGRL CONVERT DATABASE TO SNAPSHOT STANDBY creates a guaranteed restore point and opens the database read "
            "write. Then redo shipping to this standby is stopped (if chosen) and all PDBs are opened. On failure read the "
            "broker log drc*.log and the alert log on the Logs page.",
        _ora(_dgmgrl(r"""
r=$(role)
if [ "$r" != "SNAPSHOT STANDBY" ]; then
  [ "$r" = "PHYSICAL STANDBY" ] || die "role is '$r'"
  [ "$(sqv "select value from v\$parameter where name='open_links';")" = 0 ] || die "run the database link step first"
  dg "convert database '$DBU' to snapshot standby;"
fi
[ "$(role)" = "SNAPSHOT STANDBY" ] || die "the database is not a snapshot standby; read the output above"
""" + ('dg "edit database \'$DBU\' set property LogShipping=\'OFF\';"\ndg "show database \'$DBU\' \'LogShipping\';"\n'
       if p.stop_shipping else "") + r"""
sq <<'SQL'
alter pluggable database all open;
select name, open_mode from v$pdbs;
select name, guarantee_flashback_database from v$restore_point;
SQL
[ "$(sqv "select count(*) from v\$restore_point where guarantee_flashback_database='YES';")" -ge 1 ] || die "NO guaranteed restore point: do not upgrade"
""")), needs_password=True, confirm="The standby stops applying redo and is opened read write.")

    if p.method == "dbua":
        _dbua_steps(p, add)
    else:
        _au_steps(p, add, au_pre, cfg)

    add("s11_invalid_primary", "Read the 12.2 invalid objects from the primary (if none were saved)", "Upgrade",
        "Only for a database that was upgraded before the application saved that list. Reads it from the primary, which is "
        "still on 12.2, through its TNS alias. It changes nothing on the primary.",
        _AU_PRE + _ora(pri.INVALID_FUNCS + pri.INVALID_FROM_PRIMARY.replace("@@PRIMARY@@", q(p.primary_hostname.lower()))),
        needs_password=True, repeatable=True)
    _timezone_step(add)
    if p.standby_mode == "failover":
        _compatible_step(add, "failover")
    _multimedia_step(add)
    add("s13_validate", "Validate the upgraded database", "Test",
        "Components, SQL patches and PDB state. All components should be VALID (or OPTION OFF). Then recompiles and lists only the objects that became invalid compared with the list saved on 12.2.",
        _AU_PRE + _ora(_VALIDATE + pri.INVALID_FUNCS + pri.INVALID_COMPARE), repeatable=True)

    add("s14_fra", "Watch FRA space during the test", "Test",
        "Flashback logs grow while the application is tested. If the FRA fills up, the database stops. Run often.",
        _ora(_FRA_WATCH), repeatable=True)

    add("s15_app_test", "Application test", "Test",
        "Point the test application to this server and the PDB, and test. Mark as done when the test is finished.\n"
        "Everything written during the test is discarded by the next steps.", kind="manual")

    if p.standby_mode == "failover":
        for st in steps:
            if st.id == "s14_fra":
                st.help = "Archived logs fill the FRA while the application is tested. If it fills up, the database stops."
            if st.id == "s15_app_test":
                st.help = "Point the test application to this server and the PDB, and test. Mark as done when finished."
        add("z70_jobs_back", "Put job_queue_processes back (optional)", "Finish up",
            "Only if the test needs database jobs. This copy holds the jobs of production: they start right away, and may "
            "send mail, call web services or run external programs. open_links stays 0.",
            _jobs_on_script("$ORIG"), confirm="The jobs of this COPY of production start running. Check the job list first.")
        _remove_old_home(add, "failover")
        return steps

    # ---- return
    add("s16_downgrade_crs", "Return: move the database back to the 12.2 home", "Return",
        "Stops the 19c database, moves the Oracle Restart registration and oratab back to the 12.2 home and mounts it "
        "there. This way back is NOT TESTED by this tool: follow the answer of your SR.",
        _ora(r"""
if pgrep -f "^ora_pmon_${SID}\$" >/dev/null && [ "$CUR_HOME" != "$OLD_HOME" ]; then
  r=$(role); [ "$r" = "SNAPSHOT STANDBY" ] || die "role is '$r', expected SNAPSHOT STANDBY"
fi
if [ "$CUR_HOME" = "$NEW_HOME" ]; then
  "$NEW_HOME/bin/srvctl" stop database -db "$DBU" || say "the database was not running"
  "$NEW_HOME/bin/srvctl" downgrade database -d "$DBU" -o "$OLD_HOME" -t 12.2.0.1 || die "srvctl downgrade failed"
fi
export ORACLE_HOME="$OLD_HOME" LD_LIBRARY_PATH="$OLD_HOME/lib"
"$OLD_HOME/bin/srvctl" config database -db "$DBU" | grep -q "^Spfile:.*$NEW_HOME" && "$OLD_HOME/bin/srvctl" modify database -db "$DBU" -spfile "$OLD_HOME/dbs/spfile$SID.ora"
"$OLD_HOME/bin/srvctl" config database -db "$DBU"
""") + r"""
cp -p /etc/oratab /etc/oratab.before_oub
sed -i "s|^$SID:$NEW_HOME:|$SID:$OLD_HOME:|" /etc/oratab; grep "^$SID:" /etc/oratab || say "no oratab line for $SID"
CUR_HOME=$OLD_HOME
""" + _ora('"$OLD_HOME/bin/srvctl" start database -db "$DBU" -startoption mount || die "cannot mount in the 12.2 home"\n'),
        confirm="All test data will be lost. The database leaves 19c.")

    add("s17_physical", "Return: convert back to physical standby", "Return",
        "DGMGRL flashes the database back to the restore point and makes it a physical standby again.",
        _ora(_dgmgrl(r"""
[ "$CUR_HOME" = "$OLD_HOME" ] || die "the database is not on the 12.2 home; run the previous step"
if [ "$(role)" != "PHYSICAL STANDBY" ]; then dg "convert database '$DBU' to physical standby;"; fi
[ "$(role)" = "PHYSICAL STANDBY" ] || die "not a physical standby yet; read the output above and the alert log"
""")), needs_password=True, confirm="The database is flashed back; everything since the conversion is discarded.")

    add("s18_resync", "Return: restore settings and resynchronise", "Return",
        "Restores open_links and job_queue_processes, turns redo shipping on and shows lag and gaps. The lag needs "
        "time to reach zero. If logs are missing on the primary, an RMAN incremental from SCN is needed.",
        r"""
[ -f "$ORIG" ] || die "the saved parameter values are missing ($ORIG); set them by hand"
. "$ORIG"
[ "$CUR_HOME" = "$OLD_HOME" ] || die "the database is not on the 12.2 home"
""" + as_user("ORA_USER", ORA_FUNCS + _dgmgrl(r"""
[ "$(role)" = "PHYSICAL STANDBY" ] || die "not a physical standby"
sq <<SQL
alter system set open_links=$OPEN_LINKS_OLD scope=spfile;
alter system set open_links_per_instance=$OPEN_LINKS_PER_INSTANCE_OLD scope=spfile;
alter system set job_queue_processes=$JOB_QUEUE_PROCESSES_OLD scope=both;
SQL
"$ORACLE_HOME/bin/srvctl" stop database -db "$DBU" || die "cannot stop"
"$ORACLE_HOME/bin/srvctl" start database -db "$DBU" || die "cannot start"
dg "edit database '$DBU' set property LogShipping='ON';"
sleep 60
dg "show configuration;" "show database '$DBU';"
sq <<'SQL'
select name, value from v$dataguard_stats where name in ('transport lag','apply lag');
select * from v$archive_gap;
SQL
"""), _ENV + ' OPEN_LINKS_OLD="$OPEN_LINKS_OLD" OPEN_LINKS_PER_INSTANCE_OLD="$OPEN_LINKS_PER_INSTANCE_OLD" JOB_QUEUE_PROCESSES_OLD="$JOB_QUEUE_PROCESSES_OLD"'),
        needs_password=True, confirm="The standby is restarted and joins Data Guard again.")

    return steps


def log_list_script(p: Project) -> str:
    """Newest server log files worth reading. Read only."""
    return r"""
OH_GRID=%s; NH=%s; OH=%s; AU=%s; SID=%s
INV=$(awk -F= '$1=="inventory_loc"{print $2}' /etc/oraInst.loc 2>/dev/null)
{ for u in "$OH" "$NH" "$OH_GRID"; do [ -x "$u/bin/orabase" ] && b=$(ORACLE_HOME=$u runuser -u "$(stat -c %%U "$u/bin/oracle" 2>/dev/null || echo root)" -- "$u/bin/orabase" 2>/dev/null) && [ -n "$b" ] && find "$b/diag/rdbms" -type f \( -name "alert_$SID.log" -o -name "drc$SID.log" \) 2>/dev/null; done
  find "$AU/logs" -type f \( -name '*.log' -o -name '*.html' \) -mtime -7 2>/dev/null
  ls "$AU"/*.log 2>/dev/null
  for u in "$OH" "$NH"; do [ -x "$u/bin/orabase" ] && b=$(ORACLE_HOME=$u runuser -u "$(stat -c %%U "$u/bin/oracle" 2>/dev/null || echo root)" -- "$u/bin/orabase" 2>/dev/null) && [ -n "$b" ] && find "$b/cfgtoollogs/dbua" -type f -name '*.log' -mtime -7 2>/dev/null; done
  find "$OH_GRID/cfgtoollogs/opatchauto" "$NH/cfgtoollogs" -type f -name '*.log' -mtime -7 2>/dev/null
  find "$INV/logs" -type f \( -name 'installActions*.log' -o -name '*.err' \) -mtime -7 2>/dev/null
} | sort -u | xargs -r ls -t 2>/dev/null | head -80
""" % (q(p.grid_home), q(p.new_home), q(p.old_home), q(p.au_dir), q(p.sid))


def log_read_script(path: str, errors_only: bool) -> str:
    if errors_only:
        return "grep -nE 'ORA-|TNS-|DGM-|RMAN-|OPATCH|SEVERE|ERROR|FAIL' %s | tail -n 400\n" % q(path)
    return "tail -n 800 %s\n" % q(path)
