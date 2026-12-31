"""Building blocks of the generated bash scripts.

A step script runs as root. Passwords are never part of a script: the runner passes the SYS password through a
fifo into the shell variable OUB_SYS_PW. Work for the Oracle or Grid owner runs in a child bash started with runuser.
"""
from __future__ import annotations

import shlex

PREAMBLE = r"""set -u -o pipefail
export LC_ALL=C
say()  { printf '%s\n' "$*"; }
die()  { printf 'OUB-ERROR %s\n' "$*"; exit 1; }
run()  { printf '+ %s\n' "$*"; "$@" || die "command failed ($?): $1"; }
"""


def q(value) -> str:
    return shlex.quote(str(value))


# The child bash reads its script from stdin. The braces make it parse the whole body first, and /dev/null stops any
# Oracle tool that reads stdin from swallowing the rest of the script.
_WHOLE_BODY = '{\ncd /tmp || die "no /tmp"\n%s\nexit $?\n} </dev/null\n'


def as_user(user_var: str, body: str, env: str = "", tag: str = "OUBUSER") -> str:
    """Run a bash body as the user named by the root shell variable user_var.

    env is a list of VAR="$VAR" assignments handed to the child."""
    if any(line == tag for line in body.splitlines()):
        raise ValueError("heredoc tag used inside the body")
    return ('%s HOME="$(getent passwd "$%s" | cut -d: -f6)" runuser -u "$%s" -- bash -s <<\'%s\' '
            '|| die "the step run as $%s failed"\n' % (env, user_var, user_var, tag, user_var)
            + PREAMBLE + _WHOLE_BODY % body.strip("\n") + tag + "\n")
