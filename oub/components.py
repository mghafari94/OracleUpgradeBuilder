"""Find the components of the database and remove the ones that may be removed."""
from __future__ import annotations

from typing import Dict, List, Tuple

from . import steps as plan_mod

REMOVABLE = ("OWM", "CONTEXT")
NAMES = {"CATALOG": "Data dictionary views", "CATPROC": "PL/SQL packages and types", "XDB": "XML DB",
         "RAC": "Real Application Clusters", "DV": "Database Vault", "OLS": "Label Security",
         "JAVAVM": "Java virtual machine", "XML": "XML Developer's Kit", "CATJAVA": "Java packages",
         "OWM": "Workspace Manager", "CONTEXT": "Oracle Text", "ORDIM": "Multimedia", "SDO": "Spatial",
         "APS": "OLAP workspace", "XOQ": "OLAP API", "AMD": "OLAP catalog", "APEX": "Application Express"}
WHY = {"CATALOG": "Mandatory: this is the database itself.",
       "CATPROC": "Mandatory: this is the database itself.",
       "XDB": "Mandatory since 12c: Oracle does not allow removing it, also when no application uses it.",
       "RAC": "Only an option flag (OPTION OFF is normal): nothing to remove.",
       "DV": "Oracle cannot deinstall Database Vault from a multitenant database; it can only be disabled.",
       "OLS": "No supported removal script since 12.2, and Database Vault depends on it.",
       "JAVAVM": "Not offered: removal scripts are known to be broken on 19c, and other features use Java.",
       "XML": "Not offered: it is removed only together with the Java virtual machine.",
       "CATJAVA": "Not offered: it is removed only together with the Java virtual machine.",
       "OWM": "Can be removed when no table is version enabled.",
       "CONTEXT": "Can be removed when no application uses Oracle Text."}
OTHER = "Not offered by this program: remove it by hand with the Oracle procedure."

# queries that count what a user does with a component; every one must give 0
_USES = r"""
uses() {  # $1 = component, $2 = container. Prints the number of uses, or ? when it cannot be read
  local a b q1 q2
  case "$1" in
    OWM) q1="select count(*) from dba_wm_versioned_tables;"
         q2="select count(*) from dba_workspaces where workspace<>'LIVE';" ;;
    CONTEXT) q1="select count(*) from dba_indexes where ityp_owner='CTXSYS' and owner in (select username from dba_users where oracle_maintained='N');"
             q2="select count(*) from dba_dependencies where referenced_owner='CTXSYS' and owner in (select username from dba_users where oracle_maintained='N');" ;;
    *) echo 0; return ;;
  esac
  a=$(inc "$2" "$q1"); b=$(inc "$2" "$q2")
  case "$a:$b" in *[!0-9:]*|:*|*:) echo '?' ;; *) echo $((a + b)) ;; esac
}
comps() {  # "id|status|version" of one container
  printf 'set pages 0 lines 200 feedback off heading off\nalter session set container=%s;\nselect comp_id||%s|%s||status||%s|%s||version from dba_registry order by comp_id;\nexit\n' "$1" "'" "'" "'" "'" \
    | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" | sed 's/[[:space:]]*$//' | grep -E '^[A-Z0-9_]+\|'
}
"""

_DETECT = plan_mod._PER_CONTAINER + _USES + r"""
list=$(containers) || list=""
[ -n "$list" ] || die "cannot list the containers: is the database open?"
for c in $list; do
  found=$(comps "$c") || die "cannot read the components of $c (is it open?)"
  while IFS='|' read -r id st ver; do
    n=0; [ "$st" = REMOVED ] || n=$(uses "$id" "$c")
    printf 'OUBCOMP|%s|%s|%s|%s|%s\n' "$c" "$id" "$st" "$ver" "$n"
  done <<<"$found"
done
"""

_REMOVE = plan_mod._PER_CONTAINER + _USES + r"""
[ ! -f "$AU_DIR/upgrade_mode" ] || die "the upgrade run is not finished: finish it first"
pgrep -af '[c]atctl\.pl|[c]atcon\.pl|[a]utoupgrade.*\.jar' && die "an upgrade or catalog script is running: nothing was changed"
[ "$(sqv 'select cdb from v$database;')" = YES ] || die "this program removes components only from a multitenant database"
printf 'alter pluggable database all open;\nexit\n' | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" || true
closed=$(sqv "select count(*) from v\$pdbs where name<>'PDB\$SEED' and open_mode<>'READ WRITE';")
[ "$closed" = 0 ] || die "every PDB must be open read write (not open: $closed): nothing was changed"
list=$(containers) || list=""
[ -n "$list" ] || die "cannot list the containers: nothing was changed"
A="$ORACLE_HOME/rdbms/admin"
for id in $SELECTED; do
  case "$id" in OWM) f="$A/owmuinst.plb" ;; CONTEXT) f="$ORACLE_HOME/ctx/admin/catnoctx.sql" ;; *) die "$id is not removable" ;; esac
  [ -f "$f" ] || die "removal script not found: $f. Nothing was changed."
  for c in $list; do
    st=$(inc "$c" "select status from dba_registry where comp_id='$id';")
    case "$st" in ""|"no rows selected"|REMOVED) continue ;; ORA-*) die "cannot read $c: $st. Nothing was changed." ;; esac
    n=$(uses "$id" "$c")
    [ "$n" = 0 ] || die "$id is used in $c (uses: $n): nothing was changed"
  done
  say "PASS  $id is not used in any container"
done
invalid() { sqv_all "select c.name||' '||o.owner||'.'||o.object_name||' ('||o.object_type||')' from cdb_objects o join v\$containers c on c.con_id=o.con_id where o.status='INVALID' order by 1;"; }
sqv_all() { printf 'set pages 0 lines 300 feedback off heading off\n%s\nexit\n' "$1" | "$ORACLE_HOME/bin/sqlplus" -L -s "/ as sysdba" | sed 's/[[:space:]]*$//' | grep -v '^$' || true; }
LOG="$AU_DIR/logs/$SID/components/$(date +%Y%m%d_%H%M%S)"
mkdir -p "$LOG" || die "cannot create $LOG"
invalid > "$LOG/invalid_before.txt"
cat > "$LOG/ctx_leftovers.sql" <<'SQL'
begin execute immediate 'drop procedure sys.validate_context'; exception when others then if sqlcode<>-4043 then raise; end if; end;
/
begin execute immediate 'drop package XDB.dbms_xdbt'; exception when others then if sqlcode<>-4043 then raise; end if; end;
/
begin execute immediate 'drop procedure XDB.xdb_datastore_proc'; exception when others then if sqlcode<>-4043 then raise; end if; end;
/
begin execute immediate 'drop public synonym DBMS_XDBT'; exception when others then if sqlcode<>-1432 then raise; end if; end;
/
SQL
catcon() {  # $1 = log name, $2 = -C (all but the root) or -c (root only), $3 = script folder, $4 = script
  say "----- $4 ($([ "$2" = -C ] && echo 'PDB$SEED and PDBs' || echo 'CDB$ROOT'))"
  (cd "$A" && "$ORACLE_HOME/perl/bin/perl" catcon.pl -n 1 -e "$2" 'CDB$ROOT' -l "$LOG" -b "$1" -d "$3" "$4") \
    || die "$4 failed: read the logs in $LOG"
}
for id in $SELECTED; do
  say "===== removing $id ====="
  for where in -C -c; do  # Oracle order: the PDBs first, then the root
    w=pdbs; [ "$where" = -c ] && w=root
    case "$id" in
      OWM) catcon "owm_$w" "$where" "$A" owmuinst.plb ;;
      CONTEXT) catcon "ctx_$w" "$where" "$ORACLE_HOME/ctx/admin" catnoctx.sql
               catcon "ctxleft_$w" "$where" "$LOG" ctx_leftovers.sql ;;
    esac
  done
done
say "===== recompiling all containers (utlrp) ====="
(cd "$A" && "$ORACLE_HOME/perl/bin/perl" catcon.pl -n 4 -e -l "$LOG" -b utlrp -d "$A" utlrp.sql) || die "utlrp failed: read the logs in $LOG"
for id in $SELECTED; do
  for c in $list; do
    st=$(inc "$c" "select status from dba_registry where comp_id='$id';")
    case "$st" in ""|"no rows selected"|REMOVED) ;; *) die "$id is still there in $c ($st): read the logs in $LOG" ;; esac
  done
  say "PASS  $id is removed from every container"
done
invalid > "$LOG/invalid_after.txt"
new=$(grep -vxF -f "$LOG/invalid_before.txt" "$LOG/invalid_after.txt" || true)
[ -z "$new" ] || { say "objects that became invalid:"; printf '%s\n' "$new"; die "removed, but the objects above are now invalid: check them"; }
say "PASS  no new invalid objects"
"""


def detect_script(p) -> str:
    return plan_mod._head(p) + plan_mod._ora(_DETECT)


def remove_script(p, ids: List[str]) -> str:
    bad = [i for i in ids if i not in REMOVABLE]
    if bad or not ids:
        raise ValueError("not removable: %s" % ", ".join(bad or ["nothing selected"]))
    chosen = [i for i in REMOVABLE if i in ids]
    return plan_mod._head(p) + plan_mod._ora('SELECTED="%s"\n' % " ".join(chosen) + plan_mod._ready(p) + "\n" + _REMOVE)


def parse(text: str) -> List[Dict]:
    """One row per component from the output of the detect script."""
    rows: Dict[str, Dict] = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) != 6 or parts[0] != "OUBCOMP":
            continue
        _, con, comp, status, version, uses = parts
        r = rows.setdefault(comp, {"id": comp, "name": NAMES.get(comp, comp), "status": [], "version": version,
                                   "used": [], "containers": []})
        r["containers"].append(con)
        if status not in r["status"]:
            r["status"].append(status)
        if uses != "0":
            r["used"].append("%s: %s" % (con, "cannot be read" if uses == "?" else uses))
    for r in rows.values():
        removed = r["status"] == ["REMOVED"]
        r["removable"] = r["id"] in REMOVABLE and not r["used"] and not removed
        r["note"] = WHY.get(r["id"], OTHER)
    return [rows[k] for k in sorted(rows, key=lambda k: (k not in REMOVABLE, k))]
