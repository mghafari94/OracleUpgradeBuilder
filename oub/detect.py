"""Read the settings of the Server page from the server itself.  Read only; nothing is guessed from another server."""
from __future__ import annotations

from typing import Dict, List, Tuple

from .shell import q

# fields the Server page fills from the server; a field that is not found is emptied, never left from another server
KEYS = ("hostname", "primary_hostname", "sid", "db_unique_name", "connect_id", "old_home", "new_home", "grid_home",
        "stage_dir", "au_dir")

_SCRIPT = r"""set -u
export LC_ALL=C
R=@@ROOT@@
WANT=@@SID@@
put()  { printf 'OUB-SET %s=%s\n' "$1" "$2"; }
note() { printf 'OUB-NOTE %s\n' "$*"; }
short() { local h=$1 n; case "$h" in
    *[!0-9.]*) printf '%s' "${h%%.*}" ;;
    *) n=$(getent hosts "$h" 2>/dev/null | awk '{print $2; exit}'); printf '%s' "${n%%.*}" ;; esac; }
ME=$(hostname -s); put hostname "$ME"

sids=$(ps -eo args= | sed -n 's/^ora_pmon_\([A-Za-z0-9_$#]*\)$/\1/p' | sort -u)
if [ -z "$sids" ]; then
  sids=$(awk -F: '/^[[:space:]]*#/ {next} NF>1 && $1 != "*" && $1 !~ /^[+-]/ {print $1}' "$R/etc/oratab" 2>/dev/null | sort -u)
  [ -n "$sids" ] && note "no database is running: the SID was read from /etc/oratab"
fi
SID=$WANT
if [ -z "$SID" ]; then
  n=$(printf '%s\n' "$sids" | grep -c .)
  if [ "$n" -gt 1 ]; then printf 'OUB-SIDS %s\n' "$(printf '%s' "$sids" | tr '\n' ' ')"; exit 0; fi
  SID=$sids
fi
[ -n "$SID" ] || { note "no database was found on this server"; exit 0; }
put sid "$SID"

INV=$(awk -F= '$1=="inventory_loc"{print $2}' "$R/etc/oraInst.loc" 2>/dev/null)
inv_homes() { grep '<HOME NAME=' "$INV/ContentsXML/inventory.xml" 2>/dev/null | grep -v 'REMOVED="T"' | sed -n 's/.* LOC="\([^"]*\)".*/\1/p'; }
version_of() { sed -n 's/.*<COMP NAME="oracle\.server" VER="\([0-9.]*\)".*/\1/p' "$1/inventory/ContentsXML/comps.xml" 2>/dev/null | head -1; }

GRID=$(sed -n 's/^crs_home=//p' "$R/etc/oracle/olr.loc" 2>/dev/null)
[ -n "$GRID" ] || GRID=$(grep 'CRS="true"' "$INV/ContentsXML/inventory.xml" 2>/dev/null | sed -n 's/.* LOC="\([^"]*\)".*/\1/p' | head -1)
[ -n "$GRID" ] && put grid_home "$GRID" || note "Grid home not found (no olr.loc and no CRS home in the inventory)"

pid=$(pgrep -f "^ora_pmon_${SID}\$" 2>/dev/null | head -1)
HOME_NOW=""
[ -n "$pid" ] && exe=$(readlink "/proc/$pid/exe" 2>/dev/null) && case "$exe" in */bin/oracle) HOME_NOW=${exe%/bin/oracle} ;; esac
[ -n "$HOME_NOW" ] || HOME_NOW=$(awk -F: -v s="$SID" '$1==s {print $2; exit}' "$R/etc/oratab" 2>/dev/null)

olds=""; news=""
while IFS= read -r h; do
  [ -n "$h" ] && [ "$h" != "$GRID" ] || continue
  case "$(version_of "$h")" in 12.2.*) olds+="$h"$'\n' ;; 19.*) news+="$h"$'\n' ;; esac
done < <(inv_homes)
only() { [ "$(printf '%s' "$1" | grep -c .)" = 1 ] && printf '%s' "${1%$'\n'}"; }
OLD=""
case "$(version_of "${HOME_NOW:-/nonexistent}")" in 12.2.*) OLD=$HOME_NOW ;; *) OLD=$(only "$olds") ;; esac
NEW=""
case "$(version_of "${HOME_NOW:-/nonexistent}")" in 19.*) NEW=$HOME_NOW ;; *) NEW=$(only "$news") ;; esac
if [ -n "$OLD" ]; then put old_home "$OLD"; else note "12.2 home not found, or more than one: type it"; fi
REF=${OLD:-$HOME_NOW}
if [ -z "$NEW" ] && [ -n "$OLD" ] && [ -z "$news" ]; then
  case "$OLD" in */product/*) NEW=${OLD%/product/*}/product/19.0.0/dbhome_1; note "no 19c home yet: proposed $NEW" ;; esac
fi
if [ -n "$NEW" ]; then put new_home "$NEW"; else note "19c home: type it"; fi
case "$REF" in
  */product/*) top=${REF%/product/*}; top=${top%%/app/*}
    put stage_dir "$top/stage"; put au_dir "$top/autoupgrade"
    note "staging and AutoUpgrade folders are proposals ($(df -h --output=avail "$top" 2>/dev/null | tail -1 | tr -d ' ') free under $top)" ;;
  *) note "staging and AutoUpgrade folders: type them" ;;
esac

[ -n "$HOME_NOW" ] && [ -x "$HOME_NOW/bin/sqlplus" ] || { note "database home not found: database settings were not read"; exit 0; }
U=$(stat -c %U "$HOME_NOW/bin/oracle")
as_ora() { runuser -u "$U" -- env HOME="$(getent passwd "$U" | cut -d: -f6)" ORACLE_HOME="$HOME_NOW" ORACLE_SID="$SID" LD_LIBRARY_PATH="$HOME_NOW/lib" "$@"; }
row=$(as_ora "$HOME_NOW/bin/sqlplus" -L -s "/ as sysdba" <<'SQL' | grep '^Q|' | head -1
set pages 0 lines 1000 feedback off heading off
select 'Q|'||db_unique_name||'|'||database_role||'|'||primary_db_unique_name||'|'||(select value from v$parameter where name='fal_server')||'|'||(select count(*) from v$parameter where regexp_like(name,'^log_archive_dest_[0-9]+$') and upper(value) like '%SERVICE=%')||'|'||(select upper(value) from v$parameter where name='log_archive_config') from v$database;
exit
SQL
)
[ -n "$row" ] || { note "cannot query the database (is it mounted?): DB unique name, TNS alias and primary were not read"; exit 0; }
IFS='|' read -r _ DBU ROLE PRI FAL NDEST CONF <<<"$row"
put db_unique_name "$DBU"
printf 'OUB-ROLE %s|%s\n' "$ROLE" "$NDEST"
tns() { as_ora "$HOME_NOW/bin/tnsping" "$1" 2>/dev/null; }
if tns "$DBU" | grep -q '^OK'; then put connect_id "$DBU"; else note "no TNS alias '$DBU' answers (tnsping): type the alias used for DGMGRL"; fi
if [ "$ROLE" = PRIMARY ]; then
  if [ "$CONF" = NODG_CONFIG ]; then note "this is a detached copy: type the host name of the real primary"
  else put primary_hostname "$ME"; fi
else
  a=${PRI:-${FAL%%,*}}; h=""
  [ -n "$a" ] && h=$(tns "$a" | grep -oiE '\( *HOST *= *[^) ]+' | head -1 | sed 's/.*= *//')
  [ -n "$h" ] && h=$(short "$h")
  if [ -n "$h" ] && [ "$h" != "$ME" ]; then put primary_hostname "$h"; else note "primary host name could not be read: type it"; fi
fi
exit 0
"""


def script(sid: str = "", root: str = "") -> str:
    """root is a folder put in front of /etc, for tests."""
    return _SCRIPT.replace("@@ROOT@@", q(root)).replace("@@SID@@", q(sid))


def parse(out: str) -> Tuple[Dict[str, str], List[str], List[str], str, int]:
    """values, notes, SIDs to choose from, database role, number of standby destinations."""
    values, notes, sids, role, dests = {}, [], [], "", 0
    for line in out.splitlines():
        tag, _, rest = line.partition(" ")
        if tag == "OUB-SET":
            key, _, value = rest.partition("=")
            if key in KEYS and value.strip():
                values[key] = value.strip()
        elif tag == "OUB-NOTE":
            notes.append(rest)
        elif tag == "OUB-SIDS":
            sids = rest.split()
        elif tag == "OUB-ROLE":
            role, _, n = rest.partition("|")
            dests = int(n) if n.strip().isdigit() else 0
    return values, notes, sids, role, dests
