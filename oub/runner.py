"""Run one step on the server as a detached job.

The job goes on if the connection drops or the application is closed. The job directory on the server holds the
script, the log and the exit code, so the application can re-attach and read the log again at any time.
"""
from __future__ import annotations

import time
from typing import Callable, Dict

from .shell import PREAMBLE, q
from .transport import TransportError

DEFAULT_STATE = "/var/lib/oub"


class StepError(Exception):
    pass


def job_script(job: str, body: str) -> str:
    head = "#!/bin/bash\nJOB=%s\n" % q(job)
    head += 'echo $$ > "$JOB/pid"\n'
    head += 'exec 3< "$JOB/pw" || { echo 97 > "$JOB/rc"; exit 97; }\n'
    head += 'IFS= read -r OUB_SYS_PW <&3 || OUB_SYS_PW=""\nexec 3<&-\nrm -f "$JOB/pw"\n'
    return (head + "(\n" + PREAMBLE + body.rstrip("\n") + "\n)\nrc=$?\n"
            'if [ "$rc" = 0 ]; then : > "$JOB/done"; fi\n'
            'echo "[$(date \'+%F %T\')] exit code $rc"\n'
            'echo "$rc" > "$JOB/rc.tmp" && mv "$JOB/rc.tmp" "$JOB/rc"\n')


_ALIVE = ('alive() { p=$(cat "$JOB/pid" 2>/dev/null); [ -n "$p" ] && kill -0 "$p" 2>/dev/null && '
          'tr "\\0" " " < "/proc/$p/cmdline" 2>/dev/null | grep >/dev/null -F "$JOB/run.sh"; }\n')


def launch_script(job: str, run_sh: str) -> str:
    if any(line == "OUBRUNSH" for line in run_sh.splitlines()):
        raise StepError("reserved heredoc tag in a step")
    return (
        "JOB=%s\n" % q(job) + _ALIVE
        + 'IFS= read -r A || A=""\n'
        + 'umask 077\nmkdir -p "$JOB" && chmod 700 "$JOB" || { echo "OUB|launch|cannot create the job directory"; exit 0; }\n'
        + 'if alive; then echo "OUB|launch|running"; exit 0; fi\n'
        + 'if [ -f "$JOB/log" ]; then mv "$JOB/log" "$JOB/log.$(date +%s)"; fi\n'
        + 'rm -f "$JOB/rc" "$JOB/pid" "$JOB/pw" "$JOB/done"\n'
        + "cat > \"$JOB/run.sh\" <<'OUBRUNSH'\n" + run_sh + "OUBRUNSH\n"
        + 'mkfifo -m 600 "$JOB/pw" || { echo "OUB|launch|mkfifo failed"; exit 0; }\n'
        + ': > "$JOB/log"\n'
        + '( umask 022; setsid nohup bash "$JOB/run.sh" </dev/null >>"$JOB/log" 2>&1 & )\n'
        + 'if printf "%s\\n" "$A" | timeout 30 bash -c \'cat > "$1"\' _ "$JOB/pw"; then echo "OUB|launch|started"; '
          'else rm -f "$JOB/pw"; echo "OUB|launch|the job did not start"; fi\n'
    )


def status_script(job: str, offset: int) -> str:
    return (
        "JOB=%s\n" % q(job) + _ALIVE
        + 'if [ ! -d "$JOB" ]; then printf "\\nOUBSTATE none 0 0 0\\n"; exit 0; fi\n'
        + 'state=running; rc=0\n'
        + 'if [ -f "$JOB/rc" ]; then state=done; rc=$(cat "$JOB/rc")\n'
          'elif ! alive; then sleep 2; if [ -f "$JOB/rc" ]; then state=done; rc=$(cat "$JOB/rc"); else state=dead; fi; fi\n'
        + 'size=$(wc -c < "$JOB/log" 2>/dev/null || echo 0)\n'
        + 'n=$(( size - %d )); [ "$n" -gt 65536 ] && n=65536\n' % offset
        + 'if [ "$n" -gt 0 ]; then tail -c +%d "$JOB/log" | head -c "$n"; else n=0; fi\n' % (offset + 1)
        + 'printf "\\nOUBSTATE %s %s %s %s\\n" "$state" "$rc" "$n" "$(( size - ' + str(offset) + ' - n ))"\n'
    )


class Runner:
    def __init__(self, transport, host, project_name: str, log: Callable[[str], None],
                 sys_password: str = "", state_dir: str = DEFAULT_STATE, poll: float = 3.0,
                 max_lost: float = 3600.0) -> None:
        self.t, self.h, self.name, self.log = transport, host, project_name, log
        self.sys_password, self.state_dir, self.poll, self.max_lost = sys_password, state_dir, poll, max_lost

    def job(self, step_id: str) -> str:
        return "%s/%s/%s" % (self.state_dir, self.name, step_id)

    def states(self, step_ids) -> Dict[str, str]:
        script = _ALIVE + "".join(
            'JOB=%s\nif alive; then st=running\nelif [ -f "$JOB/done" ]; then st=done\n'
            'elif [ -f "$JOB/rc" ]; then st=failed\nelif [ -f "$JOB/run.sh" ]; then st=failed\nelse st=none; fi\n'
            'echo "OUB|state|%s|$st"\n' % (q(self.job(i)), i) for i in step_ids)
        r = self.t.run(self.h, script, timeout=120)
        found = dict(ln.split("|")[2:4] for ln in r.out.splitlines() if ln.startswith("OUB|state|"))
        if len(found) != len(list(step_ids)):
            raise StepError("cannot read the progress: %s" % r.out.strip()[-500:])
        return {k: ("" if v == "none" else v) for k, v in found.items()}

    def server_log(self, step_id: str) -> str:
        r = self.t.run(self.h, "cat %s/log 2>/dev/null | tail -n 5000\n" % q(self.job(step_id)), timeout=120)
        return r.out

    def mark_done(self, step_id: str) -> None:
        d = q(self.job(step_id))
        r = self.t.run(self.h, "mkdir -p %s && echo manual > %s/done\n" % (d, d), timeout=60)
        if r.rc != 0:
            raise StepError("cannot record the step: %s" % r.out)

    def run(self, step_id: str, body: str, needs_password: bool = False) -> None:
        if needs_password and not self.sys_password:
            raise StepError("enter the SYS password first")
        job = self.job(step_id)
        secret = self.sys_password if needs_password else ""
        r = self.t.run(self.h, launch_script(job, job_script(job, body)), secret=secret, timeout=120)
        answer = [ln.split("|", 2)[2] for ln in r.out.splitlines() if ln.startswith("OUB|launch|")]
        if not answer or answer[-1] not in ("started", "running"):
            raise StepError("cannot start the step: %s" % (answer[-1] if answer else r.out.strip()[-500:]))
        if answer[-1] == "running":
            self.log("this step is already running on the server; attaching to it")
        self.follow(job)

    def follow(self, job: str) -> None:
        offset, lost, pending, first_error = 0, 0.0, "", ""
        while True:
            try:
                r = self.t.run(self.h, status_script(job, offset), timeout=90)
            except TransportError as exc:
                lost += max(self.poll, 5.0)
                self.log("connection lost (%s); the step goes on unless the server restarted, retrying" % str(exc)[:120])
                if lost > self.max_lost:
                    raise StepError("no connection to the server; run the step again to re-attach")
                time.sleep(max(self.poll, 5.0))
                continue
            lost = 0.0
            text, _, tail = r.out.rpartition("\nOUBSTATE ")
            parts = tail.split()
            if r.rc != 0 or len(parts) < 4:
                raise StepError("cannot read the state of the job: %s" % r.out[-500:])
            state, sent, left = parts[0], int(parts[2]), int(parts[3])
            offset += sent
            *lines, pending = (pending + text).split("\n")
            for line in lines:
                if line.startswith("OUB-ERROR ") and not first_error:
                    first_error = line.split(" ", 1)[1]
                self.log(line)
            if state != "running" and left <= 0:
                break
            if left <= 0:
                self.t.check_cancel()
                time.sleep(self.poll)
        if pending:
            self.log(pending)
            if pending.startswith("OUB-ERROR ") and not first_error:
                first_error = pending.split(" ", 1)[1]
        if state != "done":
            raise StepError("the job ended without a result (killed or server restarted)")
        if parts[1] != "0":
            raise StepError(first_error or "the step failed with exit code %s (see the log)" % parts[1])
