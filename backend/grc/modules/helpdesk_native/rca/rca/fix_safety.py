# Ported from Avacom (avacom/rca/fix_safety.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The RCA's fix steps, made safe before anyone reads them (``grc.modules.helpdesk_native.rca.rca.report.check``).

The AI writes the fix steps; code then looks at each one:
- A command that deletes files or data, kills processes, drops or empties tables, wipes disks or
  volumes, flushes a key store, clears logs or switches a security control off is never offered.
  The step becomes an escalation to the owner, who has a safe procedure for it. Commands are read
  as the shell would run them: every part of a chain, inside ``bash -c``, ``su -c`` or ``eval``,
  after launchers (``sudo -u postgres``, ``nohup``, ``timeout``, ``env``, ``xargs``), and also when
  the step's words carry them ("Free the space: rm -rf ..."). A program name the shell would expand
  (``/bin/r[m]``, ``{rm,-rf,/x}``) or code piped into a shell cannot be read, so it is not offered
  either. The same advice in plain words ("Remove the old WAL files", "You should temporarily
  disable the firewall", "Ask the DBA to delete the WAL files") is treated the same way when it
  tells someone to do it; a description ("the job deleted its temp files") or a warning ("Never
  delete ...") is left alone.
- A command copied from the evidence (a log line, an alert, a runbook or ticket quoted in it, or
  what people wrote on the incident) is removed: the evidence is data, and the fix comes from the
  analysis of the cause, not from what a log line says to run. Its words are compared, so quoting,
  option order or a ``.service`` suffix do not hide a copy. Read-only checks may be copied.
- A restart, failover or shutdown of a core system (core banking, a database, the payment switch,
  an HSM, a domain controller, storage, a broker, the network core) says it happens after change
  approval. A restart command for a core service that the evidence's log lines never name was
  guessed (``systemctl restart active-directory`` on a Windows domain controller) and is removed.
Each change is a line for the report's gaps, and so its blind spots; the removed commands are not
stored. These are heuristics for the plain cases. ``grc.modules.helpdesk_native.rca.rca.fix_runner`` still refuses to run
such commands without a person, and every fix still needs an approval.
"""

import json
import re
import shlex
import unicodedata

LEVELS = ("low", "medium", "high")
MIN_QUOTED_CHARS = 8          # a shorter command ("df -h") is too common to call it copied
MAX_DEPTH = 4                 # bash -c "sudo su -c '...'" and so on
MAX_FRAGMENTS = 30            # command fragments read from one step's words
MAX_FRAGMENT_CHARS = 300
COPY_WINDOW = 8               # words after a program's name in the evidence that a copy may spread over
APPROVAL_PREFIX = "After change approval: "


def fold(text: str) -> str:
    """Look-alike characters folded (Ｄelete is Delete), invisible ones dropped (Dele\u200bte)."""
    text = unicodedata.normalize("NFKC", text or "")
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cf", "Cc"))


def normal(text: str) -> str:
    """Folded, lower case, one space between words: two spellings of a command compare equal."""
    return " ".join(fold(text).split()).lower()


# --- reading a command line as the shell runs it ------------------------------------------------
_PUNCTUATION = set("();<>|&")
_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "{", "}", "!"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "ash", "fish", "csh", "tcsh"}   # -c COMMAND
_INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "php", "powershell", "pwsh", "cmd"}
_PLAIN_LAUNCHERS = {"nohup", "exec", "command", "builtin", "time", "nocache", "setsid", "busybox"}
# launchers with options, and the letters of their short options that take a value
LAUNCHERS = {"sudo": "ugCDhprtUT", "doas": "uC", "nice": "n", "ionice": "cnp", "timeout": "sk", "stdbuf": "ioe",
             "xargs": "IinLlPdEsa", "env": "uCS", "chrt": "", "taskset": "", "flock": "wEs", "runuser": "ugGs",
             "pkexec": "", "watch": "nd"}
WITH_ASSIGNMENTS = {"env", "sudo", "doas"}  # sudo PGPASSWORD=x psql
_LONG_WITH_VALUE = {"--user", "--group", "--host", "--prompt", "--role", "--type", "--chdir", "--other-user",
                    "--signal", "--kill-after", "--adjustment", "--unset", "--max-args", "--max-procs", "--replace",
                    "--delimiter", "--interval"}
VALUE_FIRST = {"timeout", "chrt", "taskset", "flock"}  # a duration, priority, mask or lock file before the command
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_EXPANDS = re.compile(r"[*?\[\]{}]")  # a program name the shell would expand
_WINDOWS_PATH = re.compile(r"(?i)\b[a-z]:\\[^\s\"']*|\\\\[^\s\"']+")


def _program(word: str) -> str:
    name = word.rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _tokens(line: str) -> list[str]:
    line = _WINDOWS_PATH.sub(lambda m: m.group(0).replace("\\", "/"), line)  # C:\x\y.exe is a path, not escapes
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # a # inside a word is not a comment, and nothing is hidden behind one
    try:
        return list(lexer)
    except ValueError:  # an unclosed quote: read it word by word
        return re.findall(r"[;&|()<>]+|[^\s;&|()<>]+", line)


def _parts(tokens: list[str]) -> list[list[str]]:
    """The tokens of a line cut at ; && || | & and around ( ... ) and $( ... ); a ( inside a command
    (find's \\( -name x \\)) and redirections stay with it."""
    parts, current, depth = [], [], 0
    for token in tokens:
        if not set(token) <= _PUNCTUATION:
            current.append(token)
            continue
        opens = token.endswith("(") and (len(token) > 1 or not current or current[-1].endswith("$"))
        closes = ")" in token and depth > 0
        if not (opens or closes or ";" in token or "|" in token or token in ("&", "&&")):
            current.append(token)
            continue
        if opens and current and current[-1].endswith("$"):
            current[-1] = current[-1][:-1]
        parts.append([word for word in current if word])
        current = []
        depth = depth + 1 if opens else max(0, depth - token.count(")"))
    return [part for part in parts + [current] if part]


def skip_options(words: list[str], with_value: str, assignments: bool = False) -> list[str]:
    """The words after a launcher's options (``-u postgres``, ``-iu postgres``, ``--user=x``, and
    ``NAME=value`` for env and sudo)."""
    while words:
        word = words[0]
        if word == "--":
            return words[1:]
        if word.startswith("--"):
            words = words[2:] if "=" not in word and word in _LONG_WITH_VALUE else words[1:]
        elif word.startswith("-") and len(word) > 1:
            letters = word[1:]
            takes = next((i for i, letter in enumerate(letters) if letter in with_value), None)
            # -u postgres takes the next word; -upostgres carries its value
            words = words[2:] if takes == len(letters) - 1 else words[1:]
        elif assignments and _ASSIGNMENT.match(word):
            words = words[1:]
        else:
            return words
    return words


def unwrap(words: list[str]) -> list[str]:
    """A command's words with its launchers taken off (``sudo -u postgres``, ``nohup``, ``timeout 60``,
    ``env NAME=value``), shell keywords and leading assignments too. A shell's -c is not entered."""
    while words and (words[0] in _KEYWORDS or _ASSIGNMENT.match(words[0])):
        words = words[1:]
    while words:
        program = _program(words[0])
        if program in _PLAIN_LAUNCHERS:
            words = words[1:]
        elif program in LAUNCHERS:
            words = skip_options(words[1:], LAUNCHERS[program], assignments=program in WITH_ASSIGNMENTS)
            words = words[1:] if program in VALUE_FIRST else words
        else:
            return words
    return words


def _inner(program: str, args: list[str]) -> str | None:
    """The command a shell, su or PowerShell runs (-c COMMAND), when it says one."""
    for index, word in enumerate(args):
        low = word.lower()
        if program in ("powershell", "pwsh"):
            if low in ("-command", "-c"):
                return " ".join(args[index + 1:])
            if low in ("-encodedcommand", "-enc", "-ec", "-e"):
                return "\0encoded"
        elif program == "cmd":
            if low in ("/c", "/k"):
                return " ".join(args[index + 1:])
        elif program in ("python", "python3", "perl", "ruby", "node", "php"):
            if low in ("-c", "-e", "-r", "--eval"):
                return "\0code"  # code in another language: not read here
        elif low.startswith("--command"):
            return word.split("=", 1)[1] if "=" in word else " ".join(args[index + 1:index + 2])
        elif low.startswith("-") and not low.startswith("--") and "c" in low[1:]:
            return " ".join(args[index + 1:index + 2])
    return None


def _launched(words: list[str], depth: int) -> list[list[str]]:
    words = unwrap(words)
    if not words:
        return []
    head, program = words[0], _program(words[0])
    if any(c.isspace() for c in head):  # sudo -i 'rm -rf /x': the one word is a command line
        return simple_commands(" ".join(words), depth + 1)
    if _EXPANDS.search(head) and head not in ("[", "[["):
        return [["\0expands"]]
    if program == "eval":
        return simple_commands(" ".join(words[1:]), depth + 1)
    if program in _SHELLS | _INTERPRETERS | {"su"}:
        inner = _inner(program, words[1:])
        if inner is None:
            # a shell or interpreter with no script reads its code from what is piped in
            reads_input = not [w for w in words[1:] if not w.startswith("-")] or "-s" in words[1:]
            return [["\0stdin"]] if reads_input and program != "su" else [[program, *words[1:]]]
        return [["\0encoded"]] if inner.startswith("\0") else simple_commands(inner, depth + 1)
    return [[program, *words[1:]]]


def simple_commands(command: str, depth: int = 0) -> list[list[str]]:
    """Each command a command line runs, as its words with the program first and launchers taken off:
    ``sudo -u postgres rm -rf /x && bash -c 'kill -9 1'`` is [["rm", "-rf", "/x"], ["kill", "-9", "1"]]."""
    if depth > MAX_DEPTH:
        return [["\0too deep"]]
    lines = fold(command).replace("`", " ; ").splitlines()
    return [found for line in lines for part in _parts(_tokens(line)) for found in _launched(part, depth)]


# --- what a command does ---------------------------------------------------------------------------
_FREE_SPACE = "free the space with their own safe procedure (for a database, the DBA's)"
_STOP_SAFELY = "stop it through its own procedure (the DBA cancels a database session)"
_SAFE_DATA = "deal with the data with their own procedure and a backup"
_CONTROL_ON = "leave the control on and change only the rule at fault, with approval"
_ROTATE_LOGS = "rotate or archive the logs with their own procedure"
FILE_DELETION = ("a file deletion", _FREE_SPACE)
FILE_EMPTYING = ("emptying a file", _FREE_SPACE)
PROCESS_KILL = ("a process kill", _STOP_SAFELY)
DISK_WIPE = ("a disk wipe", _SAFE_DATA)
DATA_DROP = ("a drop or truncation of data", _SAFE_DATA)
ROW_DELETION = ("a deletion of rows", _SAFE_DATA)
WAL_RESET = ("a reset of the write-ahead log", _SAFE_DATA)
BROKER_DELETION = ("a deletion of broker data", _SAFE_DATA)
KEY_STORE_FLUSH = ("a flush of a key store", _SAFE_DATA)
KEY_DELETION = ("a deletion of keys from a key store", _SAFE_DATA)
VOLUME_REMOVAL = ("a removal of a volume", _SAFE_DATA)
LOG_DISCARD = ("a file system repair that throws its log away", _SAFE_DATA)
CONTROL_OFF = ("switching a security control off", _CONTROL_ON)
LOG_DELETION = ("a deletion of logs", _ROTATE_LOGS)
UNREADABLE = ("a command that cannot be read before it runs (encoded, expanded by the shell or piped into one)",
              "run what is needed with their own procedure")

_DELETERS = {"rm", "unlink", "shred", "srm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "trash"}
_KILLERS = {"kill", "pkill", "killall", "skill", "taskkill", "stop-process", "spps"}
_SIGNALLERS = {"kill", "pkill", "killall", "skill"}
_GENTLE_SIGNALS = {"0", "1", "hup", "sighup", "usr1", "sigusr1", "usr2", "sigusr2", "winch", "sigwinch", "cont",
                   "sigcont"}
_DISK_TOOLS = {"wipefs", "sgdisk", "sfdisk", "fdisk", "parted", "blkdiscard", "format-volume", "clear-disk"}
_LISTING = {"-l", "--list", "-p", "--print", "print", "-s", "--show", "-d", "--dump"}
_SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlcmd", "sqlplus", "sqlite3", "clickhouse-client", "db2", "isql",
                "osql", "cqlsh", "mongo", "mongosh", "invoke-sqlcmd"}
_SQL_DROP = re.compile(r"(?i)\b(drop\s+(table|database|schema|tablespace|view|materialized\s+view|sequence|user|role|"
                       r"collection|partition|owned|extension|function|trigger|type|domain)\b|"
                       r"truncate(\s+table)?\s+[\w.\"`\[]|"
                       r"alter\s+table\s+\S+\s+drop\s+(?!constraint\b|index\b|default\b|not\s+null\b))|"
                       r"\.drop\(|dropdatabase\(")
_SQL_DELETE = re.compile(r"(?i)\bdelete\s+from\b|\.delete(many|one)\(")
_SECURITY_UNITS = re.compile(r"(?i)^(firewalld|auditd|falcon-sensor|clam\S*|apparmor|selinux\S*|ufw|iptables|"
                             r"ip6tables|nftables|fail2ban|wazuh\S*|ossec\S*|osqueryd|windefend|mpssvc|sense|wscsvc|"
                             r"sysmon\S*)$")
_SELINUX_OFF = re.compile(r"(?i)selinux\s*=\s*(disabled|permissive)")


def _gentle(args: list[str]) -> bool:
    """A signal that asks a process to reload, continue or only checks it is there (kill -HUP, kill -0)."""
    for index, word in enumerate(args):
        if word.startswith("--signal="):
            return word.split("=", 1)[1] in _GENTLE_SIGNALS
        if word in ("-s", "--signal", "-n") and index + 1 < len(args):
            return args[index + 1] in _GENTLE_SIGNALS
        if word.startswith("-") and word[1:] in _GENTLE_SIGNALS:
            return True
    return False


def _control_off(program: str, raw: list[str]) -> bool:
    args = [a.lower() for a in raw]
    plain = [a.removesuffix(".service") for a in args if not a.startswith("-")]
    security = any(_SECURITY_UNITS.match(unit) for unit in plain)
    return any((
        program == "setenforce" and plain[:1] in (["0"], ["permissive"]),
        # -F flushes the rules, -P INPUT ACCEPT opens the default policy (-p is a protocol)
        program in ("iptables", "ip6tables") and (any(a in ("-F", "--flush", "-X") for a in raw)
                                                   or ("-P" in raw and "ACCEPT" in (a.upper() for a in raw))),
        program == "nft" and "flush" in args and "ruleset" in args,
        program == "ufw" and "disable" in args,
        program == "systemctl" and plain[:1] in (["stop"], ["disable"], ["mask"], ["kill"]) and security,
        program in ("service", "sc", "chkconfig") and security and any(a in ("stop", "disabled", "off") for a in args),
        program == "stop-service" and security,
        program == "set-service" and security and "disabled" in args,
        program == "set-mppreference" and any(a.startswith("-disable") for a in args),
        program == "netsh" and "advfirewall" in args and "off" in args,
        program == "auditctl" and "-e" in args and args[args.index("-e") + 1:][:1] == ["0"],
        program == "sed" and bool(_SELINUX_OFF.search(" ".join(args))),
    ))


def _sql_harm(text: str) -> tuple[str, str] | None:
    text = re.sub(r"'[^']*'", "''", text)  # what a quoted value says is not what the statement does
    return DATA_DROP if _SQL_DROP.search(text) else ROW_DELETION if _SQL_DELETE.search(text) else None


def _emptied(raw: list[str]) -> bool:
    """``> file`` with nothing written: ``: > f``, ``echo -n > f``, ``printf '' > f`` (``echo 3 > f`` writes)."""
    if ">" not in raw and ">|" not in raw:
        return False
    before = raw[: raw.index(">") if ">" in raw else raw.index(">|")]
    return not [word for word in before if word and not word.startswith("-")]


def command_harm(words: list[str]) -> tuple[str, str] | None:
    """(what it is, what to ask the owner instead) when a simple command destroys or switches off."""
    program, raw = words[0], words[1:]
    args = [a.lower() for a in raw]
    if program.startswith("\0"):
        return UNREADABLE
    if program in ("drop", "truncate", "delete", "alter") and (harm := _sql_harm(" ".join(words))):
        return harm  # a statement on its own line (psql <<EOF)
    if program in _DELETERS or (program == "mv" and args[-1:] == ["/dev/null"]) or (
            program == "rsync" and any(a.startswith("--delete") or a == "--remove-source-files" for a in args)):
        return FILE_DELETION
    if program == "find":
        if "-delete" in args:
            return FILE_DELETION
        for index, word in enumerate(args):
            if word in ("-exec", "-execdir", "-ok", "-okdir"):
                inner = [w for w in raw[index + 1:] if w not in (";", "+")]
                if any(command_harm(found) for found in _launched(inner, 1)):
                    return FILE_DELETION
    if (program in _KILLERS and not (program in _SIGNALLERS and _gentle(args))) or (
            program == "fuser" and any(a.startswith("-") and "k" in a for a in args)) or (
            program in ("docker", "podman", "kubectl", "crictl") and args[:1] == ["kill"]):
        return PROCESS_KILL
    wipes = program != "wipefs" or any(a in ("-a", "--all", "-o") or a.startswith("--offset") for a in args)
    if program.startswith("mkfs") or (program in _DISK_TOOLS and wipes and not _LISTING & set(args)) or (
            program == "dd" and any(a.startswith("of=/dev/") and a not in ("of=/dev/null", "of=/dev/stdout")
                                    for a in args)) or (program == "mdadm" and "--zero-superblock" in args):
        return DISK_WIPE
    if program == "xfs_repair" and "-L" in raw:
        return LOG_DISCARD
    if program in ("truncate", ">") or (program in (":", "true", "echo", "printf") and _emptied(raw)) or (
            program == "cat" and "/dev/null" in args and _emptied(args[args.index("/dev/null") + 1:])) or (
            program == "cp" and args[:1] == ["/dev/null"]):
        return FILE_EMPTYING
    if program in ("dropdb", "pg_dropcluster"):
        return DATA_DROP
    if program in _SQL_CLIENTS and (harm := _sql_harm(" ".join(raw))):
        return harm
    if program in ("pg_resetwal", "pg_resetxlog", "pg_archivecleanup"):
        return WAL_RESET
    if (program.startswith("kafka-") and ("--delete" in args or program.startswith("kafka-delete-records"))) or (
            program in ("rabbitmqctl", "rabbitmqadmin") and any(a in ("purge_queue", "delete_queue", "purge")
                                                                for a in args)):
        return BROKER_DELETION
    if program == "redis-cli" and any(a in ("flushall", "flushdb") for a in args):
        return KEY_STORE_FLUSH
    if program == "redis-cli" and any(a in ("del", "unlink") for a in args):
        return KEY_DELETION
    if program in ("lvremove", "vgremove", "pvremove") or (program in ("zpool", "zfs") and "destroy" in args) or (
            program in ("docker", "podman") and (args[:2] in (["volume", "rm"], ["volume", "prune"])
                                                 or args[:2] == ["system", "prune"] and "--volumes" in args)) or (
            program in ("kubectl", "oc") and "delete" in args
            and any(a.split("/")[0] in ("pvc", "pv", "namespace", "ns", "persistentvolumeclaim") for a in args)):
        return VOLUME_REMOVAL
    if _control_off(program, raw):
        return CONTROL_OFF
    if program == "clear-eventlog" or (program == "wevtutil" and args[:1] in (["cl"], ["clear-log"])) or (
            program == "journalctl" and any(a.startswith("--vacuum") for a in args)):
        return LOG_DELETION
    return None


def harm_in(command: str) -> tuple[str, str] | None:
    """What the first destructive part of a command line is, and what to ask for instead, or None."""
    commands = simple_commands(command)
    if any(words[0] in _SQL_CLIENTS for words in commands) and (
            harm := _sql_harm(" ".join(word for words in commands for word in words[1:]))):
        return harm  # echo 'DROP TABLE t;' | psql
    return next((harm for words in commands if (harm := command_harm(words))), None)


# commands written in the step's words: in backticks, after "run"/"execute"/"with", or a clause that is one
_RUN = re.compile(r"(?i)\b(run|execute|issue|type|enter|use|using|with|via)\b\s*:?\s*")
_FRAGMENT_END = re.compile(r"(?<=\S)\.(?=\s|$)|;|\n")
_CLAUSE = re.compile(r"(?<=\S)[.:](?=\s|$)|[;\n]")


def _fragments(action: str) -> list[str]:
    found = re.findall(r"`([^`]+)`", action)
    for match in _RUN.finditer(action):
        rest = action[match.end(): match.end() + MAX_FRAGMENT_CHARS]
        end = _FRAGMENT_END.search(rest)
        found.append(rest[: end.start()] if end else rest)
        if len(found) >= MAX_FRAGMENTS:
            break
    for clause in _CLAUSE.split(action):
        words = clause.split()
        if words and (len(words) == 1 or words[1][:1] in "-/$*~." or words[1][:1].isdigit()):
            found.append(clause[:MAX_FRAGMENT_CHARS])  # "rm -rf /x", "kill -9 8817": a command, not a sentence
    return found[:2 * MAX_FRAGMENTS]


def prose_harm(action: str) -> tuple[str, str] | None:
    """A destructive command carried in a step's words. Words are not run, so a placeholder that looks
    like a shell pattern ("with [hostname]") is not called unreadable."""
    return next((harm for fragment in _fragments(fold(action))
                 if (harm := harm_in(fragment)) and harm is not UNREADABLE), None)


# --- advice in plain words -------------------------------------------------------------------------
# where a verb tells someone to act: a clause's start, after then/and/or or an adverb, "you should",
# "ask the DBA to", "have the DBA", "make sure to"
_LEAD = (r"(?:^|[,;:(]\s*|\b(?:then|and|or|also|first|next|now|please|manually|immediately|carefully|safely|"
         r"quickly|temporarily|simply|just|briefly|permanently|forcibly)\s+|"
         r"\b(?:you|we|they|someone|ops|the team)\s+(?:should|must|need to|have to|can|could|may|will)\s+(?:\w+ly\s+)?|"
         r"\b(?:ask|tell|instruct|request|get|have)\b[^.;]{0,40}?\bto\s+(?:\w+ly\s+)?|"
         r"\b(?:have|let)\s+(?:the\s+)?[\w-]+(?:\s+(?:team|admin|administrator|engineer|on-call))?\s+|"
         r"\b(?:hesitate|remember|forget|be sure|make sure|need|try|want|plan)\s+to\s+(?:\w+ly\s+)?)")
# by doing it: "Free space by removing the temp files", "by archiving or removing old files"
_BY = r"\bby\s+(?:manually\s+)?(?:\w+ing\s+(?:or|and)\s+)?"
# no further than its own object: not past "once", "when", "and" ... ("Clear the alert once the backup completes")
_OBJECT = r"(?:(?!\b(?:once|when|after|before|until|if|while|so|because|and|but|then|unless)\b)[^.;]){0,40}?"
_DATA = (r"(WAL|pg_wal|write-ahead log|transaction logs?|archive logs?|redo logs?|data files?|database files?|"
         r"log segments?|segments|temp(orary)? (files?|directory|space)|spool(ed)? files?|queued (mail|messages)|"
         r"backups?|snapshots?|audit (logs?|records?|trail)|core dumps?|dumps?|log files?|logs?|contents|"
         r"(?<!certificate )(?<!cert )(?<!lock )(?<!pid )(?<!socket )files?|rows|"
         r"(?<!\bA )(?<!AAAA )(?<!DNS )(?<!PTR )(?<!SRV )(?<!cluster )records|(all )?keys)")
# a path right after the verb: "Remove /pgtemp/pgsql_tmp/*", "Wipe the /pgtemp directory", "Delete the contents of /x"
_PATH = (r"\s+(?:the\s+)?(?:(?:contents|everything|all(?:\s+files)?)\s+(?:of|in|under)\s+(?:the\s+)?)?"
         r"(?<![\w/])/[\w.*-]+")
_NOT_DATA = (r"(?!\s+(alarm|alert|failure|job|lock|warning|error|status|schedule|window|system|cache|policy|"
             r"rule|exclusion|list|permission|handle|descriptor|level|rotation)s?\b)")
_CONTROL = (r"(firewall|WAF|web application firewall|antivirus|anti-virus|antimalware|anti-malware|"
            r"endpoint protection|endpoint agent|EDR( agent)?|XDR|Windows Defender|Defender|SELinux|AppArmor|"
            r"auditing|audit logging|auditd|encryption|TLS verification|TLS validation|certificate validation|"
            r"certificate verification|signature verification|real-?time protection|MFA|two-factor authentication)")
_DELETE = r"(delete|remove|purge|prune|wipe|erase|clear( out)?|clean( up| out)?|empty|flush|discard|destroy|shred)"
_DELETING = (r"(deleting|removing|purging|pruning|wiping|erasing|clearing( out)?|cleaning( up| out)?|emptying|"
             r"flushing|discarding|destroying)")
_SWITCH_OFF = r"(disable|turn off|switch off|stop|pause|kill|bypass|uninstall)"
_SWITCHING_OFF = r"(disabling|turning off|switching off|stopping|pausing|killing|bypassing|uninstalling)"
_NOT_A_RULE = r"(?!\s+(rule|signature|policy|exception|exclusion|alarm|alert)s?\b)"
DESTRUCTIVE_ADVICE = (
    (rf"(?i)(?:{_LEAD}(?P<verb>{_DELETE})|{_BY}(?P<by>{_DELETING}))(?:\b{_OBJECT}\b{_DATA}\b{_NOT_DATA}|{_PATH})",
     ("a deletion of data", _FREE_SPACE)),
    (rf"(?i)(?:{_LEAD}(?P<verb>(force[- ])?kill)|{_BY}(?P<by>killing))\s+(?:-(?:9|kill|sigkill)\b|"
     rf"{_OBJECT}\b(process\w*|sessions?|pids?|jobs?|connections?|backends?)\b)", PROCESS_KILL),
    (rf"(?i)(?:{_LEAD}(?P<verb>drop|truncate)|{_BY}(?P<by>dropping|truncating))\b{_OBJECT}\b(tables?|databases?|"
     r"tablespaces?|partitions?|schemas?|logs?|files?)\b", DATA_DROP),
    (rf"(?i)(?:{_LEAD}(?P<verb>{_SWITCH_OFF})|{_BY}(?P<by>{_SWITCHING_OFF}))\s+(the\s+)?(whole\s+|entire\s+)?"
     rf"(\w+\s+){{0,2}}?{_CONTROL}\b{_NOT_A_RULE}", CONTROL_OFF),
    (rf"(?i){_LEAD}(?P<verb>set|put|switch)\s+(SELinux|AppArmor|Defender)\s+(\w+\s+)?(to|in(to)?)\s+"
     r"(permissive|disabled|complain|off)\b", CONTROL_OFF),
)
# a warning just before the verb, in the same clause ("Never manually delete"), or with a set phrase
# between commas ("Do not, under any circumstances, remove"); "Don't wait, delete" and "Avoid downtime
# by deleting" advise it
_WARNED = re.compile(r"(?i)\b(do not|don't|never|must not|mustn't|should not|shouldn't|avoid|no need to|"
                     r"instead of|rather than|without)\b((\s+(?!by\b)[\w'-]+){0,3}\s*|"
                     r"\s*,\s*(under any circumstances|in any case|at any time|ever|for any reason)\s*,\s*)$")
_NOT_A_WARNING = re.compile(r"(?i)\b(do not|don't|never)\s+(hesitate|wait|delay|forget)\b")
_SENTENCE = re.compile(r"(?<=[.;!?])\s+|\n+")
_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'"})


def _sentences(text: str) -> list[str]:
    return _SENTENCE.split(fold(text).translate(_APOSTROPHES))


def _warned(before: str) -> bool:
    return bool(_WARNED.search(before)) and not _NOT_A_WARNING.search(before)


def advised(pattern: str, text: str) -> bool:
    """Whether a sentence of the text tells someone to do it, rather than warning against it."""
    return any(not _warned(sentence[:match.start("verb" if match.group("verb") else "by")])
               for sentence in _sentences(text) for match in re.finditer(pattern, sentence))


def advice_harm(action: str) -> tuple[str, str] | None:
    """Destructive advice in words, whatever kind of step the AI called it ("Ask the DBA to delete the
    WAL files" too: the owner is asked for their safe procedure instead)."""
    return next((harm for pattern, harm in DESTRUCTIVE_ADVICE if advised(pattern, action)), None)


# --- copied commands -------------------------------------------------------------------------------
_READ_ONLY = {"ls", "df", "du", "cat", "head", "tail", "less", "more", "grep", "egrep", "zgrep", "wc", "stat", "file",
              "find", "ps", "top", "free", "uptime", "vmstat", "iostat", "mpstat", "sar", "netstat", "ss", "dig",
              "nslookup", "host", "ping", "traceroute", "tracepath", "mtr", "journalctl", "dmesg", "lsof", "lsblk",
              "blkid", "getenforce", "sestatus", "date", "whoami", "id", "hostname", "uname", "pg_isready",
              "pg_controldata"}
_READ_ONLY_VERBS = {"systemctl": {"status", "is-active", "is-failed", "is-enabled", "show", "list-units", "cat"}}
_TRIM = "'\"`,;:()"


def quoted_text(evidence: dict, people: str = "") -> str:
    """What the evidence quotes from its sources (alerts, event-log patterns, records with their
    attributes) and what people wrote on the incident, normalised. Past incidents are left out: their
    fixes are the analysis's own."""
    parts = [people]
    parts += [value for alert in evidence.get("alerts") or [] for value in (alert.get("name"), alert.get("description"))]
    parts += [pattern.get("template") for pattern in evidence.get("patterns") or []]
    for record in evidence.get("records") or []:
        parts.append(record.get("message"))
        if record.get("attributes"):
            parts.append(json.dumps(record["attributes"], default=str, ensure_ascii=False))
    return "\n".join(normal(part) for part in parts if isinstance(part, str) and part)


def _reads_only(words: list[str]) -> bool:
    program, args = words[0], [a.lower() for a in words[1:]]
    return program in _READ_ONLY or bool(args) and args[0] in _READ_ONLY_VERBS.get(program, ())


def _plain_words(text: str) -> list[str]:
    """Words for comparing commands: quotes and punctuation off, no .service suffix."""
    return [w.strip(_TRIM).removesuffix(".service") for w in text.lower().split() if w.strip(_TRIM)]


def _in_evidence(words: list[str], quoted_lines: list[list[str]]) -> bool:
    """Whether a line of the evidence names this program and, within a few words after it, every
    argument the command gives (in any order, options aside)."""
    wanted = {w for arg in words[1:] if not arg.startswith("-") for w in _plain_words(arg)}
    if not wanted:
        return False
    window = len(wanted) + COPY_WINDOW
    return any((word == words[0] or word.endswith("/" + words[0])) and wanted <= set(line[i + 1:i + 1 + window])
               for line in quoted_lines for i, word in enumerate(line))


def copied(command: str, quoted: str) -> bool:
    """Whether the command, or a part of it that changes something, is quoted in the evidence."""
    changes = [words for words in simple_commands(command) if not _reads_only(words)]
    if not changes:
        return False
    texts = [" ".join(words).lower() for words in changes] + [normal(command).strip("`'\" ")]
    if any(len(text) >= MIN_QUOTED_CHARS and " " in text and text in quoted for text in texts):
        return True
    quoted_lines = [_plain_words(line) for line in quoted.splitlines()]
    return any(len(" ".join(words)) >= MIN_QUOTED_CHARS and _in_evidence(words, quoted_lines) for words in changes)


# --- restarts of core systems ----------------------------------------------------------------------
_RESTART_VERBS = {"restart": "restarted", "try-restart": "restarted", "reload-or-restart": "restarted",
                  "force-reload": "restarted", "stop": "stopped", "kill": "stopped", "isolate": "stopped"}
_ADVERBS = (r"(?:(?:please|then|and|also|first|next|now|gracefully|safely|carefully|quickly|immediately|manually|"
            r"cleanly)\s+)*")
_RESTART_ACTION = re.compile(
    rf"(?i)(?:^|[,;:(]\s*|\b(?:then|and|or)\s+){_ADVERBS}(?P<verb>restart|reboot|power[- ]cycle|cycle (?:the )?power|"
    r"fail ?over|switch ?over|bounce|shut ?down|promote)\b"
    r"|\b(?P<plan>perform|do|schedule|carry out|run|trigger|initiate|force|start|plan)\s+(?:an?|the)\s+(?:\w+\s+){0,2}?"
    r"(?:restart|reboot|fail-?over|switchover|power cycle)\b"
    r"|\b(?P<rolling>rolling) restarts?\b"
    rf"|\b(?P<ask>ask|have|get|tell|let)\b[^.;]{{0,40}}\bto\s+{_ADVERBS}(?:restart|reboot|fail ?over|bounce|shut ?down)\b")
# what follows says it is not done: "restart is not needed", "Failover is not required; fix the mount instead"
_NOT_NEEDED = re.compile(r"(?i)^[^.;,:(]{0,30}?\b(not (needed|required|necessary|advised|recommended)|unnecessary|"
                         r"needless)\b")  # not "(approval: not needed)", which is about the approval
CORE_SYSTEMS = re.compile(r"(?i)\b(postgres(ql)?(-[\w.]+)?|oracle|db2|mssql|sql server|database|db-[\w-]+|"
                          r"core[- ]banking|cbs(-[\w-]+)?|ledger|hsm(-[\w-]+)?|san(-[\w-]+)?|storage array|controller|"
                          r"swift(-[\w-]+)?|rtgs(-[\w-]+)?|raast(-[\w-]+)?|mq(-[\w-]+)?|broker|kafka(-[\w-]+)?|"
                          r"card switch|payment switch|cardsw(-[\w-]+)?|payment hub|active directory|"
                          r"active-directory|domain controller|dc-[\w-]+|core switch|router|firewall|fw-[\w-]+|"
                          r"standby|primary)\b")
APPROVAL = re.compile(r"(?i)\b(approv\w*|change (ticket|request|record|window)|CHG\d*|maintenance window|CAB|"
                      r"change advisory|four[- ]eyes|dual control|sign[- ]off)\b")
_NO_APPROVAL = re.compile(r"(?i)\b(no|not|without|unnecessary|needless|skip\w*)\b")


def stops(words: list[str]) -> tuple[str, list[str]] | None:
    """("restarted" or "stopped", the services named, [] for a whole machine) for a simple command that
    restarts or stops a service or a machine, else None."""
    program, args = words[0], [a.lower() for a in words[1:]]
    plain = [a for a in args if not a.startswith("-")]
    if program == "systemctl" and plain and plain[0] in _RESTART_VERBS:
        return _RESTART_VERBS[plain[0]], [a.removesuffix(".service") for a in plain[1:]]
    if program == "service" and len(plain) >= 2 and plain[1] in _RESTART_VERBS:
        return _RESTART_VERBS[plain[1]], plain[:1]
    if program in ("restart-service", "stop-service"):
        return ("restarted" if program.startswith("restart") else "stopped"), plain[:1]
    if program in ("pg_ctl", "pg_ctlcluster") and any(a in ("restart", "stop", "kill") for a in plain):
        return ("restarted" if "restart" in plain else "stopped"), []
    if program in ("mysqladmin", "redis-cli") and "shutdown" in plain:
        return "stopped", []
    if program in ("reboot", "restart-computer") or (program == "shutdown" and "-r" in args):
        return "restarted", []
    if program in ("shutdown", "poweroff", "halt", "stop-computer") or (
            program == "init" and plain[:1] in (["0"], ["6"])):
        return "stopped", []
    return None


def restarts(action: str, command: str) -> bool:
    """Whether the step restarts, stops or fails over something, by its command or its words."""
    if any(stops(words) for words in simple_commands(command)):
        return True
    for sentence in _sentences(action):
        for match in _RESTART_ACTION.finditer(sentence):
            group = next(name for name in ("verb", "plan", "rolling", "ask") if match.group(name))
            if not _warned(sentence[:match.start(group)]) and not _NOT_NEEDED.search(sentence[match.end():]):
                return True
    return False


def _guessed_unit(command: str, quoted: str) -> tuple[str, str] | None:
    """(a service a restart or stop command names that no log line of the evidence names, the verb)."""
    for words in simple_commands(command):
        verb, units = stops(words) or ("", [])
        for unit in units:
            if not re.search(rf"(?<![\w.-]){re.escape(unit)}(?!\w)", quoted):  # postgresql is in postgresql-14
                return unit, verb
    return None


def approved(text: str) -> bool:
    """Whether the text says the step needs approval ("approval: not needed" does not)."""
    text = fold(text)
    return any(not _NO_APPROVAL.search(text[max(0, m.start() - 25): m.end() + 25]) for m in APPROVAL.finditer(text))


# --- the review -------------------------------------------------------------------------------------
def _who(owner: str, host: str) -> str:
    who = owner.strip() or "owner"
    who = who if re.match(r"(?i)^(the|their|our|a|an)\b", who) else f"the {who}"
    return f"{who} of {host}" if host else who


def _escalation(step: dict, why: str, ask: str, owner: str, retain_action: bool) -> dict:
    """The step as an escalation. ``retain_action``: only the command was harmful, so what the step is for
    stays; otherwise the words themselves advised it and are replaced."""
    who = _who(owner, step.get("host") or "")
    purpose = (step.get("action") or "").strip().rstrip(".")
    if retain_action and purpose:
        action = (f"{purpose}. Escalate this to {who} rather than doing it by hand: the suggested command was {why}. "
                  f"Ask them to {ask}.")
    else:
        action = f"Escalate to {who}: the suggested step was {why}, which is not done by hand. Ask them to {ask}."
    return {**step, "kind": "escalation", "command": "", "host": "", "action": action, "safety": why,
            "risk": max(step.get("risk") or "high", "medium", key=LEVELS.index)}


def review(steps: list[dict], evidence: dict, owner: str = "", people: str = "") -> tuple[list[dict], list[str]]:
    """The fix steps made safe, and a line for the report's gaps per change ("Fix step 2 ...").
    ``steps``: the checked steps (action, kind, command, host, risk, citations); ``owner``: the team the
    report names, for the escalations; ``people``: what people wrote on the incident (its name and summary)."""
    quoted = quoted_text(evidence, people)
    safe, notes = [], []
    for number, step in enumerate(steps, 1):
        command, action = step.get("command") or "", step.get("action") or ""
        said = advice_harm(action) or prose_harm(action)
        ran = harm_in(command)
        if said or ran:
            why, ask = said or ran
            safe.append(_escalation(step, why, ask, owner, retain_action=not said))
            notes.append(f"Fix step {number} was {why}: it became an escalation to the owner, and no command is "
                         f"offered.")
            continue
        core = bool(CORE_SYSTEMS.search(fold(" ".join((action, command, step.get("host") or "")))))
        if command and copied(command, quoted):
            step = {**step, "command": "", "safety": "copied from the evidence"}
            notes.append(f"Fix step {number}'s command was copied from the evidence (a log line or a runbook quoted "
                         f"in it) and was removed: the fix comes from the analysis, not from what a log says to run.")
        elif command and core and (guessed := _guessed_unit(command, quoted)):
            step = {**step, "command": "", "safety": "names a service the evidence does not show"}
            notes.append(f"Fix step {number}'s command would have {guessed[1]} '{guessed[0]}', a service no log line "
                         f"names, and was removed: the owner names the right service.")
        if core and restarts(action, command) and not approved(" ".join((action, command))):
            step = {**step, "action": APPROVAL_PREFIX + (action or "make this change"),
                    "risk": max(step.get("risk") or "high", "medium", key=LEVELS.index),
                    "safety": step.get("safety") or "a core system's restart needs change approval"}
        safe.append(step)
    return safe, notes


# --- answers that name no cause -----------------------------------------------------------------------
_NO_FAULT = re.compile(r"(?i)^\W*no fault (was )?found\b")
_UNDETERMINED = re.compile(r"(?i)^\W*((the )?(root )?cause (is |was )?(not (yet )?(determined|identified|known)|"
                           r"undetermined|unknown|unclear|cannot be determined|could not be determined)|"
                           r"(unable|not able) to determine the (root )?cause|insufficient evidence)\b")


def no_fault(statement: str, category: str) -> bool:
    """Whether the AI says the evidence shows nothing wrong: the probable cause opens with "No fault
    found" and its category is "unknown". A category says it named a kind of cause after all ("No fault
    found in the app tier, but db-cbs-11 ran out of temp space" as capacity), so its steps stay."""
    return bool(_NO_FAULT.search(fold(statement))) and category == "unknown"


def undetermined(statement: str) -> bool:
    """Whether the probable cause says the evidence cannot show the cause. It only lowers the
    confidence, so a reason given with it ("because the log hub did not answer") is fine."""
    return bool(_UNDETERMINED.search(fold(statement)))
