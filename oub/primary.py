"""Scripts for the upgrade of the primary itself, and for the standbys that then follow it by redo apply.

The standbys are left on 12.2 with redo shipping deferred while the primary is upgraded, so they stay a second way
back. Each one is later moved to the 19c home and applies the redo of the upgrade.
"""
from __future__ import annotations

GRP = "BEFORE_UPGRADE_OUB"
BACKUP_DAYS = 7

# shell helpers for the parent (root) part: change the Oracle Restart registration even when oracle may not
REGISTRY_FUNCS = r"""
asu() { local u=$1 h=$2; shift 2; runuser -u "$u" -- env HOME="$(getent passwd "$u" | cut -d: -f6)" ORACLE_HOME="$h" ORACLE_SID="$SID" "$@" </dev/null 2>&1; }
conf() { asu "$ORA_USER" "$1" "$1/bin/srvctl" config database -db "$DB_UNIQUE_NAME" || true; }   # srvctl fails with PRCD-1229, the text is what counts
registered_at() { conf "$1" | grep -F "Oracle home: $1" >/dev/null; }
# $1 = home the registration must name afterwards, $2 = home of the srvctl to use, rest = srvctl arguments
register() {
  local want=$1 tool=$2; shift 2
  local res crs info acl owner before unsup u tried
  ok() { conf "$want" | grep -F "Oracle home: $want" >/dev/null; }
  say "srvctl $1 $2 as $ORA_USER"
  asu "$ORA_USER" "$tool" "$tool/bin/srvctl" "$@" || true
  ok && return 0
  say "trying with root"
  res="ora.$(printf '%s' "$DB_UNIQUE_NAME" | tr 'A-Z' 'a-z').db"
  crs="$GRID_HOME/bin/crsctl"
  info=$("$crs" stat res "$res" -p 2>&1) || true
  printf '%s\n' "$info" | grep -E '^(NAME|ACL|ORACLE_HOME|TYPE_VERSION|SPFILE|PWFILE|START_OPTIONS)=' || printf '%s\n' "$info"
  acl=$(printf '%s\n' "$info" | grep -m1 '^ACL=' || true); acl=${acl#ACL=}
  owner=$(printf '%s' "$acl" | sed -n 's/^owner:\([^:]*\):.*/\1/p')
  say "resource $res is owned by '${owner:-unknown}', database software by '$ORA_USER', Grid by '$GRID_USER'"
  tried=" $ORA_USER "
  for u in "$owner" "$GRID_USER"; do
    case "$tried" in *" $u "*) continue ;; esac
    [ -n "$u" ] && [ "$u" != root ] || continue
    tried="$tried$u "
    say "srvctl $1 $2 as $u"
    asu "$u" "$tool" "$tool/bin/srvctl" "$@" || true
    ok && return 0
  done
  before=$(printf '%s' "$acl" | tr ',' '\n' | grep -m1 "^user:$ORA_USER:" || true)
  say "giving $ORA_USER rights on $res for this one change (ACL before: $acl)"
  unsup=""
  if ! "$crs" setperm resource "$res" -u "user:$ORA_USER:rwx"; then
    say "WARN  crsctl refused: repeating with -unsupported"
    unsup=-unsupported
    "$crs" setperm resource "$res" -u "user:$ORA_USER:rwx" $unsup || say "WARN  the rights cannot be changed"
  fi
  asu "$ORA_USER" "$tool" "$tool/bin/srvctl" "$@" || true
  if [ -n "$before" ]; then "$crs" setperm resource "$res" -u "$before" $unsup || say "WARN  cannot restore the entry $before"
  else "$crs" setperm resource "$res" -x "user:$ORA_USER:rwx" $unsup || say "WARN  cannot remove the added entry user:$ORA_USER:rwx"; fi
  "$crs" stat res "$res" -p 2>/dev/null | grep '^ACL=' || true
  ok
}
oratab_home() {  # $1 = home
  grep -q "^$SID:$1:" /etc/oratab && return 0
  cp -p /etc/oratab /etc/oratab.before_oub || die "cannot save /etc/oratab"
  if grep -q "^$SID:" /etc/oratab; then sed -i "s|^$SID:[^:]*:|$SID:$1:|" /etc/oratab || die "cannot change /etc/oratab"
  else echo "$SID:$1:N" >> /etc/oratab; fi
  grep "^$SID:" /etc/oratab
}
"""

GATE = r"""
bad=0
check() { if [ "$1" = ok ]; then say "PASS  $2"; else say "FAIL  $2"; bad=1; fi; }
r=$(role); [ "$r" = PRIMARY ] && check ok "role is PRIMARY" || check no "role is '$r', expected PRIMARY"
m=$(sqv 'select open_mode from v$database;'); [ "$m" = "READ WRITE" ] && check ok "open mode is READ WRITE" || check no "open mode is '$m'"
c=$(sqv "select value from v\$parameter where name='compatible';")
case "$c" in 12.2*) check ok "compatible=$c (never change it: the way back needs it)" ;; *) check no "compatible=$c, expected 12.2.x" ;; esac
l=$(sqv 'select log_mode from v$database;'); [ "$l" = ARCHIVELOG ] && check ok "ARCHIVELOG" || check no "log mode is $l"
f=$(sqv 'select force_logging from v$database;'); [ "$f" = YES ] && check ok "force logging" || say "WARN  force logging is $f: nologging changes will be missing on the standbys"
fra_check warn
b=$(sqv "select to_char(max(end_time),'YYYY-MM-DD HH24:MI') from v\$rman_backup_job_details where input_type in ('DB FULL','DB INCR') and status like 'COMPLETED%' and end_time > sysdate - @@DAYS@@;")
[ -n "$b" ] && check ok "database backup finished $b" || check no "no completed RMAN database backup in the last @@DAYS@@ days (control file of this database)"
n=$(sqv 'select count(*) from v$recover_file;'); [ "$n" = 0 ] && check ok "no file needs recovery" || check no "$n files need recovery"
sq <<'SQL'
col dest_name for a22
col destination for a30
col error for a50
select dest_name, status, destination, gap_status, error from v$archive_dest_status where type <> 'LOCAL' and status <> 'INACTIVE';
SQL
n=$(sqv "select count(*) from v\$archive_dest_status where type <> 'LOCAL' and status not in ('INACTIVE','DEFERRED') and (error is not null or nvl(gap_status,'NO GAP') not in ('NO GAP'));")
[ "$n" = 0 ] && check ok "every standby destination is without error and gap" || check no "$n standby destinations have an error or a gap"
fs=$(sqv 'select fs_failover_status from v$database;'); [ "$fs" = DISABLED ] && check ok "fast-start failover is disabled" || check no "fast-start failover is $fs: disable it first"
d=$(dirname "$NEW_HOME"); while [ ! -d "$d" ]; do d=$(dirname "$d"); done
g=$(df -BG --output=avail "$d" | tail -1 | tr -dc 0-9); [ "$g" -ge 40 ] && check ok "${g} GB free for the 19c home and staging" || check no "only ${g} GB free under $d, 40 GB wanted"
[ "$bad" = 0 ] || die "one or more checks failed"
""".replace("@@DAYS@@", str(BACKUP_DAYS))

# ---- stop redo shipping (parent part is root: it owns the file with the old values)
DEFER_READ = r"""
[ "$(role)" = PRIMARY ] || die "not a primary"
printf 'set pages 0 feedback off\nselect upper(replace(name,%s,%s))||%s||lower(value) from v$parameter where name in (select %s||regexp_substr(name,%s) from v$parameter where regexp_like(name,%s) and upper(value) like %s);\nexit\n' \
  "'log_archive_dest_state_'" "'STATE_'" "'='" "'log_archive_dest_state_'" "'[0-9]+\$'" "'^log_archive_dest_[0-9]+\$'" "'%SERVICE=%'" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba
printf 'BROKER=%s\n' "$(sqv "select upper(value) from v\$parameter where name='dg_broker_start';")"
"""

DEFER = r"""
if [ "$(sqv "select upper(value) from v\$parameter where name='dg_broker_start';")" = TRUE ]; then
  fs=$(sqv 'select fs_failover_status from v$database;'); [ "$fs" = DISABLED ] || die "fast-start failover is $fs: disable it first; nothing was changed"
fi
say "sending the last redo to the standbys"
sq <<'SQL'
alter system archive log current;
SQL
sleep 20
sq <<'SQL'
col dest_name for a22
col error for a50
select dest_name, status, gap_status, archived_seq#, applied_seq#, error from v$archive_dest_status where type <> 'LOCAL' and status <> 'INACTIVE';
SQL
n=$(sqv "select count(*) from v\$archive_dest_status where type <> 'LOCAL' and status not in ('INACTIVE','DEFERRED') and (error is not null or nvl(gap_status,'NO GAP') <> 'NO GAP');")
[ "$n" = 0 ] || die "$n standby destinations have an error or a gap: fix that first; nothing was changed"
if [ "$(sqv "select upper(value) from v\$parameter where name='dg_broker_start';")" = TRUE ]; then
  "$ORACLE_HOME/bin/dgmgrl" -silent / "disable configuration" 2>&1 || say "WARN  disable configuration failed (is there a configuration?)"
  sq <<'SQL'
alter system set dg_broker_start=false scope=both;
SQL
fi
for d in $(remote_dests); do
  printf 'alter system set log_archive_dest_state_%s=defer scope=both;\nexit\n' "${d##*_}" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba
  s=$(sqv "select lower(value) from v\$parameter where name='log_archive_dest_state_${d##*_}';")
  [ "$s" = defer ] || die "$d is not deferred (state $s)"
  say "PASS  $d deferred"
done
[ -n "$(remote_dests)" ] || say "no standby destination on this database"
"""

CREATE_GRP = r"""
[ "$(role)" = PRIMARY ] || die "not a primary"
[ "$(sqv 'select version from v$instance;' | cut -d. -f1)" = 12 ] || die "the database is not on 12.2 any more: a restore point made now is no way back"
fra_check stop
if [ "$(sqv "select count(*) from v\$restore_point where name='@@GRP@@' and guarantee_flashback_database='YES';")" = 0 ]; then
  sq <<'SQL' || die "cannot create the restore point"
create restore point @@GRP@@ guarantee flashback database;
SQL
fi
sq <<'SQL'
col name for a30
select name, scn, time, guarantee_flashback_database from v$restore_point;
SQL
""".replace("@@GRP@@", GRP)

HAS_GRP = ('[ "$(sqv "select count(*) from v\\$restore_point where name=\'%s\' and guarantee_flashback_database=\'YES\';")" = 1 ] '
           '|| die "no guaranteed restore point %s: refusing to upgrade"' % (GRP, GRP))

READY = ('[ "$(role)" = PRIMARY ] || die "not a primary"\n'
         'for d in $(remote_dests); do s=$(sqv "select lower(value) from v\\$parameter where name=\'log_archive_dest_state_${d##*_}\';"); '
         '[ "$s" = defer ] || die "$d still ships redo: run the step that stops redo shipping first"; done')

# ---- broker files that live inside the old home have to move with it
MOVE_BROKER_FILES = r"""
move_broker_files() {
  local n v f
  for n in 1 2; do
    v=$(sqv "select value from v\$parameter where name='dg_broker_config_file$n';")
    case "$v" in
      "$OLD_HOME"/*) f="$NEW_HOME/dbs/${v##*/}"; [ -f "$v" ] && [ ! -f "$f" ] && cp -p "$v" "$f"
        printf "alter system set dg_broker_config_file%s='%s' scope=both;\nexit\n" "$n" "$f" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba ;;
      "$NEW_HOME"/*) f="$OLD_HOME/dbs/${v##*/}"; [ ! -f "$v" ] && [ -f "$f" ] && cp -p "$f" "$v" ;;
    esac
  done
}
"""

ENABLE = MOVE_BROKER_FILES + r"""
[ "$(role)" = PRIMARY ] || die "not a primary"
case "$(sqv 'select version from v$instance;')" in 19.*) move_broker_files ;; *) say "the database is on 12.2: putting the old settings back" ;; esac
for kv in $DG_SAVED; do
  case "$kv" in STATE_*=*)
    n=${kv%%=*}; n=${n#STATE_}
    printf 'alter system set log_archive_dest_state_%s=%s scope=both;\nexit\n' "$n" "${kv#*=}" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba
    say "log_archive_dest_state_$n=${kv#*=}" ;;
  esac
done
case "$DG_SAVED" in *BROKER=TRUE*)
  sq <<'SQL'
alter system set dg_broker_start=true scope=both;
SQL
  sleep 40
  "$ORACLE_HOME/bin/dgmgrl" -silent / "enable configuration" 2>&1 || say "WARN  enable configuration failed: read the message above" ;;
esac
sq <<'SQL'
alter system archive log current;
SQL
sleep 60
sq <<'SQL'
col dest_name for a22
col error for a60
select dest_name, status, gap_status, archived_seq#, applied_seq#, error from v$archive_dest_status where type <> 'LOCAL' and status <> 'INACTIVE';
SQL
case "$DG_SAVED" in *BROKER=TRUE*) "$ORACLE_HOME/bin/dgmgrl" -silent / "show configuration" 2>&1 || true ;; esac
n=$(sqv "select count(*) from v\$archive_dest_status where type <> 'LOCAL' and status not in ('INACTIVE','DEFERRED') and error is not null;")
[ "$n" = 0 ] || die "$n standby destinations report an error: read it above"
"""

# ---- way back on the primary
BACK_CHECK = r"""
[ "$(sqv "select count(*) from v\$restore_point where name='@@GRP@@' and guarantee_flashback_database='YES';")" = 1 ] || die "restore point @@GRP@@ does not exist: nothing was changed"
c=$(sqv "select value from v\$parameter where name='compatible';")
case "$c" in 12.2*) : ;; *) die "compatible=$c: flashback to 12.2 is not possible; nothing was changed" ;; esac
""".replace("@@GRP@@", GRP)

FLASHBACK = r"""
export ORACLE_HOME="$OLD_HOME" LD_LIBRARY_PATH="$OLD_HOME/lib" PATH="$OLD_HOME/bin:$PATH"
printf 'shutdown immediate\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba || true
sq <<'SQL' || die "flashback failed: the database stays mounted; read the error above and do not open it"
startup mount
flashback database to restore point @@GRP@@;
alter database open resetlogs;
alter pluggable database all open;
SQL
sq <<'SQL'
select version from v$instance;
select name, open_mode from v$pdbs;
select comp_id, version, status from dba_registry order by 1;
SQL
[ "$(sqv 'select version from v$instance;' | cut -d. -f1)" = 12 ] || die "the database did not come back on 12.2"
""".replace("@@GRP@@", GRP)

DROP_GRP = r"""
case "$(sqv 'select version from v$instance;')" in 19.*) : ;; *) die "the database is not on 19c" ;; esac
[ "$(sqv "select count(*) from v\$restore_point where name='@@GRP@@';")" = 0 ] && { say "the restore point is already gone"; exit 0; }
sq <<'SQL'
drop restore point @@GRP@@;
select name, guarantee_flashback_database from v$restore_point;
SQL
""".replace("@@GRP@@", GRP)

# ---- a standby that follows the upgraded primary
SWITCH_PREPARE = r"""
r=$(role); [ "$r" = "PHYSICAL STANDBY" ] || die "role is '$r', expected PHYSICAL STANDBY"
sq <<'SQL' || say "managed recovery was not running"
alter database recover managed standby database cancel;
SQL
sq <<'SQL'
alter system set dg_broker_start=false scope=both;
SQL
for f in "orapw$SID" "spfile$SID.ora" "init$SID.ora" "dr1$DBU.dat" "dr2$DBU.dat"; do
  [ -f "$OLD_HOME/dbs/$f" ] && [ ! -f "$NEW_HOME/dbs/$f" ] && { cp -p "$OLD_HOME/dbs/$f" "$NEW_HOME/dbs/$f" || die "cannot copy $f"; say "copied dbs/$f"; }
done
mkdir -p "$NEW_HOME/network/admin"
for f in tnsnames.ora sqlnet.ora; do
  [ -f "$OLD_HOME/network/admin/$f" ] && [ ! -f "$NEW_HOME/network/admin/$f" ] && { cp -p "$OLD_HOME/network/admin/$f" "$NEW_HOME/network/admin/$f" || die "cannot copy $f"; say "copied network/admin/$f"; }
done
sed -i "s|$OLD_HOME/dbs|$NEW_HOME/dbs|g" "$NEW_HOME/dbs/init$SID.ora" 2>/dev/null || true
printf 'shutdown immediate\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba || die "cannot stop the database"
"""

SWITCH_START = r"""
export ORACLE_HOME="$NEW_HOME" LD_LIBRARY_PATH="$NEW_HOME/lib" PATH="$NEW_HOME/bin:$PATH"
"$ORACLE_HOME/bin/srvctl" start database -db "$DBU" -startoption mount || { say "WARN  srvctl cannot start it: starting with sqlplus"; printf 'startup mount\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba; }
""" + MOVE_BROKER_FILES + r"""
move_broker_files
# the broker was stopped to move its files: start it again where this standby has a broker file
b=$(sqv "select value from v\$parameter where name='dg_broker_config_file1';")
case "$b" in +*) have=1 ;; *) if [ -f "$b" ]; then have=1; else have=""; fi ;; esac
[ -z "$have" ] || printf 'alter system set dg_broker_start=true scope=both;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba
printf 'alter database recover managed standby database cancel;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba >/dev/null 2>&1 || true
sq <<'SQL' || die "cannot start redo apply"
alter database recover managed standby database disconnect from session;
SQL
sleep 20
sq <<'SQL'
select instance_name, version, status from v$instance;
select process, status, thread#, sequence# from v$managed_standby where process like 'MRP%';
SQL
[ "$(sqv "select count(*) from v\$managed_standby where process like 'MRP%';")" -ge 1 ] || die "redo apply is not running: read the alert log"
"""

STANDBY_LAG = r"""
sq <<'SQL'
select name, value from v$dataguard_stats where name in ('transport lag','apply lag');
select process, status, thread#, sequence# from v$managed_standby where process like 'MRP%' or process like 'RFS%';
select * from v$archive_gap;
select con_id, name, open_mode from v$containers order by 1;
SQL
"""
