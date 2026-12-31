#!/bin/bash
# Read-only precheck for a 12.2 -> 19c PDB upgrade. Changes nothing in any database.
# Run as the oracle user on each server (standby and primary):  ./precheck_upgrade.sh
# Instances, homes and roles are detected automatically.
INVLOC=${INVLOC:-/etc/oraInst.loc}
OUT=/tmp/precheck_$(hostname -s)_$(date +%Y%m%d_%H%M%S).log

section() { printf '\n==================== %s ====================\n' "$1"; }

# run_sql <home> <sid>   (SQL is read from stdin)
run_sql() {
  { printf 'set lines 220 pages 500 trimspool on tab off\ncol name for a60\ncol value for a70\ncol parameter for a30\ncol comp_name for a45\ncol description for a80\ncol destination for a50\ncol error for a60\n'
    cat
    echo 'exit'
  } | ORACLE_HOME=$1 ORACLE_SID=$2 LD_LIBRARY_PATH=$1/lib "$1/bin/sqlplus" -s -L / as sysdba 2>&1
}

# one_value <home> <sid> <column of v$database>
one_value() {
  echo "set head off feed off
select $3 from v\$database;" | run_sql "$1" "$2" | tr -d '\r' | grep -v '^$' | tail -1 | sed 's/^ *//;s/ *$//'
}

# home_of <sid> <pmon pid>: running process first, then oratab, then ORACLE_HOME
home_of() {
  local exe h
  exe=$(readlink "/proc/$2/exe" 2>/dev/null)
  case "$exe" in */bin/oracle) echo "${exe%/bin/oracle}"; return ;; esac
  h=$(awk -F: -v s="$1" '$1==s {print $2; exit}' /etc/oratab 2>/dev/null)
  echo "${h:-$ORACLE_HOME}"
}

inventory_homes() {
  local inv
  inv=$(awk -F= '$1=="inventory_loc" {print $2}' "$INVLOC" 2>/dev/null)
  grep -o 'LOC="[^"]*"' "$inv/ContentsXML/inventory.xml" 2>/dev/null | cut -d'"' -f2
}

instance_checks() {   # works in MOUNT and OPEN
  run_sql "$1" "$2" <<'SQL'
select instance_name, version, status from v$instance;
select name, db_unique_name, database_role, open_mode, cdb, log_mode, flashback_on, force_logging from v$database;
select name, value from v$parameter where name in
 ('compatible','max_string_size','db_create_file_dest','db_recovery_file_dest',
  'db_recovery_file_dest_size','job_queue_processes','enable_pluggable_database',
  'sga_target','pga_aggregate_target','processes','dg_broker_start','spfile',
  'log_archive_config','log_archive_dest_1','log_archive_dest_2','fal_server',
  'db_file_name_convert','standby_file_management') order by name;
select * from v$recovery_file_dest;
select * from v$timezone_file;
select round(sum(bytes)/1024/1024/1024,1) as datafile_gb from v$datafile;
select name from v$datafile order by file#;
select name, guarantee_flashback_database from v$restore_point;
SQL
}

dictionary_checks() {   # needs an OPEN database
  run_sql "$1" "$2" <<'SQL'
select parameter, value from nls_database_parameters
 where parameter in ('NLS_CHARACTERSET','NLS_NCHAR_CHARACTERSET');
select comp_id, comp_name, version, status from dba_registry order by comp_id;
select * from dba_dv_status;
select owner, object_type, count(*) from dba_objects where status='INVALID' group by owner, object_type order by 1,2;
select count(*) as db_links from dba_db_links;
select owner, db_link, host from dba_db_links order by 1,2;
select owner, job_name from dba_scheduler_jobs where enabled='TRUE' and owner not in ('SYS','SYSTEM','ORACLE_OCM') order by 1,2;
SQL
}

cdb_checks() {   # all containers
  run_sql "$1" "$2" <<'SQL'
col con_name for a20
col owner for a25
col db_link for a40
col host for a80
col job_name for a35
select c.name con_name, r.comp_id, r.status from cdb_registry r, v$containers c where r.con_id=c.con_id order by 1,2;
select c.name con_name, o.owner, o.object_type, count(*) from cdb_objects o, v$containers c where o.con_id=c.con_id and o.status='INVALID' group by c.name, o.owner, o.object_type order by 1,2,3;
select c.name con_name, l.owner, l.db_link, l.host from cdb_db_links l, v$containers c where l.con_id=c.con_id order by 1,2,3;
select c.name con_name, j.owner, j.job_name from cdb_scheduler_jobs j, v$containers c where j.con_id=c.con_id and j.enabled='TRUE' and j.owner not in ('SYS','SYSTEM','ORACLE_OCM') order by 1,2,3;
show parameter cluster_database
SQL
}

main() {
  section "HOST"
  date; hostname; cat /etc/oracle-release; uname -r; free -g; df -h /u01 /u02 /tmp
  timedatectl 2>&1 | grep -iE 'time|ntp|sync'
  section "ORATAB, INSTANCES, ORACLE HOMES"
  grep -v '^#' /etc/oratab | grep -v '^$'; ps -ef | grep '[p]mon'
  echo "Homes in the central inventory:"; inventory_homes

  section "19c HOMES AND PATCHES"
  inventory_homes | while read -r h; do
    ver=$("$h/bin/oraversion" -baseVersion 2>/dev/null)
    case "$ver" in 19.*) echo "--- $h"; ORACLE_HOME=$h "$h/OPatch/opatch" lspatches 2>&1 ;; esac
  done

  found=0
  while read -r pid sid; do
    [ -z "$sid" ] && continue
    found=1
    home=$(home_of "$sid" "$pid")
    if [ ! -x "$home/bin/sqlplus" ]; then
      section "INSTANCE $sid"; echo "Cannot find the Oracle home of $sid (got '$home')."; continue
    fi
    role=$(one_value "$home" "$sid" database_role)
    cdb=$(one_value "$home" "$sid" cdb)
    mode=$(one_value "$home" "$sid" open_mode)
    section "INSTANCE $sid  role=$role  cdb=$cdb  open_mode=$mode"
    echo "ORACLE_HOME=$home"
    instance_checks "$home" "$sid"
    case "$mode" in
      "READ WRITE"|"READ ONLY"*) dictionary_checks "$home" "$sid" ;;
      *) echo "Dictionary checks skipped: the database is not open." ;;
    esac
    run_sql "$home" "$sid" <<'SQL'
select name, value, unit from v$dataguard_stats;
select process, status, thread#, sequence# from v$managed_standby order by process;
select dest_id, status, destination, error from v$archive_dest where status <> 'INACTIVE';
select * from v$archive_gap;
select name, state, total_mb, free_mb, usable_file_mb from v$asm_diskgroup;
SQL
    if [ "$cdb" = "YES" ]; then
      section "ALL CONTAINERS ($sid)"
      case "$mode" in "READ WRITE"|"READ ONLY"*) cdb_checks "$home" "$sid" ;; esac
      run_sql "$home" "$sid" <<'SQL'
select con_id, name, open_mode, restricted from v$pdbs;
select version, action, status, description from dba_registry_sqlpatch order by action_time;
SQL
    fi
    section "BROKER ($sid)"
    printf 'show configuration;\nshow database verbose %s;\n' "'$sid'" | ORACLE_HOME=$home ORACLE_SID=$sid "$home/bin/dgmgrl" / 2>&1
    section "SRVCTL ($sid)"
    ORACLE_HOME=$home "$home/bin/srvctl" config database -v 2>&1
  done < <(ps -eo pid,args | awk '$2 ~ /^ora_pmon_/ {sub(/^ora_pmon_/,"",$2); print $1, $2}')
  [ "$found" = 0 ] && echo "No running database instance found."
}

main 2>&1 | tee "$OUT"
echo
echo "Report written to: $OUT"
