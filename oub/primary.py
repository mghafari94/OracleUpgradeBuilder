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
REG=/var/lib/oub/$NAME/registration.env
# keep what the registration says, so it can be made again; $1 = home whose srvctl can read it
reg_save() {
  local c kv pairs
  c=$(asu "$ORA_USER" "$1" "$1/bin/srvctl" config database -db "$DB_UNIQUE_NAME") || true
  printf '%s\n' "$c" | grep 'Oracle home:' >/dev/null || return 1
  say "----- registration before the change -----"; printf '%s\n' "$c"
  pairs=$(asu "$ORA_USER" "$1" "$1/bin/srvctl" config service -db "$DB_UNIQUE_NAME") || true
  case "$pairs" in *"Service name:"*) printf '%s\n' "$pairs" ;; esac
  pairs=$(printf '%s\n' "$pairs" | awk -F': *' '$1=="Service name"{if(n!="")print n"|"p; n=$2; p=""} $1=="Pluggable database name"{p=$2} END{if(n!="")print n"|"p}')
  mkdir -p "$(dirname "$REG")"
  { for kv in "DBNAME=Database name" "INSTANCE=Database instance" "DOMAIN=Domain" "SPFILE=Spfile" "PWFILE=Password file" \
              "START=Start options" "STOP=Stop options" "ROLE=Database role" "POLICY=Management policy" "GROUPS=Disk Groups"; do
      printf 'REG_%s=%q\n' "${kv%%=*}" "$(printf '%s\n' "$c" | sed -n "s/^${kv#*=}: *//p" | head -1)"
    done
    printf 'REG_SERVICES=%q\n' "$pairs"; } > "$REG"
}
reg_add() {  # $1 = home to register the database with
  local kv n pdb f
  . "$REG" || return 1
  local a=(add database -db "$DB_UNIQUE_NAME" -oraclehome "$1")
  for kv in "-dbname=$REG_DBNAME" "-instance=$REG_INSTANCE" "-domain=$REG_DOMAIN" "-startoption=$REG_START" "-stopoption=$REG_STOP" \
            "-role=$REG_ROLE" "-policy=$REG_POLICY" "-diskgroup=$REG_GROUPS"; do
    [ -z "${kv#*=}" ] || a+=("${kv%%=*}" "${kv#*=}")
  done
  # a file inside a database home is left to the default of the new home; one in ASM or elsewhere keeps its path
  for kv in "-spfile=$REG_SPFILE" "-pwfile=$REG_PWFILE"; do
    f=${kv#*=}; case "$f" in ""|"$OLD_HOME"/*|"$NEW_HOME"/*) ;; *) a+=("${kv%%=*}" "$f") ;; esac
  done
  say "srvctl ${a[*]}"
  asu "$ORA_USER" "$1" "$1/bin/srvctl" "${a[@]}" || return 1
  printf '%s\n' "$REG_SERVICES" | while IFS='|' read -r n pdb; do
    [ -n "$n" ] || continue
    if [ -n "$pdb" ]; then asu "$ORA_USER" "$1" "$1/bin/srvctl" add service -db "$DB_UNIQUE_NAME" -service "$n" -pdb "$pdb"
    else asu "$ORA_USER" "$1" "$1/bin/srvctl" add service -db "$DB_UNIQUE_NAME" -service "$n"; fi \
      && say "WARN  service $n added again with its name and PDB only: compare its other settings with the list above" \
      || say "WARN  service $n was not added again: add it by hand"
  done
  return 0
}
# $1 = home the registration must name afterwards, $2 = home of the srvctl to use, rest = srvctl arguments
register() {
  local want=$1 tool=$2; shift 2
  local from res crs f
  if [ "$want" = "$NEW_HOME" ]; then from=$OLD_HOME; else from=$NEW_HOME; fi
  ok() { conf "$want" | grep -F "Oracle home: $want" >/dev/null; }
  say "srvctl $1 $2 as $ORA_USER"
  asu "$ORA_USER" "$tool" "$tool/bin/srvctl" "$@" || true
  ok && return 0
  say "===== the registration cannot be changed in place: removing it and adding it again ====="
  res="ora.$(printf '%s' "$DB_UNIQUE_NAME" | tr 'A-Z' 'a-z').db"
  crs="$GRID_HOME/bin/crsctl"
  "$crs" stat res "$res" -p 2>&1 | grep -E '^(NAME|ACL)=' || true
  for f in "orapw$SID"; do
    [ -f "$from/dbs/$f" ] && [ ! -f "$want/dbs/$f" ] && { cp -p "$from/dbs/$f" "$want/dbs/$f" || return 1; say "copied dbs/$f"; }
  done
  if reg_save "$from"; then
    asu "$ORA_USER" "$from" "$from/bin/srvctl" remove database -db "$DB_UNIQUE_NAME" -noprompt -force || true
    if "$crs" stat res "$res" -p 2>/dev/null | grep '^NAME=' >/dev/null; then
      say "WARN  srvctl did not remove it: removing the resource $res with root (the database keeps running)"
      "$crs" delete resource "$res" -f -unsupported || true
    fi
    if "$crs" stat res "$res" -p 2>/dev/null | grep '^NAME=' >/dev/null; then say "WARN  the old registration could not be removed; nothing was changed"; return 1; fi
  elif [ ! -f "$REG" ]; then
    say "WARN  cannot read the registration and no saved copy exists"; return 1
  fi
  reg_add "$want" || true
  ok && return 0
  say "WARN  adding it with $want failed: putting the previous registration back"
  reg_add "$from" || say "WARN  the previous registration could not be added either; its settings are in $REG"
  return 1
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

# ---- remove the old home. Every check runs first; anything that still points into it stops the step.
REMOVE_CHECK_DB = r"""
[ "$(sqv 'select version from v$instance;' | cut -d. -f1)" = 19 ] || die "the database is not on 19c: nothing was removed"
n=$(sqv "select count(*) from v\$restore_point where guarantee_flashback_database='YES';")
[ "$n" = 0 ] || die "$n guaranteed restore point(s) still exist: the way back needs the old home. Drop them first; nothing was removed"
used=$(printf "set pages 0 feedback off lines 600 trimspool on\n
select 'parameter '||name||' = '||value from v\$parameter where instr(value,'%s/')>0;
select 'data file '||name from v\$datafile where instr(name,'%s/')>0;
select 'temp file '||name from v\$tempfile where instr(name,'%s/')>0;
select 'redo log '||member from v\$logfile where instr(member,'%s/')>0;
select 'control file '||name from v\$controlfile where instr(name,'%s/')>0;
select 'change tracking file '||filename from v\$block_change_tracking where instr(filename,'%s/')>0;
select 'wallet '||wrl_parameter from v\$encryption_wallet where instr(wrl_parameter,'%s/')>0 and status <> 'NOT_AVAILABLE';
exit\n" "$OLD_HOME" "$OLD_HOME" "$OLD_HOME" "$OLD_HOME" "$OLD_HOME" "$OLD_HOME" "$OLD_HOME" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba) || die "cannot check the database: nothing was removed"
used=$(printf '%s\n' "$used" | sed '/^[[:space:]]*$/d')
[ -z "$used" ] || { printf '%s\n' "$used"; die "the database still uses files inside $OLD_HOME (listed above): nothing was removed"; }
say "PASS  the database uses nothing inside the old home"
if [ "$(sqv 'select open_mode from v$database;')" = "READ WRITE" ]; then
  d=$(printf "set pages 0 feedback off lines 600\nselect distinct directory_name||' -> '||directory_path from cdb_directories where instr(directory_path,'%s/')>0;\nexit\n" "$OLD_HOME" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | sed '/^[[:space:]]*$/d')
  [ -z "$d" ] || { say "WARN  directory objects still point into the old home (change them if the application uses one):"; printf '%s\n' "$d"; }
fi
"""

REMOVE_CHECK_ROLE = {
    "primary": r"""
[ "$(role)" = PRIMARY ] || die "not a primary"
for d in $(remote_dests); do s=$(sqv "select lower(value) from v\$parameter where name='log_archive_dest_state_${d##*_}';"); [ "$s" != defer ] || die "$d is still deferred: finish the standbys first; nothing was removed"; done
""",
    "failover": '\n[ "$(role)" = PRIMARY ] || die "not the independent database"\n',
    "redo": '\n[ "$(role)" = "PHYSICAL STANDBY" ] || die "not a physical standby"\n',
}

REMOVE_HOME = r"""
for h in "$OLD_HOME" "$NEW_HOME" "$GRID_HOME"; do case "$h" in /*/*/*) ;; *) die "unexpected home path '$h': nothing was removed" ;; esac; done
case "$NEW_HOME/" in "$OLD_HOME"/*) die "the 19c home is inside the 12.2 home: nothing was removed" ;; esac
case "$GRID_HOME/" in "$OLD_HOME"/*) die "the Grid home is inside the 12.2 home: nothing was removed" ;; esac
case "$OLD_HOME/" in "$NEW_HOME"/*|"$GRID_HOME"/*) die "the 12.2 home is inside another home: nothing was removed" ;; esac
[ ! -L "$OLD_HOME" ] || die "$OLD_HOME is a link: nothing was removed"
[ -f "$OLD_HOME/bin/oracle" ] || die "$OLD_HOME does not look like a database home: nothing was removed"

bad=0
p=$(for e in /proc/[0-9]*/exe; do x=$(readlink "$e" 2>/dev/null) || continue; case "$x" in "$OLD_HOME"/*) i=${e%/exe}; printf '%s %s\n' "${i#/proc/}" "$x" ;; esac; done)
[ -z "$p" ] || { say "FAIL  programs are running from the old home:"; printf '%s\n' "$p"; bad=1; }
o=$(awk -F: -v h="$OLD_HOME" '!/^[[:space:]]*#/ && NF>1 {split($2,a,/[ \t]/); if (a[1]==h) print}' /etc/oratab)
[ -z "$o" ] || { say "FAIL  /etc/oratab still names the old home:"; printf '%s\n' "$o"; bad=1; }
r=$("$GRID_HOME/bin/crsctl" stat res -p 2>&1) || { say "FAIL  cannot read the Oracle Restart resources"; bad=1; }
r=$(printf '%s\n' "$r" | awk -v h="$OLD_HOME" '/^NAME=/{n=substr($0,6)} index($0,h"/") || index($0"/",h"/") {print n": "$0}')
[ -z "$r" ] || { say "FAIL  Oracle Restart resources still use the old home:"; printf '%s\n' "$r"; bad=1; }
f=$(grep -sHF "$OLD_HOME" "$NEW_HOME"/network/admin/*.ora "$NEW_HOME"/dbs/*.ora "$GRID_HOME"/network/admin/*.ora | grep -v ':[[:space:]]*#')
[ -z "$f" ] || { say "FAIL  configuration files still point into the old home:"; printf '%s\n' "$f"; bad=1; }
[ "$bad" = 0 ] || die "the old home is still in use: nothing was removed"
say "PASS  nothing on this server runs from or points to the old home"

# a copy first, so that the home can be put back by hand
BK="$STAGE_DIR/old_home_$(date +%Y%m%d_%H%M%S).tar.gz"
need=$(du -sk "$OLD_HOME" | cut -f1); mkdir -p "$STAGE_DIR"; free=$(df -Pk "$STAGE_DIR" | awk 'NR==2{print $4}')
[ "$free" -gt "$need" ] || die "not enough room in $STAGE_DIR for a copy of the old home ($((need / 1048576)) GB): nothing was removed"
say "saving a copy to $BK ($((need / 1048576)) GB before compression)"
tar -czf "$BK" -C "$(dirname "$OLD_HOME")" "$(basename "$OLD_HOME")" || die "cannot save the copy: nothing was removed"
chmod 600 "$BK"

# shell profiles and cron jobs of the owner move to the new home
H_DIR=$(getent passwd "$ORA_USER" | cut -d: -f6)
for f in "$H_DIR/.bash_profile" "$H_DIR/.bashrc" "$H_DIR/.profile"; do
  [ -f "$f" ] && grep -qF "$OLD_HOME" "$f" || continue
  cp -p "$f" "$f.before_oub" || die "cannot save $f"
  sed -i "s|$OLD_HOME|$NEW_HOME|g" "$f"; say "changed $f (old copy: $f.before_oub)"
done
cr=$(crontab -l -u "$ORA_USER" 2>/dev/null) || cr=""
case "$cr" in *"$OLD_HOME"*)
  printf '%s\n' "$cr" > "$STAGE_DIR/crontab_$ORA_USER.before_oub" || die "cannot save the crontab"
  printf '%s\n' "$cr" | sed "s|$OLD_HOME|$NEW_HOME|g" | crontab -u "$ORA_USER" - || die "cannot change the crontab"
  say "changed the crontab of $ORA_USER (old copy: $STAGE_DIR/crontab_$ORA_USER.before_oub)" ;;
esac
s=$(grep -rlF "$OLD_HOME" "$H_DIR" /etc/profile.d --include='*.sh' --include='*.env' --include='*.rman' 2>/dev/null | head -20)
[ -z "$s" ] || { say "WARN  these scripts still name the old home, change them yourself:"; printf '%s\n' "$s"; }

runuser -u "$ORA_USER" -- "$OLD_HOME/oui/bin/runInstaller" -silent -detachHome ORACLE_HOME="$OLD_HOME" || die "cannot remove the home from the Oracle inventory: nothing was deleted (copy: $BK)"
mkdir -p "/var/lib/oub/$NAME" && printf '%s\n' "$OLD_HOME" > "/var/lib/oub/$NAME/old_home_removed"
rm -rf -- "$OLD_HOME" || die "could not delete all of $OLD_HOME"
say "PASS  $OLD_HOME is removed. Copy kept in $BK: delete it when you are sure"
"""

# ---- time zone file of CDB$ROOT and of every PDB. PDB$SEED cannot be changed (Oracle documentation).
TIMEZONE = r"""
[ "$(sqv 'select version from v$instance;' | cut -d. -f1)" = 19 ] || die "the database is not on 19c"
[ "$(sqv 'select open_mode from v$database;')" = "READ WRITE" ] || die "the database is not open read write (a standby gets the change through redo)"
latest=$(sqv 'select dbms_dst.get_latest_timezone_version from dual;')
case "$latest" in ""|*[!0-9]*) die "cannot read the newest time zone version of the 19c home: $latest" ;; esac
tzv() { sqv "alter session set container=\"$1\";
select version from v\$timezone_file;"; }
tzs() { sqv "alter session set container=\"$1\";
select property_value from database_properties where property_name='DST_UPGRADE_STATE';"; }
pdbs() { printf "set pages 0 feedback off\nselect name from v\$containers where name not in ('CDB\$ROOT','PDB\$SEED') order by con_id;\nexit\n" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | sed 's/[[:space:]]*$//' | grep -v '^$' || true; }
open_all() { printf 'alter pluggable database all open;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba >/dev/null; }
upgrade_one() {
  local c=$1 v
  v=$(tzv "$c")
  if [ "$v" = "$latest" ] && [ "$(tzs "$c")" = NONE ]; then say "PASS  $c is already on time zone version $latest"; return 0; fi
  say "===== $c: time zone version $v -> $latest (the container is restarted) ====="
  "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba <<SQL
whenever oserror exit failure
set serveroutput on
alter session set container="$c";
@?/rdbms/admin/utltz_upg_check.sql
@?/rdbms/admin/utltz_upg_apply.sql
exit
SQL
  [ "$c" != 'CDB$ROOT' ] || open_all
  v=$(tzv "$c")
  [ "$v" = "$latest" ] && [ "$(tzs "$c")" = NONE ] || die "$c: version is $v and DST_UPGRADE_STATE is $(tzs "$c") (wanted $latest and NONE): read the errors above. Check that the database is not left in upgrade mode"
  say "PASS  $c is on time zone version $latest"
}
say "newest time zone version in the 19c home: $latest"
open_all
upgrade_one 'CDB$ROOT'
list=$(pdbs)
for c in $list; do upgrade_one "$c"; done
open_all
printf 'set lines 120\nselect name, open_mode, restricted from v$pdbs;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba
say "NOTE  PDB\$SEED keeps its old version: a PDB created later from the seed needs this step again"
"""

# ---- compatible=19: one value for the whole container database, and no way back after it
COMPAT_STANDBYS = r"""
for d in $(remote_dests); do
  n=${d##*_}
  s=$(sqv "select lower(value) from v\$parameter where name='log_archive_dest_state_$n';")
  [ "$s" != defer ] || die "$d is deferred: finish the standbys first; nothing was changed"
  svc=$(sqv "select destination from v\$archive_dest where dest_id=$n;")
  v=$({ printf 'connect sys/"%s"@%s as sysdba\nset pages 0 feedback off heading off\n' "$OUB_SYS_PW" "$svc"
        printf "select value from v\$parameter where name='compatible';\nexit\n"; } | "$ORACLE_HOME/bin/sqlplus" -L -s /nolog | sed 's/[[:space:]]//g' | grep -v '^$' | tail -1)
  case "$v" in 19.*) say "PASS  standby $svc has compatible=$v" ;; *) die "standby '$svc': compatible is not 19 or cannot be read ($v). Set it on every standby first; nothing was changed" ;; esac
done
"""

COMPATIBLE = r"""
[ "$(sqv 'select version from v$instance;' | cut -d. -f1)" = 19 ] || die "the database is not on 19c"
r=$(role); c=$(sqv "select value from v\$parameter where name='compatible';")
say "role=$r compatible=$c"
one() { printf 'set feedback off\n%s\nexit\n' "$1" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba; }
case "$c" in
  19.*) say "compatible is already $c" ;;
  *)
    [ -n "$(sqv "select value from v\$parameter where name='spfile';")" ] || die "the database runs without an spfile: run the Finish step first; nothing was changed"
    @@STANDBYS@@
    [ "$r" = "PHYSICAL STANDBY" ] && { one 'alter database recover managed standby database cancel;' >/dev/null || true; }
    for g in $(printf "set pages 0 feedback off\nselect name from v\$restore_point where guarantee_flashback_database='YES';\nexit\n" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | grep -v '^$' || true); do
      say "dropping the guaranteed restore point $g (it cannot be used after this change)"
      printf 'drop restore point %s;\n' "$g" | sq || die "cannot drop $g; compatible is not changed"
    done
    sq <<'SQL' || die "cannot set compatible"
alter system set compatible='19.0.0' scope=spfile sid='*';
SQL
    one 'shutdown immediate' || die "cannot stop the database"
    if [ "$r" = "PHYSICAL STANDBY" ]; then
      one 'startup mount' || die "cannot start the database: read the error above"
      one 'alter database recover managed standby database disconnect from session;'
    else
      one 'startup' || die "cannot start the database: read the error above"
    fi ;;
esac
[ "$r" = "PHYSICAL STANDBY" ] || one 'alter pluggable database all open;' >/dev/null || true
for n in $(printf "set pages 0 feedback off\nselect name from v\$containers where open_mode <> 'MOUNTED' or con_id=1 order by con_id;\nexit\n" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | grep -v '^$'); do
  v=$(sqv "alter session set container=\"$n\";
select value from v\$parameter where name='compatible';")
  case "$v" in 19.*) say "PASS  $n compatible=$v" ;; *) die "$n: compatible=$v" ;; esac
done
o=$(sqv "select value from v\$parameter where name='optimizer_features_enable';")
case "$o" in 19.*) say "PASS  optimizer_features_enable=$o" ;; *) say "WARN  optimizer_features_enable=$o: the optimizer still behaves like that release. Set it to the 19c value before an application test if you want 19c plans" ;; esac
"""

# ---- invalid objects: the list taken on 12.2 before the upgrade is compared with the list afterwards
INVALID_FUNCS = r"""
INV="$AU_DIR/oub_$NAME"
inv_sql() { { printf 'whenever sqlerror exit failure\nset pages 0 lines 500 feedback off heading off trimspool on define off\n'; cat; printf '\nexit\n'; }; }
INV_Q="select c.name||'|'||o.owner||'|'||o.object_type||'|'||o.object_name from cdb_objects o join v\$containers c on c.con_id=o.con_id where o.status='INVALID';"
inv_list() { printf '%s\n' "$INV_Q" | inv_sql | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba > "$1.tmp" || { cat "$1.tmp"; rm -f "$1.tmp"; return 1; }
  grep -v '^[[:space:]]*$' "$1.tmp" | sed 's/[[:space:]]*$//' | LC_ALL=C sort > "$1"; rm -f "$1.tmp"; }
closed_pdbs() { sqv "select listagg(name,',') within group (order by name) from v\$pdbs where open_mode='MOUNTED';" || true; }
save_invalid() {  # only while the database is still on 12.2: afterwards the saved list is kept as it is
  [ "$(sqv 'select version from v$instance;' | cut -d. -f1)" = 12 ] || return 0
  case "$(sqv 'select open_mode from v$database;')" in "READ WRITE"|"READ ONLY"*) ;; *) say "WARN  the database is not open: the list of invalid objects was not saved"; return 0 ;; esac
  mkdir -p "$INV" && inv_list "$INV/invalid_before.txt" || { say "WARN  the list of invalid objects could not be saved"; return 0; }
  say "saved $(wc -l < "$INV/invalid_before.txt") invalid object(s) of 12.2 to $INV/invalid_before.txt"
  m=$(closed_pdbs); [ -z "$m" ] || say "WARN  closed PDBs are not in that list: $m"
}
"""

# the saved list from the primary, which is still on 12.2 (for a database that was upgraded without one)
INVALID_FROM_PRIMARY = r"""
[ -n "$OUB_SYS_PW" ] || die "enter the SYS password"
alias=@@PRIMARY@@
on_primary() { { printf 'connect sys/"%s"@%s as sysdba\n' "$OUB_SYS_PW" "$alias"; cat; } | "$ORACLE_HOME/bin/sqlplus" -L -s /nolog; }
who=$(printf "select 'ID='||d.name||','||d.database_role||','||i.version from v\$database d, v\$instance i;\n" | inv_sql | on_primary) || true
line=$(printf '%s\n' "$who" | grep '^ID=' | tail -1)
[ -n "$line" ] || { printf '%s\n' "$who"; die "cannot connect to '$alias' (a tnsnames alias of the primary is needed in $ORACLE_HOME/network/admin)"; }
IFS=, read -r name rl ver <<<"${line#ID=}"
[ "$name" = "$(sqv 'select name from v$database;')" ] && [ "$rl" = PRIMARY ] && [ "${ver%%.*}" = 12 ] || die "'$alias' is $name, $rl, $ver: expected the 12.2 primary of this database"
mkdir -p "$INV" || die "cannot create $INV"
[ ! -f "$INV/invalid_before.txt" ] || cp -p "$INV/invalid_before.txt" "$INV/invalid_before.txt.old"
out=$(printf '%s\n' "$INV_Q" | inv_sql | on_primary) || { printf '%s\n' "$out"; die "cannot read the objects of the primary"; }
printf '%s\n' "$out" | grep -E '^[^|]+\|[^|]+\|[^|]+\|' | sed 's/[[:space:]]*$//' | LC_ALL=C sort > "$INV/invalid_before.txt" || true
say "PASS  saved $(wc -l < "$INV/invalid_before.txt") invalid object(s) of the primary to $INV/invalid_before.txt"
say "NOTE  this is the primary as it is now, not the moment this copy left it"
"""

INVALID_COMPARE = r"""
say "===== invalid objects: recompile, then compare with 12.2 ====="
cons=$(printf "set pages 0 feedback off\nselect name from v\$containers where open_mode='READ WRITE' or con_id=1 order by con_id;\nexit\n" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba | sed 's/[[:space:]]*$//' | grep -v '^$')
for c in $cons; do   # one after the other, without jobs: job_queue_processes may be 0 here
  printf 'whenever sqlerror exit failure\nalter session set container="%s";\nexec utl_recomp.recomp_serial()\nexit\n' "$c" | "$ORACLE_HOME/bin/sqlplus" -L -s / as sysdba >/dev/null || say "WARN  recompile failed in $c"
done
mkdir -p "$INV" && inv_list "$INV/invalid_after.txt" || die "cannot list the invalid objects"
say "invalid now: $(wc -l < "$INV/invalid_after.txt")"
m=$(closed_pdbs); [ -z "$m" ] || say "WARN  closed PDBs are not checked: $m"
if [ ! -f "$INV/invalid_before.txt" ]; then
  say "WARN  no list from 12.2 was saved, so nothing can be compared. Current invalid objects by owner and type:"
  awk -F'|' '{n[$1" "$2" "$3]++} END {for (k in n) print "  " k ": " n[k]}' "$INV/invalid_after.txt" | sort
else
  LC_ALL=C comm -13 "$INV/invalid_before.txt" "$INV/invalid_after.txt" > "$INV/invalid_new.txt"
  new=$(wc -l < "$INV/invalid_new.txt")
  say "invalid before the upgrade (12.2): $(wc -l < "$INV/invalid_before.txt")"
  say "invalid before and now valid or gone: $(LC_ALL=C comm -23 "$INV/invalid_before.txt" "$INV/invalid_after.txt" | wc -l)"
  say "invalid before and still invalid: $(LC_ALL=C comm -12 "$INV/invalid_before.txt" "$INV/invalid_after.txt" | wc -l)"
  if [ "$new" = 0 ]; then say "PASS  no object became invalid with the upgrade"
  else
    say "WARN  $new object(s) became invalid with the upgrade (container|owner|type|name), full list in $INV/invalid_new.txt"
    head -200 "$INV/invalid_new.txt"
    say "----- first compile error of each (code that has one) -----"
    head -50 "$INV/invalid_new.txt" | while IFS='|' read -r c o t n; do
      e=$(sqv "select substr(replace(text,chr(10),' '),1,200) from cdb_errors e join v\$containers v on v.con_id=e.con_id where v.name='$c' and e.owner='$o' and e.type='$t' and e.name='${n//\'/\'\'}' order by sequence fetch first 1 rows only;") || true
      [ -z "$e" ] || say "$c $o.$n: $e"
    done
    [ "$(sqv "select value from v\$parameter where name='open_links';")" != 0 ] || say "NOTE  open_links=0 on this database: code that uses a database link cannot compile here"
  fi
fi
"""
