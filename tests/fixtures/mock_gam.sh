#!/bin/sh
# Mock `gam` binary for offline tests. Behavior is driven by the argument vector and env vars set by
# the test:
#   GAM_MOCK_FIXTURES  - directory holding the *.json fixtures to echo back
#   GAM_MOCK_REFRESH   - if set, simulate an OAuth token refresh by rewriting oauth2.txt in GAMCFGDIR
#   GAM_MOCK_ARGV_LOG  - if set, append every invocation's argv to this file (tests/helpers.py reads it)
#   GAM_MOCK_STATE     - if set, a directory where the mock keeps settings between calls the way GAM
#                        merges into them (`vacation`; the `gam_state` fixture). A number in its
#                        `new_account_lag` file makes each account `create user` makes "still being set
#                        up by Google" for that many per-user calls (signature, calendar subscribe, task
#                        list), each failing as it did live — see still_provisioning. (A file, not an env
#                        var: the runner passes gam only an allowlisted environment.)
#
# The mock must fail the way real GAM fails: one more permissive than GAM turns a live break into a
# green test (CLAUDE.md, "the mock lies"). So:
#   - every call except `version` must find the credentials materialized in $GAMCFGDIR;
#   - each write the app issues has a STRICT handler accepting only the argv shape the vendored grammar
#     (gamgui/resources/gam7/GamCommands.txt) allows for it, and failing a malformed one the way GAM
#     does a usage error (echo the command, "ERROR: ...", exit 2);
#   - anything unhandled FAILS. Add a handler for a new command; never make the catch-all succeed.
# Failure triggers, by argument substring: *missing*/*nonexistent* -> "Does not exist" for the user,
# group, calendar, event or delegate; *exists* -> "Create Failed: Duplicate" on create, and "already exists" on a
# delegate add;
# plus USERLIMIT (no license left for a new account), SENDFAIL, SUBFAIL, CONFLICT409,
# FAILME, OWNACL, SWEEPFAIL, SWEEPBENIGN, SWEEPMIXED, SWEEPSLOW, SIGNOUTFAIL, FWDFAIL (see each handler). The stderr wording
# and exit codes are GAM7's shape (2 usage error, 50 action failed, 51 action not performed, 56 does
# not exist) written from its source conventions, not captured from a tenant — only a live capture
# (plan Phase 8) proves them.
#
# The per-user reads (info user, show vacation/signature, print delegates, print groups member, user
# print calendaracls) answer for THAT user: each fixture user (tests/fixtures/print_users.json) has
# different data, and an address that isn't a user fails as GAM fails. Answering Alice's data for
# anyone let five wrong-target reads pass the whole suite (failure-log 2026-09-23).

set -eu

if [ -n "${GAM_MOCK_ARGV_LOG:-}" ]; then
  # NUL-separated (argv can't contain NUL): the arg count, then each arg.
  printf '%s\0' "$#" "$@" >> "$GAM_MOCK_ARGV_LOG"
fi

ARGS="$*"

# GAM 7.56.00's main() refuses an argument wrapped in curly (smart) quotes, or opening one it never closes, before it reads
# gam.cfg or does anything (findCurlyQuotedArgument; “ and ‘ close with ” and ’, which also close themselves). A value that
# only contains a quotation passes. USAGE_ERROR_RC, nothing on stdout.
for a in "$@"; do
  case "$a" in “*) c='”' ;; ”*) c='”' ;; ‘*) c='’' ;; ’*) c='’' ;; *) continue ;; esac
  case "$a" in “*) rest="${a#“}" ;; ”*) rest="${a#”}" ;; ‘*) rest="${a#‘}" ;; ’*) rest="${a#’}" ;; esac
  case "$a" in *”|*’) bad=1 ;; *) case "$rest" in *"$c"*) bad=0 ;; *) bad=1 ;; esac ;; esac
  if [ "$bad" = 1 ]; then
    printf 'ERROR: The argument >>>%s<<< is quoted with curly (smart) quotes, which are not recognized as quotes; retype them as straight quotes " or '"'"'\n' "$a" 1>&2
    exit 2
  fi
done

# GAM finds no gam.cfg in the private GAMCFGDIR the runner hands it per call, so it initializes one and says so on
# stdout, before any command (_writeGamCfgFile, Act.INITIALIZE). Every read comes through the runner's strip of this.
if [ -n "${GAMCFGDIR:-}" ]; then
  printf 'Created: %s/gamcache\nConfig File: %s/gam.cfg, Initialized\n' "$GAMCFGDIR" "$GAMCFGDIR"
fi

usage_error() {  # GAM's usage error (usageErrorExit): the command line, the reason, where help is; USAGE_ERROR_RC
  printf 'Command: gam %s\n\nERROR: %s\n' "$ARGS" "$1" 1>&2
  printf 'Help: Syntax in file %s/GamCommands.txt\nHelp: Documentation is at https://github.com/GAM-team/GAM/wiki\n' \
    "$(dirname "$0")" 1>&2
  exit 2
}
missing_arg() { usage_error "Missing argument: Expected <$1>"; }
empty_arg() { usage_error "Empty argument: Expected <Non-empty $1>"; }
invalid_arg() { usage_error "Invalid argument: $1"; }
invalid_choice() { usage_error "Invalid choice ($1): Expected <$2>"; }
does_not_exist() {  # <entity> <name>; ENTITY_DOES_NOT_EXIST_RC (entityDoesNotExistWarning, a per-entity loop)
  printf '%s: %s, Does not exist\n' "$1" "$2" 1>&2
  exit 56
}
does_not_exist_exit() {  # <entity> <name>: a lookup that ends the command (entityDoesNotExistExit): the command
  # line first, as a usage error has it (the bad argument's >>>marking<<< isn't modelled), then the error
  printf 'Command: gam %s\n\nERROR: %s: %s, Does not exist\n' "$ARGS" "$1" "$2" 1>&2
  exit 56
}
check_exists() {  # <entity> <name>: the *missing*/*nonexistent* trigger
  case "$2" in *missing*|*nonexistent*) does_not_exist "$1" "$2" ;; esac
}

in_directory() { grep -qF "\"primaryEmail\": \"$1\"" "$GAM_MOCK_FIXTURES/print_users.json"; }

# GAM writes every CSV in its setDialect: quotes doubled AND a backslash escape character (unless
# csv_output_no_escape_char, off by default), so a backslash is written doubled and a quote inside a JSON
# string comes out as \\"". The mock writes the same bytes, or a reader without the escape character passes
# here and drops rows live (failure log 2026-10-30). tests/test_gam_csv_dialect.py holds gam_cell to
# Python's csv writer in GAM's dialect. A value here is one line; one with CR or LF isn't modelled.
CR=$(printf '\r')
gam_cell() {  # <value>: one CSV field as GAM writes it
  # GAM's dialect (Python's csv writer: doubled quotes, a backslash escape character): a field holding a delimiter, a
  # quote or a line break is quoted, its line breaks written as they are (a stored signature, roadmap 4.1). The `x`
  # rides through sed so `$(…)` keeps the value's own trailing newline, whatever sed does with the last line.
  escaped=$(printf '%sx' "$1" | LC_ALL=C sed -e 's/\\/\\\\/g' -e 's/"/""/g'); escaped=${escaped%x}
  case "$1" in *[,\"]*|*"$CR"*|*'
'*) printf '"%s"' "$escaped" ;; *) printf '%s' "$escaped" ;; esac
}
gam_row() {  # <value>...: one CSV row as GAM writes it
  separator=""
  for value in "$@"; do printf '%s' "$separator"; gam_cell "$value"; separator=","; done
  printf '\n'
}
json_opt() {  # <key> <json line>: a top-level string value, or "" when the record has none
  printf '%s' "$2" | sed -n "s/.*\"$1\": \"\([^\"\\\\]*\)\".*/\1/p"
}
json_text() {  # <key> <json line>: a top-level string value holding no quote or backslash (an address, an ID)
  found=$(printf '%s' "$2" | sed -n "s/.*\"$1\": \"\([^\"\\\\]*\)\".*/\1/p")
  [ -n "$found" ] || { echo "ERROR: mock: no $1 in a data line" 1>&2; exit 2; }
  printf '%s' "$found"
}
# `print … formatjson` (GAM's SetJSONTitles): a header of the key columns and `JSON`, then per record its key
# values and the record. A data file holds one JSON record per line.
print_formatjson() {  # <key columns, space-separated> <data file>
  pf_keys=$1; pf_file=$2
  printf '%s,JSON\n' "$(printf '%s' "$pf_keys" | tr ' ' ',')"
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    set --
    for key in $pf_keys; do set -- "$@" "$(json_text "$key" "$record")"; done
    gam_row "$@" "$record"
  done < "$GAM_MOCK_FIXTURES/$pf_file"
}
rows_with() {  # <data file> <value>...: each record in the file with those key values before it
  rw_file=$1; shift
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    gam_row "$@" "$record"
  done < "$GAM_MOCK_FIXTURES/$rw_file"
}
# A read shape no handler models is refused, never answered in a guessed one (NDJSON once passed every test here,
# and GAM never prints it).
not_modelled() { echo "ERROR: mock: $1 isn't modelled" 1>&2; exit 2; }
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
# The users listed, as writeGotMessage writes them: each page's running count after a CR on one line, the last the total. A real
# page is 500 users; here the first is one, so every read of this line meets more than one page.
got_users() { [ "$1" -le 1 ] || printf '\rGot 1 User...' 1>&2; printf '\rGot %s Users...\r\n' "$1" 1>&2; }
json_quote() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
# Under GAM_MOCK_STATE, an account `create user` made is a user from then on. So is anyone a group fixture lists as
# a member: the directory fixture holds three users, but those members are accounts GAM can act as too.
was_created() { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/created/$1" ]; }
group_member() { cat "$GAM_MOCK_FIXTURES/group_members.json" "$GAM_MOCK_FIXTURES/group_members_allhands.json" | grep -qF "\"email\": \"$1\""; }
calendar_owner() {  # <calendar id>
  key=$(lower "$1")
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/calendar_owner/$key" ]; then cat "$GAM_MOCK_STATE/calendar_owner/$key"; return 0; fi
  file=$(grep -ilF "\"id\": \"$key\"" "$GAM_MOCK_FIXTURES"/user_owned_calendars/*.json 2>/dev/null | head -n 1)
  [ -n "$file" ] || return 0
  file=${file##*/}; file=${file%.json}; printf '%s' "${file%.hidden}"
}
known_user() { in_directory "$1" || was_created "$1" || group_member "$1"; }
is_group() { grep -qF "\"email\": \"$1\"" "$GAM_MOCK_FIXTURES/groups.json"; }   # <address, lowercased>
# A calendar ACL scope as Google keeps it: GAM reads a bare address as a PERSON's rule (user:<address>),
# even when the address is a group's, so such a rule gives the group's members nothing.
acl_rule() {  # <scope>
  r=$(lower "$1")
  case "$r" in user:*|group:*|domain|domain:*|default) printf '%s' "$r" ;; *) printf 'user:%s' "$r" ;; esac
}
member_of() {  # <user, lowercased> <group, lowercased>
  is_group "$2" || return 1
  case "$2" in
    allhands@example.com) mf=group_members_allhands.json ;;
    empty-group@example.com) return 1 ;;
    *) mf=group_members.json ;;
  esac
  grep -qiF "\"email\": \"$1\"" "$GAM_MOCK_FIXTURES/$mf"
}
acl_lets() {  # <user, lowercased> <a calendar's kept rules>: does any rule give this person access?
  while IFS= read -r rule || [ -n "$rule" ]; do
    case "$rule" in
      default|domain|"domain:${1#*@}"|"user:$1") return 0 ;;
      group:*) member_of "$1" "${rule#group:}" && return 0 ;;
    esac
  done < "$2"
  return 1
}
# A per-user Gmail/Calendar command acts AS the user, so GAM first needs a token for that address. For
# one that isn't a user the token request fails, and GAM reports the token endpoint's words against it
# (handleOAuthTokenError -> entityActionFailedWarning, ACTION_FAILED_RC; read from the vendored build).
# The error is a SOFT one in a per-account loop (handleOAuthTokenError(e, softErrors=True): the warning, rc 50, `continue`),
# so a print read whose loop ends in csvPF.writeCSVfile still writes its titles: <titles>, when given, is that header on
# stdout (printShowDelegates and printShowForwardingAddresses at 7.52.04). With todrive that header is what GAM uploads.
not_a_user() {  # <address> <Show|Print> [<titles>]
  printf 'User: %s, User:, %s Failed: invalid_grant: Invalid email or User ID\n' "$1" "$2" 1>&2
  if [ -n "${3:-}" ]; then printf '%s\n' "$3"; fi
  exit 50
}
need_user() {  # <address> <Show|Print> [<titles>]: a fixture-directory user, or one the mock keeps state for
  known_user "$(lower "$1")" && return 0
  if [ -n "${GAM_MOCK_STATE:-}" ] && { [ -e "$GAM_MOCK_STATE/vacation/$1" ] || [ -e "$GAM_MOCK_STATE/delegates/$1" ]; }; then
    return 0
  fi
  not_a_user "$1" "$2" "${3:-}"
}
# A just-created account Google hasn't finished setting up. Live, 2026-09-30, a signature set 1 s after
# `create user` failed "User: x, User Set Failed: access_denied: Requested client not authorized"
# (exit 50) and a calendar subscribe 7 s after it "User: x, Calendar Service/App not enabled" (exit
# 73); both succeed once Google catches up. `create user` arms $GAM_MOCK_STATE/new_account_lag of them.
still_provisioning() {  # <user>: true, one fewer left, while the account is still being set up
  f="${GAM_MOCK_STATE:-}/provisioning/$1"
  { [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$f" ]; } || return 1
  n=$(cat "$f")
  if [ "$n" -le 1 ]; then rm -f "$f"; else echo $((n - 1)) > "$f"; fi
  return 0
}
not_ready_token() {  # <user> <Entity Action>: Google won't issue a token to act as the new account yet
  printf 'User: %s, %s Failed: access_denied: Requested client not authorized\n' "$1" "$2" 1>&2
  exit 50
}
canned_delegates() {  # <user>: each fixture user's own mail delegates, one per line
  case "$1" in
    alice@example.com) printf 'assistant@example.com\nbackup@example.com\n' ;;
    carol@example.com) printf 'helpdesk@example.com\n' ;;
  esac
}
delegates_of() {  # <user>: the current list — with GAM_MOCK_STATE, the stored one once a write touched it
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/delegates/$1" ]; then
    cat "$GAM_MOCK_STATE/delegates/$1"
  else
    canned_delegates "$1"
  fi
}
has_delegate() { delegates_of "$1" | grep -qixF -- "$2"; }   # Gmail compares addresses case-insensitively
# `todrive <ToDriveAttribute>*` (grammar 657) after a print/report read: only the shape the Builder emits
# (GAMCommands.todrive_args) — `todrive [tdtitle <String>] tdnobrowser true tdnoemail true`, in that order, last on
# the line. GAM (CSVPrintFile.GetTodriveParameters at 7.52.04) reads tdtitle with minLen=0, so an empty title is
# taken; tdnobrowser/tdnoemail with getBoolean. No tduser, tdshare, tdalert or tdnotify: the app never sends them.
todrive_tail() {
  if [ "${1:-}" = "tdtitle" ]; then need_value $# "String"; shift 2; fi
  [ "${1:-}" = "tdnobrowser" ] || invalid_arg "${1:-todrive}"
  [ "${2:-}" = "true" ] || invalid_arg "${2:-tdnobrowser}"
  [ "${3:-}" = "tdnoemail" ] || invalid_arg "${3:-tdnobrowser}"
  [ "${4:-}" = "true" ] || invalid_arg "${4:-tdnoemail}"
  [ $# -eq 4 ] || invalid_arg "$5"
}
# A delegated scope the simulated tenant has NOT authorized for the service account: listed, one per line, in
# GAM_MOCK_STATE/dwd_missing. Both `check serviceaccount` and a todrive upload read it, so they agree as on a tenant.
dwd_missing() { [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/dwd_missing" ] && grep -qxF -- "$1" "$GAM_MOCK_STATE/dwd_missing"; }
# GAM's writeCSVToDrive (7.52.04), after the read wrote its table: the CSV goes to a new file in the admin's Drive
# (_getAdminEmail: oauth2.txt's address), made by the service account acting as the admin. Its Drive token refused ->
# "User: <admin>, Drive API v3 Service/App not enabled" (handleOAuthTokenError -> userServiceNotEnabledWarning), 73,
# nothing made. Then files.create (a Sheet, converted from the CSV). Its Sheets token refused -> the file is made, but
# GAM returns before printing its link: "User: <admin>, Sheets API Service/App not enabled", 73. Otherwise
# "Data uploaded to Drive File:" and the file's webViewLink on stdout (printKeyValueList), and the read's own exit
# code stands (setSysExitRC; a warning exit uploads all the same). The CSV is never printed. Each file made is
# listed in GAM_MOCK_STATE/drive_files as <id> TAB <title> TAB <rows>.
todrive_upload() {  # <read exit code> <title> <the read's CSV>
  td_admin=$(sed -n 's/.*"email": *"\([^"]*\)".*/\1/p' "$GAMCFGDIR/oauth2.txt" | head -n 1)
  if dwd_missing "https://www.googleapis.com/auth/drive"; then
    printf 'User: %s, Drive API v3 Service/App not enabled\n' "$td_admin" 1>&2
    exit 73
  fi
  # GAM_MOCK_STATE/drive_full: files.create refused (storageQuotaExceeded) -> entityActionFailedWarning after
  # Act.Set(Act.CREATE): "Drive Folder: root, Create Failed: <Google's words>", 50, nothing made. The words are Google's,
  # approximate here.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/drive_full" ]; then
    printf "Drive Folder: root, Create Failed: The user's Drive storage quota has been exceeded.\n" 1>&2
    exit 50
  fi
  td_name=${2:-example.com - mock}
  td_id="1MockSheet$(printf '%s' "$td_name" | cksum | cut -d' ' -f1)"
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    printf '%s\t%s\t%s\n' "$td_id" "$td_name" "$(($(printf '%s\n' "$3" | wc -l) - 1))" >> "$GAM_MOCK_STATE/drive_files"
  fi
  if dwd_missing "https://www.googleapis.com/auth/spreadsheets"; then
    printf 'User: %s, Sheets API Service/App not enabled\n' "$td_admin" 1>&2
    exit 73
  fi
  # GAM_MOCK_STATE/sheets_fail: the Sheets token is had, but spreadsheets.get/batchUpdate is refused -> todriveCSVErrorExit:
  # "ERROR: User: <admin>, Drive File ID: <id>, Not Created: <why>" (Act.NotPerformed of CREATE), 50, the file made.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/sheets_fail" ]; then
    printf '\nERROR: User: %s, Drive File ID: %s, Not Created: Requested entity was not found.\n' "$td_admin" "$td_id" 1>&2
    exit 50
  fi
  printf 'Data uploaded to Drive File:\nhttps://docs.google.com/spreadsheets/d/%s/edit?usp=drivesdk\n' "$td_id"
  exit "$1"
}

is_bool() { case "${1:-}" in true|on|yes|enabled|1|false|off|no|disabled|0) return 0 ;; esac; return 1; }
bool_word() { case "$1" in true|on|yes|enabled|1) echo True ;; *) echo False ;; esac; }   # as GAM shows it
need_bool() {
  [ -n "${1:-}" ] || missing_arg "Boolean"
  is_bool "$1" || invalid_choice "$1" "true|on|yes|enabled|1|false|off|no|disabled|0"
}
need_value() { [ "$1" -ge 2 ] || missing_arg "$2"; }  # <remaining-arg-count> <what>: a keyword's value
need_date() {  # <Date> ::= YYYY-MM-DD | (+|-)N(d|w|y) | never | today
  case "${1:-}" in
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]|[+-][0-9]*[dwy]|never|today) ;;
    "") missing_arg "Date" ;;
    *) usage_error "Invalid date ($1): Expected <YYYY-MM-DD>" ;;
  esac
}
ACL_ROLES="editor|freebusy|freebusyreader|owner|reader|writer|writerwithoutprivateaccess|none"
is_acl_role() { case "${1:-}" in editor|freebusy|freebusyreader|owner|reader|writer|writerwithoutprivateaccess|none) return 0 ;; esac; return 1; }
need_acl_role() {
  [ -n "${1:-}" ] || missing_arg "CalendarACLRole"
  is_acl_role "$1" || invalid_choice "$1" "$ACL_ROLES"
}
# [sendnotifications <Boolean>] — the only thing an ACL add may carry after its scope.
acl_notify_tail() {
  if [ $# -eq 0 ]; then return 0; fi
  [ "$1" = "sendnotifications" ] || invalid_arg "$1"
  need_bool "${2:-}"
  [ $# -eq 2 ] || invalid_arg "$3"
}

case "${1:-}" in
  version)
    echo "GAM 7.57.04 - mock"
    exit 0
    ;;
esac

# Every other call is authenticated: GamGUI must have materialized the Keychain credentials into a
# private per-call GAMCFGDIR (never ~/.gam), and GAM can't act without its credential files. The exit
# codes are the build's (OAUTH2SERVICE_JSON_REQUIRED_RC and OAUTH2_TXT_REQUIRED_RC, both 16; they were
# once a guessed 12); the wording is approximate.
if [ -z "${GAMCFGDIR:-}" ]; then
  echo "ERROR: mock: GAMCFGDIR is not set - an authenticated call escaped the ephemeral config" 1>&2
  exit 2
fi
if [ ! -s "$GAMCFGDIR/oauth2service.json" ]; then
  printf 'ERROR: Service Account OAuth2 File: %s, Does not exist\n' "$GAMCFGDIR/oauth2service.json" 1>&2
  exit 16
fi
if [ ! -s "$GAMCFGDIR/oauth2.txt" ]; then
  printf 'ERROR: Client OAuth2 File: %s, Does not exist\nPlease run: gam oauth create\n' "$GAMCFGDIR/oauth2.txt" 1>&2
  exit 16
fi
# GAM rewrites oauth2.txt whenever it refreshes the access token, on any authenticated call.
if [ -n "${GAM_MOCK_REFRESH:-}" ]; then
  printf 'refreshed-token-payload\n' > "$GAMCFGDIR/oauth2.txt"
fi

# GAM's loops over standard input (roadmap 5.4's signature fast path): `csv - … gam user ~User signature ~signature html`
# and `file - print signature`. mock_gam_loops.py does GAM's looping and runs this mock once per row or person, so the
# strict one-person handlers below answer each; any other `csv` or `file -` shape is refused there.
if [ "${1:-}" = "csv" ] || [ "${1:-}" = "config" ] || { [ "${1:-}" = "file" ] && [ "${2:-}" = "-" ]; }; then
  exec python3 "$(dirname "$0")/mock_gam_loops.py" "$0" "$@"
fi

case "${1:-}" in
  MOCKFAIL)
    # MOCKFAIL <kind> -> emit a representative stderr line and exit non-zero.
    case "${2:-unknown}" in
      notfound) echo "ERROR: 404: Entity User does not exist - notFound" 1>&2 ;;
      scope)    echo "ERROR: 403: Request had insufficient authentication scopes" 1>&2 ;;
      rate)     echo "ERROR: 429: userRateLimitExceeded - rate limit" 1>&2 ;;
      auth)     echo "ERROR: invalid_grant: Token has been expired or revoked" 1>&2 ;;
      *)        echo "ERROR: something unexpected happened" 1>&2 ;;
    esac
    exit 1
    ;;
  MOCKSLEEP)
    # MOCKSLEEP <seconds> [pidfile] -> a call that hangs (a stalled API request), so the runner's
    # timeout/kill path runs. exec keeps this PID, so the pidfile names the process that must die.
    if [ -n "${3:-}" ]; then echo "$$" > "$3"; fi
    exec sleep "${2:-30}"
    ;;
esac

# A read may end in `todrive …` (the Builder's export to a Sheet). Only a print/report read takes it — the
# grammar's info/show/check lines have none, and the `info user`/`check serviceaccount` handlers ignore
# trailing words, so it is refused here. Check its attributes, run the read as without them, and then do
# what GAM does with its table (todrive_upload): the CSV is uploaded, never printed. A read that stopped
# before writing its table (nothing on stdout) uploads nothing and exits as it did. A write is left to its
# strict handler.
case "${1:-}:${3:-}" in
  print:*|report:*|*:print) td_read=print ;;
  info:*|*:show|*:check) td_read=other ;;
  *) td_read="" ;;
esac
if [ -n "$td_read" ]; then
  td=0; i=0
  for a in "$@"; do i=$((i + 1)); if [ "$a" = "todrive" ]; then td=$i; break; fi; done
  if [ "$td" -gt 0 ]; then
    [ "$td_read" = print ] || invalid_arg todrive
    ( shift "$td"; todrive_tail "$@" ) || exit $?
    i=0; td_title=""; prev=""
    for a in "$@"; do   # keep the words before `todrive` (the list was expanded before the loop)
      i=$((i + 1))
      [ "$i" -gt 1 ] || set --
      if [ "$i" -eq $((td + 2)) ] && [ "$prev" = tdtitle ]; then td_title=$a; fi
      prev=$a
      [ "$i" -ge "$td" ] || set -- "$@" "$a"
    done
    # The read itself, as a call of its own (not logged twice: the argv log holds the call the app made).
    # `|| …`: under set -eu a failed $(...) assignment exits the mock, and GAM uploads a table its read printed before a
    # warning exit (the code stands); grep -v finding no line is no failure either.
    td_rc=0; td_csv=$(GAM_MOCK_ARGV_LOG='' "$0" "$@") || td_rc=$?
    td_csv=$(printf '%s\n' "$td_csv" | grep -v -F -- "$GAMCFGDIR") || true   # its own config banner: printed once, above
    [ -n "$td_csv" ] || exit "$td_rc"
    todrive_upload "$td_rc" "$td_title" "$td_csv"
  fi
fi

# Read commands -> echo the matching fixture.
# The org unit tree (roadmap 4.2): the fixture users' units and two more. GAM_MOCK_STATE/no_org_units is a tenant with
# none below the root (the operator's), GAM_MOCK_STATE/org_units_refused a read Google refused, GAM_MOCK_STATE/org_units_notice
# a line GAM printed on stdout before the titles (as it prints a config banner there). The writes below read the same tree:
# with no_org_units only the root exists for them too.
org_units() {
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/no_org_units" ]; then return 0; fi
  printf '/Sales\n/Sales/West\n/Staff\n/Students\n'
}
is_org_unit() { [ "$1" = "/" ] || org_units | grep -qxF -- "$1"; }
# `gam print orgs fields <OrgUnitFieldNameList>` (doPrintOrgs, read from the vendored build): plain CSV, no formatjson, the
# root never a row. With no unit below the root `_getOrgUnits` gives [] and GAM still writes the titles; when the read
# fails it gives None and GAM writes nothing (the error and its code come first).
if [ "${1:-}" = "print" ] && { [ "${2:-}" = "orgs" ] || [ "${2:-}" = "ous" ]; } && [ $# -eq 2 ]; then
  # Bare (a named report, plan F7a): doPrintOrgs' default titles orgUnitPath,orgUnitId,name,parentOrgUnitId, every unit
  # below the root, the root never a row (type all, no showparent). GAM_MOCK_STATE/orgs_failed is orgunits.list failing
  # with backendError: "Organizational Unit: /, Failed: Does not exist", exit 50, and no CSV at all (doPrintOrgs returns).
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/org_units_refused" ]; then
    printf "\nERROR: Not Authorized to access this resource/api\n" 1>&2; exit 12
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/orgs_failed" ]; then
    printf 'Organizational Unit: /, Failed: Does not exist\n' 1>&2; exit 50
  fi
  echo "orgUnitPath,orgUnitId,name,parentOrgUnitId"
  n=0
  for path in $(org_units); do
    n=$((n + 1)); parent=${path%/*}
    gam_row "$path" "id:03ph8a2z$n" "${path##*/}" "id:03ph8a2z$( [ -n "$parent" ] && org_units | grep -nxF -- "$parent" | cut -d: -f1 || echo 0)"
  done
  exit 0
fi
if [ "${1:-}" = "print" ] && { [ "${2:-}" = "orgs" ] || [ "${2:-}" = "ous" ]; }; then
  [ "${3:-}" = "fields" ] && [ $# -eq 4 ] || not_modelled "print orgs without exactly one fields list"
  [ "$(lower "$4")" = "orgunitpath,name,description" ] || not_modelled "print orgs fields $4"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/org_units_refused" ]; then
    printf "\nERROR: Not Authorized to access this resource/api\n" 1>&2; exit 12
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/org_units_notice" ]; then echo "A notice GAM printed"; fi
  echo "orgUnitPath,name,description"
  if [ -z "${GAM_MOCK_STATE:-}" ] || [ ! -e "$GAM_MOCK_STATE/no_org_units" ]; then
    for path in $(org_units); do gam_row "$path" "${path##*/}" ""; done
  fi
  exit 0
fi

org_path() {  # getOrgUnitItem: `root` is the top-level unit, anything else is made absolute
  case "$1" in root) printf '/' ;; /*) printf '%s' "$1" ;; *) printf '/%s' "$1" ;; esac
}
has_units_below() { org_units | awk -v p="$1/" 'index($0, p) == 1 { f = 1 } END { exit !f }'; }
moved_into() {  # <path>: a user the mock's move put there (GAM_MOCK_STATE/moved/<user> holds the unit)
  [ -n "${GAM_MOCK_STATE:-}" ] && [ -d "$GAM_MOCK_STATE/moved" ] && grep -rqxF -- "$1" "$GAM_MOCK_STATE/moved"
}
org_failed() {  # <path> <action> <reason>: entityActionFailedWarning, ACTION_FAILED_RC. Wording approximate.
  printf 'Organizational Unit: %s, %s Failed: %s\n' "$1" "$2" "$3" 1>&2
  exit 50
}
# `gam update org <OrgUnitItem> name <String>` (_doUpdateOrgs): the name is a getString, never empty; Google refuses a unit
# it can't find, a name with a `/` (invalidOrgunitName), and a name a sibling already has. The root has no name to change.
if [ "${1:-}" = "update" ] && { [ "${2:-}" = "org" ] || [ "${2:-}" = "ou" ]; } && [ "${4:-}" = "name" ]; then
  [ -n "${3:-}" ] || missing_arg "OrgUnitItem"
  [ $# -eq 5 ] || not_modelled "update org with more than a name"
  [ -n "$5" ] || empty_arg "String"
  ou=$(org_path "$3")
  [ "$ou" != "/" ] || org_failed "$ou" "Update" "Invalid Org Unit"
  is_org_unit "$ou" || org_failed "$ou" "Update" "Does not exist"
  case "$5" in */*) org_failed "$ou" "Update" "Invalid Org Unit Name: $5" ;; esac
  parent=${ou%/*}
  ! is_org_unit "$parent/$5" || org_failed "$ou" "Update" "Invalid Org Unit: $parent/$5 already exists"
  echo "Organizational Unit: $ou, Updated"
  exit 0
fi
# `gam create org <OrgUnitPath> [description <String>]` (doCreateOrg): the parent is the path's own and must exist (no
# `buildpath`); Google refuses a path that is already a unit, which GAM reports as a duplicate (entityDuplicateWarning,
# ENTITY_DUPLICATE_RC).
if { [ "${1:-}" = "create" ] || [ "${1:-}" = "add" ]; } && { [ "${2:-}" = "org" ] || [ "${2:-}" = "ou" ]; }; then
  [ -n "${3:-}" ] || missing_arg "OrgUnitPath"
  [ $# -eq 3 ] || { [ $# -eq 5 ] && [ "$4" = "description" ]; } || not_modelled "create org with more than a description"
  ou=$(org_path "$3"); parent=${ou%/*}; [ -n "$parent" ] || parent="/"
  is_org_unit "$parent" || org_failed "$ou" "Create" "Parent Organizational Unit: $parent, Does not exist"
  if is_org_unit "$ou"; then printf 'Organizational Unit: %s, Duplicate\n' "$ou" 1>&2; exit 57; fi
  echo "Organizational Unit: $ou, Created"
  exit 0
fi
# `gam delete org <OrgUnitItem>` (_doDeleteOrgs): Google refuses (conditionNotMet) a unit that still holds people or units,
# and one it can't find. The fixture users sit in /Staff and /Students, /Sales holds /Sales/West, and a user the mock moved
# sits where it moved them. Devices aren't modelled.
if [ "${1:-}" = "delete" ] && { [ "${2:-}" = "org" ] || [ "${2:-}" = "ou" ]; }; then
  [ -n "${3:-}" ] || missing_arg "OrgUnitItem"
  [ $# -eq 3 ] || usage_error "Unknown argument: $4"
  ou=$(org_path "$3")
  { [ "$ou" != "/" ] && is_org_unit "$ou"; } || org_failed "$ou" "Delete" "Does not exist"
  if has_units_below "$ou" || moved_into "$ou" || grep -qF "\"orgUnitPath\": \"$ou\"" "$GAM_MOCK_FIXTURES/print_users.json"; then
    org_failed "$ou" "Delete" "Cannot delete an organizational unit that has users or child organizational units"
  fi
  echo "Organizational Unit: $ou, Deleted"
  exit 0
fi
# `gam update org <OrgUnitItem> move user <email>` (doUpdateOrgs): GAM resolves the unit first and refuses one it can't
# find before moving anyone; then the user, who must exist. Wording approximate.
if [ "${1:-}" = "update" ] && { [ "${2:-}" = "org" ] || [ "${2:-}" = "ou" ]; }; then
  [ -n "${3:-}" ] || missing_arg "OrgUnitItem"
  { [ "${4:-}" = "move" ] || [ "${4:-}" = "add" ]; } && [ "${5:-}" = "user" ] && [ $# -eq 6 ] \
    || not_modelled "update org other than move user <email> or name <String>"
  is_org_unit "$3" || does_not_exist_exit "Organizational Unit" "$3"
  known_user "$(lower "$6")" || does_not_exist "User" "$6"
  if [ -n "${GAM_MOCK_STATE:-}" ]; then mkdir -p "$GAM_MOCK_STATE/moved"; printf '%s\n' "$3" > "$GAM_MOCK_STATE/moved/$(lower "$6")"; fi
  echo "User: $6, Organizational Unit: $3, Moved"
  exit 0
fi

# `gam print users … formatjson` -> GAM's CSV, a `primaryEmail` and a `JSON` column per user, escaped as GAM
# escapes it (carol's title and department need it). Every formatjson read below prints GAM's own key columns,
# read from its source at 7.50.00 (failure log 2026-11-04, the mock's reads and writes).
if [ "${1:-}" = "print" ] && [ "${2:-}" = "users" ]; then
  # The Directory API returns only the fields asked for, and GAM adds no `id` of its own: a read that names fields but not
  # `id` gets none (once every record came whole, and a read that never asked for `id` passed a test matching on it).
  pu_fields=""; pu_prev=""
  for pu_arg in "$@"; do [ "$pu_prev" = fields ] && pu_fields=$pu_arg; pu_prev=$pu_arg; done
  # GAM_MOCK_STATE/directory_fails: Google refused a page mid-list. doPrintUsers warns (entityActionFailedWarning,
  # ACTION_FAILED_RC 50), carries on, and writes the rows it had: a partial table and exit 50, never the directory.
  # Read at the 7.52.04 tag; the stderr wording is approximate.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/directory_fails" ]; then
    printf 'primaryEmail,JSON\n'
    pu_first=$(head -n 1 "$GAM_MOCK_FIXTURES/print_users.json")
    gam_row "$(json_text primaryEmail "$pu_first")" "$pu_first"
    printf 'User: , Print Failed: Invalid Input\n' 1>&2
    exit 50
  fi
  case ",$(lower "$pu_fields")," in
    ,,|*,id,*) print_formatjson primaryEmail print_users.json ;;
    *)
      printf 'primaryEmail,JSON\n'
      while IFS= read -r record || [ -n "$record" ]; do
        [ -n "$record" ] || continue
        record=$(printf '%s' "$record" | sed 's/"id": "[^"]*", //')
        gam_row "$(json_text primaryEmail "$record")" "$record"
      done < "$GAM_MOCK_FIXTURES/print_users.json"
      ;;
  esac
  exit 0
fi

# Google Classroom, read only (plan 2026-11-11 C1), as the vendored 7.51.00 build's doPrintCourses, doPrintCourseParticipants
# and _getCoursesInfo print it — read from the build, never seen on a tenant (the operator has no Education domain).
# GAM reads Classroom with the ADMIN token (buildGAPIObject): one without a Classroom scope exits NO_SCOPES_FOR_API_RC (15),
# modelled by $GAM_MOCK_STATE/noclassroom. A course, teacher or student Classroom can't find is a per-entity warning and
# ENTITY_DOES_NOT_EXIST_RC (56). `print courses … formatjson` is `id,JSON`, the record's keys sorted; `print
# course-participants … formatjson` one row per class, `courseId,courseName` then a `JSON-teachers` and/or `JSON-students`
# list. Data: courses.json (one record a line, ownerEmail in each) and course_participants.tsv (id, name, teachers, students).
classroom_token() {
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/noclassroom" ]; then
    printf '\nERROR: There are no scopes authorized for the API(s): Classroom API\n' 1>&2
    exit 15
  fi
  # GAM answering nothing at all, exit 0 (as a refused token refresh does elsewhere): the app must not read it as no classes.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/classroom_silent" ]; then exit 0; fi
}
course_participants_row() {  # <course id>: its row, the ID matched whole (a substring once answered course 1 with 500000000001)
  case "$1" in ''|*[!0-9]*) return 0 ;; esac
  grep "^$1$(printf '\t')" "$GAM_MOCK_FIXTURES/course_participants.tsv" | head -1
}
classroom_knows() { known_user "$1" || grep -qF "\"emailAddress\": \"$1\"" "$GAM_MOCK_FIXTURES/course_participants.tsv"; }
course_has() {  # <course id> <teachers|students> <address>
  cp_column=3; [ "$2" = students ] && cp_column=4
  course_participants_row "$1" | cut -f "$cp_column" | grep -qF "\"emailAddress\": \"$3\""
}
if [ "${1:-}" = "print" ] && [ "${2:-}" = "courses" ]; then
  shift 2
  ids=""; teacher=""; student=""; states=""; owneremail=0; fj=0; aliases=0; show=none; counts=0
  while [ $# -gt 0 ]; do
    case "$1" in
      course|class) need_value $# "CourseEntity"; [ -n "$2" ] || empty_arg "CourseEntity"; ids="$ids $2"; shift 2 ;;
      teacher|student)
        need_value $# "UserItem"; [ -n "$2" ] || empty_arg "UserItem"
        if [ "$1" = teacher ]; then teacher=$(lower "$2"); else student=$(lower "$2"); fi
        shift 2 ;;
      states)
        need_value $# "CourseStateList"; [ -n "$2" ] || empty_arg "CourseStateList"
        # <CourseStateList> ::= all|"<CourseState>(,<CourseState>)*": `all` only on its own.
        if [ "$(lower "$2")" != all ]; then
          for s in $(printf '%s' "$2" | tr ',' ' '); do
            case "$(lower "$s")" in active|archived|provisioned|declined|suspended) ;;
              *) invalid_choice "$s" "active|archived|provisioned|declined|suspended" ;; esac
          done
        fi
        states=$(lower "$2"); shift 2 ;;
      owneremail) owneremail=1; shift ;;
      # One courses.aliases.list per class; with formatjson a JSON-aliases column holding the API's items as they come,
      # each an OBJECT: [{"alias": "d:gg-C1"}] (doPrintCourses dumps them raw; only the non-JSON branch reads ['alias']).
      # This mock first printed bare strings, and the planner read them as strings: on a real domain every GamGUI class
      # would have looked hand-made (review, 2026-11-11). course_aliases.tsv holds the objects as GAM prints them.
      alias|aliases) aliases=1; shift ;;
      aliasesincolumns) not_modelled "print courses aliasesincolumns" ;;
      # Audit runs (F3): `show all countsonly` adds each class's counts to its JSON (`teachers`, `students`) and a JSON-teachers and
      # JSON-students column (doPrintCourses, _saveParticipants, at the 7.52.04 tag). A roster Google won't return is passed over
      # by _getCourseAliasesMembers and counted 0, without a word: GAM_MOCK_STATE/roster_gone/<course id>.
      show) need_value $# "show"; case "$(lower "$2")" in none|all|students|teachers) show=$(lower "$2") ;;
        *) invalid_choice "$2" "none|all|students|teachers" ;; esac; shift 2 ;;
      countsonly) counts=1; shift ;;
      fields)
        need_value $# "CourseFieldNameList"; [ -n "$2" ] || empty_arg "CourseFieldNameList"
        for f in $(printf '%s' "$2" | tr ',' ' '); do
          case "$(lower "$f")" in
            aliases|alternatelink|calendarid|coursegroupemail|coursematerialsets|coursestate|creationtime|description|descriptionheading|heading|enrollmentcode|gradebooksettings|guardiansenabled|id|levels|name|owneremail|ownerid|ownername|room|section|subject|students|teacherfolder|teachergroupemail|teachers|updatetime) ;;
            *) invalid_choice "$f" "CourseFieldName" ;;
          esac
        done
        shift 2 ;;
      formatjson) fj=1; shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  [ "$fj" = 1 ] || not_modelled "print courses without formatjson"
  [ -z "$ids" ] || [ -z "$teacher$student$states" ] || not_modelled "print courses by ID and by a filter at once"
  classroom_token
  # A person Classroom doesn't know: entityUnknownWarning → "<Teacher|Student>: <x>, Does not exist", and no table. Classroom
  # knows a domain account, and anyone it lists in a class.
  [ -z "$teacher" ] || classroom_knows "$teacher" || does_not_exist "Teacher" "$teacher"
  [ -z "$student" ] || classroom_knows "$student" || does_not_exist "Student" "$student"
  missing=""
  for id in $ids; do
    case "$id" in *[!0-9]*) missing="$missing $id"; continue ;; esac
    grep -qF "\"id\": \"$id\"" "$GAM_MOCK_FIXTURES/courses.json" || missing="$missing $id"
  done
  for id in $missing; do printf 'Course: %s, Does not exist\n' "$id" 1>&2; done
  { [ "$show" = none ] && [ "$counts" = 0 ]; } || { [ "$show" = all ] && [ "$counts" = 1 ] && [ "$aliases" = 0 ]; } \
    || not_modelled "print courses with show other than all countsonly (or with aliases)"
  if [ "$aliases" = 1 ]; then printf 'id,JSON,JSON-aliases\n'
  elif [ "$counts" = 1 ]; then printf 'id,JSON,JSON-teachers,JSON-students\n'
  else printf 'id,JSON\n'; fi
  # An owner GAM can't look up with `owneremail` (a deleted account; $GAM_MOCK_STATE/ownergone/<owner id>): its address is
  # "Unknown user", one warning per distinct owner (_convertCourseUserIdToEmailName → entityDoesNotHaveItemWarning,
  # entities Course and Owner ID), every class still printed, and exit ENTITY_DOES_NOT_EXIST_RC (56). Read from 7.51.00.
  owners_gone=""
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    id=$(json_text id "$record")
    if [ -n "$ids" ]; then case " $ids " in *" $id "*) ;; *) continue ;; esac; fi
    [ -z "$teacher" ] || course_has "$id" teachers "$teacher" || continue
    [ -z "$student" ] || course_has "$id" students "$student" || continue
    if [ -n "$states" ] && [ "$states" != all ]; then
      state=$(lower "$(json_text courseState "$record")")
      case ",$states," in *",$state,"*) ;; *) continue ;; esac
    fi
    owner_id=$(json_text ownerId "$record")
    if [ "$owneremail" = 1 ] && [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/ownergone/$owner_id" ]; then
      record=$(printf '%s' "$record" | sed 's/"ownerEmail": "[^"]*"/"ownerEmail": "Unknown user"/')
      case " $owners_gone " in *" $owner_id "*) ;; *)
        printf 'Course: %s, Owner ID: %s, Does not exist\n' "$id" "$owner_id" 1>&2; owners_gone="$owners_gone $owner_id" ;; esac
    fi
    [ "$owneremail" = 1 ] || record=$(printf '%s' "$record" | sed 's/"ownerEmail": "[^"]*", //')
    if [ "$aliases" = 1 ]; then
      gam_row "$id" "$record" "$(grep "^$id$(printf '\t')" "$GAM_MOCK_FIXTURES/course_aliases.tsv" | cut -f 2)"
    elif [ "$counts" = 1 ]; then
      n_t=0; n_s=0
      if [ -z "${GAM_MOCK_STATE:-}" ] || [ ! -e "$GAM_MOCK_STATE/roster_gone/$id" ]; then
        n_t=$(course_participants_row "$id" | cut -f 3 | grep -o '"emailAddress"' | wc -l | tr -d ' ')
        n_s=$(course_participants_row "$id" | cut -f 4 | grep -o '"emailAddress"' | wc -l | tr -d ' ')
      fi
      gam_row "$id" "${record%\}}, \"students\": $n_s, \"teachers\": $n_t}" "$n_t" "$n_s"
    else
      gam_row "$id" "$record"
    fi
  done < "$GAM_MOCK_FIXTURES/courses.json"
  [ -z "$missing$owners_gone" ] || exit 56
  exit 0
fi
if [ "${1:-}" = "print" ] && [ "${2:-}" = "course-participants" ]; then
  shift 2
  ids=""; show=all; fj=0; states=""
  while [ $# -gt 0 ]; do
    case "$1" in
      course|class) need_value $# "CourseEntity"; [ -n "$2" ] || empty_arg "CourseEntity"; ids="$ids $2"; shift 2 ;;
      teacher|student) not_modelled "print course-participants by $1" ;;
      states)   # every class in these states, one row each (<CourseStateList>: `all` only on its own)
        need_value $# "CourseStateList"; [ -n "$2" ] || empty_arg "CourseStateList"
        if [ "$(lower "$2")" != all ]; then
          for s in $(printf '%s' "$2" | tr ',' ' '); do
            case "$(lower "$s")" in active|archived|provisioned|declined|suspended) ;;
              *) invalid_choice "$s" "active|archived|provisioned|declined|suspended" ;; esac
          done
        fi
        states=$(lower "$2"); shift 2 ;;
      show)
        need_value $# "all|students|teachers"
        case "$2" in all|students|teachers) show=$2 ;; *) invalid_choice "$2" "all|students|teachers" ;; esac
        shift 2 ;;
      formatjson) fj=1; shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  [ "$fj" = 1 ] || not_modelled "print course-participants without formatjson"
  [ -z "$ids" ] || [ -z "$states" ] || not_modelled "print course-participants by ID and by states at once"
  [ -n "$ids$states" ] || not_modelled "print course-participants of every class in every state"
  classroom_token
  if [ -n "$states" ]; then     # the classes in those states, in courses.json's order
    while IFS= read -r record || [ -n "$record" ]; do
      [ -n "$record" ] || continue
      state=$(lower "$(json_text courseState "$record")")
      [ "$states" = all ] || case ",$states," in *",$state,"*) ;; *) continue ;; esac
      ids="$ids $(json_text id "$record")"
    done < "$GAM_MOCK_FIXTURES/courses.json"
  fi
  missing=""
  for id in $ids; do
    case "$id" in *[!0-9]*) missing="$missing $id"; continue ;; esac
    [ -n "$(course_participants_row "$id")" ] || missing="$missing $id"
  done
  for id in $missing; do printf 'Course: %s, Does not exist\n' "$id" 1>&2; done
  case "$show" in
    all) printf 'courseId,courseName,JSON-teachers,JSON-students\n' ;;
    teachers) printf 'courseId,courseName,JSON-teachers\n' ;;
    students) printf 'courseId,courseName,JSON-students\n' ;;
  esac
  for id in $ids; do
    row=$(course_participants_row "$id"); [ -n "$row" ] || continue
    name=$(printf '%s' "$row" | cut -f 2); teachers=$(printf '%s' "$row" | cut -f 3); students=$(printf '%s' "$row" | cut -f 4)
    case "$show" in
      all) gam_row "$id" "$name" "$teachers" "$students" ;;
      teachers) gam_row "$id" "$name" "$teachers" ;;
      students) gam_row "$id" "$name" "$students" ;;
    esac
  done
  [ -z "$missing" ] || exit 56
  exit 0
fi
# GAM skips an account whose token refresh is refused for good without a word, exit 0 (handleOAuthTokenError's softErrors,
# API.REFRESH_PERM_ERRORS): each `print` read is then its titles or nothing. $GAM_MOCK_STATE/silent_token/<user>.
if [ "${1:-}" = "user" ] && [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/silent_token/$(lower "${2:-}")" ]; then exit 0; fi
# `gam info user <addr>` -> THAT user's record, keyed on the address like GAM. An address that isn't in
# the directory fails the way GAM does — returning Alice for anyone was the same lie as the
# group-members bug in the failure log.
# Like the Directory API, an address matches case-insensitively and an ALIAS resolves to the account
# that owns it (Alice's a.anders@) — the record's primaryEmail then differs from what was asked.
if [ "${1:-}" = "info" ] && [ "${2:-}" = "user" ]; then
  [ -n "${3:-}" ] || missing_arg "UserItem"
  addr=$(printf '%s' "$3" | tr '[:upper:]' '[:lower:]')
  # Phones changed since the directory was read: with GAM_MOCK_STATE, $GAM_MOCK_STATE/phones/<user> (a JSON list) is the
  # record's phones, printed as GAM prints only the fields named. No fixture record has any.
  # $GAM_MOCK_STATE/stray_stdout/<user>: a line that isn't the record first, as GAM prints a config banner there.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/stray_stdout/$addr" ]; then echo "A notice GAM printed"; fi
  # Phones changed by an earlier write replace the record's own, and the rest of the record stays: printing the phones alone
  # once made a person read as having no organizations or org unit (roadmap 4.6's re-read compares those).
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/phones/$addr" ]; then
    record=$(GAM_MOCK_STATE='' "$0" info user "$addr") || exit $?
    phones=$(tr -d '\n' < "$GAM_MOCK_STATE/phones/$addr" | sed 's/[&/\]/\\&/g')
    printf '%s\n' "$record" | sed -e 's/, "phones": \[[^]]*\]//' -e "s/}\$/, \"phones\": $phones}/"
    exit 0
  fi
  case "$addr" in
    alice@example.com|a.anders@example.com|alice@alias.example.net) cat "$GAM_MOCK_FIXTURES/info_user.json" ;;
    carol@example.com) cat "$GAM_MOCK_FIXTURES/info_user_carol.json" ;;   # her recovery details (Check Account)
    bob@example.com)   cat "$GAM_MOCK_FIXTURES/info_user_suspended.json" ;;
    admin@example.com) printf '{"id": "100000000000000000009", "primaryEmail": "admin@example.com", "suspended": false}\n' ;;
    # A failure trigger, an account `create user` made, or a group's member is an account too, with an ID of its own.
    *signoutfail*|*sweep*|*fwdfail*|*conflict409*|*pending*)
      printf '{"id": "1000%s", "primaryEmail": "%s", "suspended": false}\n' "$(printf '%s' "$addr" | cksum | cut -d' ' -f1)" "$addr" ;;
    *) grep -F "\"primaryEmail\": \"$addr\"" "$GAM_MOCK_FIXTURES/print_users.json" || {
         { was_created "$addr" || group_member "$addr"; } || does_not_exist "User" "$3"
         printf '{"id": "1000%s", "primaryEmail": "%s", "suspended": false}\n' "$(printf '%s' "$addr" | cksum | cut -d' ' -f1)" "$addr"
       } ;;
  esac
  exit 0
fi
# `gam print group-members group <addr> formatjson` -> GAM's CSV, a `group` and a `JSON` column per member
# (doPrintGroupMembers): only that shape, the one the app sends. The address matches a group's whole address,
# case-insensitively, as the Directory API's groupKey does: a substring once answered for `xsales@`. Anything
# else, a user's address included, isn't a group: code that has to tell a person from a group (calendar sharing
# fans a group grant out to its members) would otherwise pass here and break live. GAM's groupNotFound ->
# entityUnknownWarning, ENTITY_DOES_NOT_EXIST_RC (wording approximate).
if [ "${1:-}" = "print" ] && [ "${2:-}" = "group-members" ] && [ $# -eq 2 ]; then
  # Bare (a named report, plan F7a): every group's members, titles group,type,role,id,status,email even with no row; a
  # group with no member has no row. GAM_MOCK_STATE/members_gone/<group> is a group whose member list Google refused
  # (groupNotFound, forbidden, serviceNotAvailable…): entityUnknownWarning "Group: <g>, Does not exist (i/N)", the group
  # skipped, the others kept, exit 56 (getGroupMembers, doPrintGroupMembers). Members of type EXTERNAL aren't modelled.
  echo "group,type,role,id,status,email"
  gm_rc=0; gm_i=0; gm_n=$(grep -c . "$GAM_MOCK_FIXTURES/groups.json")
  while IFS= read -r grp || [ -n "$grp" ]; do
    [ -n "$grp" ] || continue
    gm_i=$((gm_i + 1)); gm_addr=$(json_text email "$grp")
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/members_gone/$gm_addr" ]; then
      printf 'Group: %s, Does not exist (%s/%s)\n' "$gm_addr" "$gm_i" "$gm_n" 1>&2; gm_rc=56; continue
    fi
    case "$gm_addr" in
      allhands@example.com) gm_file=group_members_allhands.json ;;
      empty-group@example.com) continue ;;
      *) gm_file=group_members.json ;;
    esac
    while IFS= read -r m || [ -n "$m" ]; do
      [ -n "$m" ] || continue
      gm_email=$(json_text email "$m")
      gam_row "$gm_addr" "$(json_opt type "$m")" "$(json_opt role "$m")" "id-$(printf '%s' "$gm_email" | cut -d@ -f1)" \
        "$(json_opt status "$m")" "$gm_email"
    done < "$GAM_MOCK_FIXTURES/$gm_file"
  done < "$GAM_MOCK_FIXTURES/groups.json"
  exit "$gm_rc"
fi
if [ "${1:-}" = "print" ] && [ "${2:-}" = "group-members" ]; then
  [ $# -ge 3 ] || not_modelled "print group-members without a group"
  [ "$3" = "group" ] || invalid_arg "$3"
  [ $# -ge 4 ] || missing_arg "GroupItem"
  [ -n "$4" ] || empty_arg "GroupItem"
  [ $# -ge 5 ] || not_modelled "print group-members without formatjson"
  [ "$5" = "formatjson" ] || invalid_arg "$5"
  [ $# -eq 5 ] || invalid_arg "$6"
  addr=$(lower "$4")
  if ! is_group "$addr"; then
    # entityUnknownWarning: the domain's own address is "Does not exist" (exit 56); any other domain's is
    # entityServiceNotApplicableWarning, SERVICE_NOT_APPLICABLE_RC (glmsgs). RATELIMITGROUP: a lookup that
    # fails for a reason that says nothing about what the address is.
    case "$addr" in *ratelimitgroup*) echo "ERROR: 429: Rate Limit Exceeded" 1>&2; exit 1 ;; esac
    case "$addr" in
      *@example.com) does_not_exist "Group" "$4" ;;
      *) printf 'Group: %s, Service not applicable/Does not exist\n' "$4" 1>&2; exit 73 ;;
    esac
  fi
  echo "group,JSON"
  case "$addr" in
    allhands@example.com) rows_with group_members_allhands.json "$addr" ;;   # 12 members: past the bulk threshold
    empty-group@example.com) ;;                                               # a real, but memberless, group
    *) rows_with group_members.json "$addr" ;;
  esac
  exit 0
fi

# `gam user <email> show vacation` (no formatjson) -> parseable text, like real GAM. With GAM_MOCK_STATE
# and a stored setting for the user, the stored one in GAM's _showVacation shape (a date, else
# Started/NotSpecified while it is on); otherwise canned.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "show" ] && [ "${4:-}" = "vacation" ]; then
  [ $# -eq 4 ] || invalid_arg "$5"
  need_user "$2" Show
  vdir="${GAM_MOCK_STATE:-}/vacation/$2"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -d "$vdir" ]; then
    stored() { if [ -f "$vdir/$1" ]; then cat "$vdir/$1"; else printf '%s' "$2"; fi; }
    on="$(stored enabled False)"
    printf 'User: %s, Vacation:\n  Enabled: %s\n  Contacts Only: %s\n  Domain Only: %s\n' \
      "$2" "$on" "$(stored contactsonly False)" "$(stored domainonly False)"
    if [ -f "$vdir/start" ]; then printf '  Start Date: %s\n' "$(cat "$vdir/start")"
    elif [ "$on" = True ]; then echo "  Start Date: Started"; fi
    if [ -f "$vdir/end" ]; then printf '  End Date: %s\n' "$(cat "$vdir/end")"
    elif [ "$on" = True ]; then echo "  End Date: NotSpecified"; fi
    printf '  Subject: %s\n  Message:\n' "$(stored subject None)"
    stored message None | sed 's/^/    /'; echo
    exit 0
  fi
  case "$2" in   # each fixture user's own setting
    alice@example.com) on=True; subject="Out of office"; message="I am away until next week." ;;
    carol@example.com) on=False; subject="Conference week"; message="Carol is at a conference." ;;
    *) on=False; subject=None; message=None ;;
  esac
  printf 'User: %s, Vacation:\n  Enabled: %s\n  Contacts Only: False\n  Domain Only: False\n' "$2" "$on"
  printf '  Subject: %s\n  Message:\n    %s\n' "$subject" "$message"
  exit 0
fi

# `gam report users ...` -> usage CSV on stdout. GAM's progress goes to stderr (doReport; show_gettings is on
# by default): "Getting Reports for all users", then the page count, written after a CR and ended with CR LF.
# A report Google refuses ($GAM_MOCK_STATE/noreports): accessErrorExit's line after the progress, and
# INVALID_DOMAIN_RC. Wording and codes as SwiftGamGui's mock read them from GAM's source; the "Access
# Forbidden" message and the exit code are checked against the 7.49.02 build (glmsgs, the *_RC table).
if [ "${1:-}" = "report" ] && [ "${2:-}" = "users" ]; then
  printf 'Getting Reports for all users\n' 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/noreports" ]; then
    printf '\nERROR: Customer ID: my_customer, Domain: example.com, User: admin@example.com, Access Forbidden\n' 1>&2
    exit 61
  fi
  printf '\rGot 3 Reports for all users on 2026-06-16...\r\n' 1>&2
  cat <<'EOF'
email,date,accounts:used_quota_in_mb,drive:num_items_created,gmail:num_emails_received,gmail:num_emails_sent
alice@example.com,2026-06-16,608873,1,125,10
bob@example.com,2026-06-16,1048576,0,5,0
carol@example.com,2026-06-16,2048,2,40,3
EOF
  exit 0
fi

# `gam report <application> ...` (doReport), the incident logs: a CSV row per event from report_<application>.csv, a log without one its titles alone.
# $GAM_MOCK_STATE/nolog/<application> is an edition without it (exit 4). Gmail over 30 days is exit 56 (an account) or 53 (all); an address outside
# example.com is 73; the admin log's accounts are the actor only with `userisactor`. A known lie: the start keeps every fixture event, whatever the window.
# A window as two times, both or neither: an end before the start is GAM's usage error, an end keeps the events before it. Chrome reads an account by
# `user <address>` (DEVICE_USER) or `user all filter PROFILE_USER_NAME==<address>`. Only the app's shape.
if [ "${1:-}" = "report" ] && case "${2:-}" in login|logins|token|tokens|oauthtoken|gmail|accessevaluation|chat|useraccounts|drive|doc|docs|takeout|admin|mobile|devices|chrome|saml|calendar|calendars|groups|group|rules|contextawareaccess|vault|\
geminiinworkspaceapps|gemini|geminiforworkspace|meet|hangoutsmeet|contacts|keep|tasks|admindataaction|accesstransparency|access|datastudio|lookerstudio|\
groupsenterprise|enterprisegroups|profile|ldap|directorysync|gcp|cloud|cloudsearch|classroom|datamigration|meethardware|assignments|graduation) true ;;
  *) false ;; esac; then
  case "$2" in logins) app=login ;; tokens|oauthtoken) app=token ;; doc|docs) app=drive ;; devices) app=mobile ;; calendars) app=calendar ;;
    group) app=groups ;; gemini|geminiforworkspace) app=geminiinworkspaceapps ;; hangoutsmeet) app=meet ;; access) app=accesstransparency ;;
    lookerstudio) app=datastudio ;; enterprisegroups) app=groupsenterprise ;; cloud) app=gcp ;; *) app=$2 ;; esac
  shift 2; who=""; start=""; end=""; ip=""; max=""; events=""; actor=""; filter=""; selected=""
  while [ $# -gt 0 ]; do
    case "$1" in
      user) need_value $# "EmailAddress"; who=$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]'); shift 2 ;;
      select) [ "${2:-}" = users ] || not_modelled "report select ${2:-}"; need_value $(($# - 1)) "UserList"
              who=$(printf '%s' "$3" | tr '[:upper:]' '[:lower:]'); selected=1; shift 3 ;;
      filter|filters) need_value $# "String"; filter="$2"; shift 2 ;;
      start|starttime) need_value $# "Time"; start="$2"; shift 2 ;;
      end|endtime) need_value $# "Time"; end="$2"; shift 2 ;;
      ip) need_value $# "String"; ip="$2"; shift 2 ;;
      maxactivities) need_value $# "Number"; max="$2"; shift 2 ;;
      event|events) need_value $# "EventNameList"; events=$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]'); shift 2 ;;
      userisactor) actor=1; shift ;;
      *) not_modelled "report $app with $1" ;;
    esac
  done
  [ -n "$who" ] && [ -n "$start" ] && [ -n "$max" ] || not_modelled "report $app without user, start and maxactivities"
  iso='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
  case "$end" in ""|now|NOW) before="" ;; *) printf '%s' "$end" | grep -Eq "$iso" || not_modelled "report end $end"; before=$end ;; esac
  case "$start" in
    -*)
      span=${start#-}; unit=${span#"${span%?}"}; count=${span%?}
      case "$unit:$count" in [hHdD]:[0-9]*) case "$count" in *[!0-9]*) usage_error "Invalid argument: Expected <(+|-)<Number>(m|h|d|w|y)>" ;; esac ;;
        *) usage_error "Invalid argument: Expected <(+|-)<Number>(m|h|d|w|y)>" ;; esac
      case "$unit" in [dD]) hours=$((count * 24)) ;; *) hours=$count ;; esac
      [ -z "$before" ] || not_modelled "report start $start with end $before" ;;
    *)
      # A window as two times, both or neither (the app's, fixed once and read page by page): the hours between them. A
      # time that isn't one (a 13th month, Feb 30) is GAM's parse error; macOS's date rolls those over, so it must read
      # back the same. CI's Linux has GNU date, which takes -d and refuses them.
      # An end before the start is GAM's usage error (StartEndTime); an end equal to it isn't modelled.
      as_utc() { date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$1" "$2" 2>/dev/null || date -u -d "$1" "$2" 2>/dev/null; }
      printf '%s' "$start" | grep -Eq "$iso" && [ -n "$before" ] || not_modelled "report start $start"
      for t in "$start" "$before"; do
        [ "$(as_utc "$t" +%Y-%m-%dT%H:%M:%SZ)" = "$t" ] \
          || usage_error "Invalid argument: Expected <$(printf '%s' "$t" | tr '[:lower:]' '[:upper:]')>: not a valid date/time"
      done
      from=$(as_utc "$start" +%s); to=$(as_utc "$before" +%s)
      [ "$to" -ge "$from" ] || usage_error "Invalid argument: Expected <end time after start time>"
      [ "$to" -gt "$from" ] || not_modelled "report end $before equal to start $start"
      hours=$(( (to - from + 3599) / 3600 )) ;;
  esac
  [ -z "$actor" ] || [ "$app" = admin ] || not_modelled "report $app userisactor"
  match=""
  # doReport's REPORT_ACTIVITIES_UPPERCASE_EVENTS: these logs' event names are capitals; the rest, lower case.
  case "$app" in admin|chrome|contextawareaccess|mobile|takeout|accesstransparency|cloudsearch|datamigration|datastudio|directorysync|\
    gcp|meethardware|profile) events=$(printf '%s' "$events" | tr '[:lower:]' '[:upper:]') ;; esac
  if [ "$app" = chrome ]; then
    [ -z "$selected" ] || not_modelled "report chrome select users"
    if [ -n "$filter" ]; then
      [ "$who" = all ] || not_modelled "report chrome user $who with a filter"
      case "$filter" in PROFILE_USER_NAME==?*) ;; *) not_modelled "report chrome filter $filter" ;; esac
      by=PROFILE_USER_NAME; match=${filter#PROFILE_USER_NAME==}   # as given: GAM passes a filter unchanged
    elif [ "$who" != all ]; then
      by=DEVICE_USER; match=$who; who=all
    fi
  else
    [ -z "$filter" ] || not_modelled "report $app filter"
  fi
  case "$max" in ""|*[!0-9]*) usage_error "Invalid argument: Expected <Number>" ;; esac
  case "$who" in *[[:space:]]*) not_modelled "an account list like $who" ;; esac
  if [ "$who" = all ]; then printf 'Getting all Activities for all users\n' 1>&2; fi
  if [ "$app" = gmail ] && [ "$hours" -gt 720 ]; then
    if [ "$who" = all ]; then printf '\nERROR: Bad Request\n' 1>&2; exit 53; fi
    printf 'name\n'
    for account in $(printf '%s' "$who" | tr ',' ' '); do printf 'User: %s, Does not exist\n' "$account" 1>&2; done
    exit 56
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nolog/$app" ]; then
    printf "\nERROR: 400: This application's log isn't available for this customer - invalid\n" 1>&2; exit 4
  fi
  file="$GAM_MOCK_FIXTURES/report_$app.csv"
  if [ -f "$file" ]; then head -n 1 "$file"; else printf 'name\n'; fi
  missing=""; rc=56; seen=" "
  # The admin log without userisactor reads the events that affected the account (USER_EMAIL), not what it did.
  filtered=""
  if [ "$app" = admin ] && [ -z "$actor" ]; then by=USER_EMAIL; filtered=1; elif [ -z "$match" ]; then by=actor.email; fi
  for account in $(printf '%s' "$who" | tr ',' ' '); do
    case "$seen" in *" $account "*) continue ;; esac
    seen="$seen$account "
    if [ "$account" != all ]; then
      printf 'Getting all Activities for %s\n' "$account" 1>&2
      if [ -z "$filtered" ] && ! in_directory "$account"; then
        case "$account" in
          *@example.com) printf 'User: %s, Does not exist\n' "$account" 1>&2; rc=56 ;;   # setSysExitRC: the last one wins
          *) printf 'User: %s, Service not applicable/Does not exist\n' "$account" 1>&2; rc=73 ;;
        esac
        missing=1; continue
      fi
    fi
    [ -f "$file" ] || continue
    tail -n +2 "$file" | awk -F, -v who="$account" -v ip="$ip" -v events="$events" -v by="$by" -v only="$match" \
      -v before="$before" -v header="$(head -n 1 "$file")" '
      BEGIN { n = split(header, h, ","); for (i = 1; i <= n; i++) col[h[i]] = i
              m = split(events, e, ","); for (i = 1; i <= m; i++) want[e[i]] = 1 }
      (only != "" ? ((by in col) && $col[by] == only) : (who == "all" || ((by in col) && $col[by] == who))) \
        && (ip == "" || (("ipAddress" in col) && $col["ipAddress"] == ip)) && (m == 0 || ($1 in want)) \
        && (before == "" || (("id.time" in col) && $col["id.time"] < before))' \
      | head -n "$max"
  done
  [ -z "$missing" ] || exit "$rc"
  exit 0
fi

# `gam user <email> print signature` (printShowSignature in print mode, read from the vendored build): the primary send-as
# address's row, its `signature` the stored value verbatim (only `compact` would strip line breaks, and the app never
# sends it); an empty signature is an empty cell. With GAM_MOCK_STATE a `signature` write is kept byte for byte and read
# back here; otherwise each fixture user's canned one. Gmail off is GAM's warning and exit 73 after the titles; a
# refused token (GAM_MOCK_STATE/quiet/<u>) is GAM skipping the user without a word: the titles alone, exit 0.
canned_signature() {  # <user>
  case "$1" in
    alice@example.com) printf '%s' 'Best,<br>Alice' ;;
    carol@example.com) printf '%s' 'Carol Clark<br>Operations' ;;
  esac
}
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "signature" ]; then   # the grammar has no `print sig`
  [ $# -eq 4 ] || not_modelled "print signature with $5"
  user=$(lower "$2")
  known_user "$user" || not_a_user "$2" Print
  # GAM's own titles hold no `signature`: it is a column only when Gmail's reply has the field, which an empty one doesn't.
  titles="User,displayName,isDefault,isPrimary,replyToAddress,sendAsEmail,treatAsAlias,verificationStatus"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$user" ]; then echo "$titles"; exit 0; fi
  # printGettingEntityItemForWhom writes Ent.PluralGetting(): "Signatures" (glentity at the 7.52.05 tag). This once said
  # "Signature", as the app expected, so the mock passed and every live read would have been unknown (failure-log 2026-11-27).
  printf 'Getting Signatures for %s\n' "$user" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    echo "$titles"; printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; exit 73
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/signatures/$user" ]; then
    sig=$(cat "$GAM_MOCK_STATE/signatures/$user"; printf x); sig=${sig%x}   # keep a trailing newline
  else
    sig=$(canned_signature "$user")
  fi
  if [ -z "$sig" ]; then
    echo "$titles"; gam_row "$user" "" "True" "True" "" "$user" "False" "accepted"
  else
    echo "User,displayName,isDefault,isPrimary,replyToAddress,sendAsEmail,signature,treatAsAlias,verificationStatus"
    gam_row "$user" "" "True" "True" "" "$user" "$sig" "False" "accepted"
  fi
  exit 0
fi

# `gam user <email> show signature` (no formatjson) -> THAT user's signature, as text.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "show" ] && [ "${4:-}" = "signature" ]; then
  [ $# -eq 4 ] || invalid_arg "$5"
  in_directory "$2" || not_a_user "$2" Show
  case "$2" in
    alice@example.com) sig='Best,<br>Alice' ;;
    carol@example.com) sig='Carol Clark<br>Operations' ;;
    *) sig='None' ;;
  esac
  printf 'SendAs Address: <%s>\n  IsPrimary: True\n  Default: True\n  Signature:\n    %s\n' "$2" "$sig"
  exit 0
fi

# `gam print groups member <email>` -> CSV of THAT user's group emails. For an address that isn't a user
# the Directory API says "Invalid Input: memberKey" and GAM stops (invalidMember -> entityActionFailedExit,
# ACTION_FAILED_RC; read from the vendored build — wording approximate).
if [ "${1:-}" = "print" ] && [ "${2:-}" = "groups" ] && [ "${3:-}" = "member" ]; then
  [ -n "${4:-}" ] || missing_arg "EmailItem"
  [ $# -eq 4 ] || invalid_arg "$5"
  case "$4" in
    alice@example.com) printf 'email\nsales@example.com\nstaff@example.com\n' ;;
    bob@example.com)   printf 'email\nstaff@example.com\n' ;;
    carol@example.com) printf 'email\nit@example.com\n' ;;
    *) echo "ERROR: Group:, Print Failed: Invalid Input: memberKey" 1>&2; exit 50 ;;
  esac
  exit 0
fi

# `gam print domains formatjson` -> CSV, a `domainName` and a `JSON` column per domain: the Directory API's
# Domains resource, its domain aliases nested in it. The tenant: example.com (primary, aliased by
# alias.example.net) and a secondary example.net. GAM also takes todrive and showitemcountonly, and without
# formatjson flattens the record into columns this mock doesn't model; the app sends neither, so each is
# refused rather than answered in a guessed shape.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "domains" ]; then
  shift 2; fj=""
  while [ $# -gt 0 ]; do
    case "$1" in
      formatjson) fj=1; shift ;;
      quotechar) [ -n "$fj" ] || invalid_arg "$1"; [ -n "${2:-}" ] || missing_arg "Character"; shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  [ -n "$fj" ] || { echo "ERROR: mock: print domains without formatjson isn't modelled" 1>&2; exit 2; }
  cat <<'EOF'
domainName,JSON
example.com,"{""creationTime"": ""2020-01-06T17:00:00.000Z"", ""domainAliases"": [{""creationTime"": ""2021-03-01T09:00:00.000Z"", ""domainAliasName"": ""alias.example.net"", ""parentDomainName"": ""example.com"", ""verified"": true}], ""domainName"": ""example.com"", ""isPrimary"": true, ""verified"": true}"
example.net,"{""creationTime"": ""2022-05-10T12:00:00.000Z"", ""domainName"": ""example.net"", ""isPrimary"": false, ""verified"": true}"
EOF
  exit 0
fi

# `gam print groups fields <GroupFieldNameList> formatjson` -> GAM's CSV, an `email` and a `JSON` column per group
# (doPrintGroups). Each field must be one the app asks for.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "groups" ]; then
  shift 2; fj=""; had_fields=""
  while [ $# -gt 0 ]; do
    case "$1" in
      fields)
        had_fields=1
        need_value $# "GroupFieldNameList"
        [ -n "$2" ] || empty_arg "GroupFieldNameList"
        set -f
        for field in $(printf '%s' "$2" | tr ',' ' '); do
          case "$(lower "$field" | tr -d '_')" in
            email|name|description|directmemberscount) ;;
            *) not_modelled "print groups field $field" ;;
          esac
        done
        set +f
        shift 2 ;;
      formatjson) fj=1; shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  if [ -z "$fj" ]; then   # bare, GAM's default column is the address; asked-for fields it flattens, which isn't modelled
    [ "$had_fields" = "" ] || not_modelled "print groups fields without formatjson"
    echo "email"
    while IFS= read -r record || [ -n "$record" ]; do
      [ -n "$record" ] || continue
      json_text email "$record"; echo
    done < "$GAM_MOCK_FIXTURES/groups.json"
    exit 0
  fi
  print_formatjson email groups.json
  exit 0
fi

# `<user> print messages query rfc822msgid:<id> includespamtrash max_to_print <n> headers all showlabels showdate`: the
# Phishing screen's recipients read (GamCommands.searchMessages, detail .headers), strict, as GAM 7.48.30's
# printShowMessagesThreads runs it, from the mailboxes in mock_gam/messages.csv and each message's headers in
# mock_gam/message_headers/<id> (its `Gmail-` lines are Gmail's own fields; the rest its headers, in order; made up).
# With GAM_MOCK_STATE, $GAM_MOCK_STATE/trashed/<id> is in Trash (still found: includespamtrash), deleted/<id> purged
# (gone), and nogmail/<user> Gmail off. As GAM does:
#   - a token for the user (token_refused, "User Print Failed"); with showlabels the labels are read first, so Gmail off is
#     userGmailServiceNotEnabledWarning (73) before any list;
#   - the list ("Getting all Messages…" on stderr), at most max_to_print (0 is no limit); none sets NO_ENTITIES_FOUND_RC (60);
#   - the CSV (_printMessage, SortTitles): User,threadId,id, GAM's default headers, LabelsCount,Labels, then every other
#     header name sorted; each header under its own name, a repeat as "<name> 1"; Date is the message's own time
#     (showdate overwrites the header); the header line is printed even with no row, after any failure.
# The same read answers Users' "Search a mailbox" (MailboxSearch, docs/domains/compromised-account.md slice 3): a query of
# space-separated Gmail terms, each modelled from the fixtures: `rfc822msgid:<id>`; `in:<label>` (the message's labels,
# case aside: the compromised-account check's `in:scheduled` is the SCHEDULED label, carol@'s one scheduled phish, a name
# for the live check to confirm); `from:<text>` (its From header) and `to:<text>` (To, Cc or Bcc), case aside, as part of the header;
# `newer_than:<N>d|h`, a known lie: every fixture message is newer (their dates are fixed). Any other term, or a message
# whose headers the fixtures don't hold, is refused as not modelled, never answered more kindly than Gmail.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "messages" ] && [ "${5:-}" = "query" ] \
   && [ "${7:-}" = "max_to_print" ] && [ "${9:-}" = "headers" ] && [ "${10:-}" = "subject" ]; then
  # Check Account's listing of drafts (GamCommands.list_drafts), as printShowMessagesThreads runs it, from messages.csv's DRAFT label:
  # a token for the user; showlabels reads the labels first, so Gmail off is exit 73; Spam and Trash aren't listed without
  # includespamtrash, so one in $GAM_MOCK_STATE/trashed/<id> is left out; none is exit 60 with the header line alone; at most
  # max_to_print (0 is no limit). Only that one label term and that one header.
  user=$2; query=$6; max=$8
  [ "$#" -eq 12 ] && [ "${11}" = showlabels ] && [ "${12}" = showdate ] || not_modelled "a listing other than the check's"
  case "$query" in in:drafts) want=DRAFT ;; *) not_modelled "a listing of $query" ;; esac
  case "$max" in ''|*[!0-9]*) usage_error "Invalid argument: Expected <integer x>=0>" ;; esac
  columns="User threadId id Subject Date LabelsCount Labels"
  if ! known_user "$user"; then gam_row $columns; token_refused "$user" Print; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; gam_row $columns; exit 73
  fi
  printf 'Getting all Messages that match query ((%s)) for %s\n' "$query" "$user" 1>&2
  gam_row $columns
  n=0
  while IFS=, read -r owner id message tags; do
    [ "$owner" = "$user" ] || continue
    case " $tags " in *" $want "*) ;; *) continue ;; esac
    if [ -n "${GAM_MOCK_STATE:-}" ] && { [ -e "$GAM_MOCK_STATE/trashed/$id" ] || [ -e "$GAM_MOCK_STATE/deleted/$id" ]; }; then continue; fi
    [ "$max" -eq 0 ] || [ "$n" -lt "$max" ] || break
    data="$GAM_MOCK_FIXTURES/message_headers/$id"
    [ -f "$data" ] || not_modelled "message $id's headers"
    field() { sed -n "s/^$1: //p" "$data" | head -n 1; }
    set -- $tags
    gam_row "$user" "$(field Gmail-ThreadId)" "$id" "$(field Subject)" "$(field Gmail-InternalDate)" "$#" "$tags"
    n=$((n + 1))
  done < "$GAM_MOCK_FIXTURES/messages.csv"
  if [ "$n" -eq 0 ]; then printf '\rGot 0 Messages that matched query ((%s)) for %s...\r\n' "$query" "$user" 1>&2; exit 60; fi
  exit 0
fi

# `gam user <u> delete messages ids <MessageIDEntity>` (_processMessagesThreads with ids: no doit, no count check). A token for the
# user; Gmail off exit 73; "User: <u>, Delete N Messages"; then batchDelete 50 at a time: each "  User: <u>, Message: <id>, Deleted
# (j/N)", or a batch holding an ID the mailbox doesn't have failing whole, exit 50, the other batches done. With GAM_MOCK_STATE a
# deleted message is $GAM_MOCK_STATE/deleted/<id>. Only a list of ASCII letters, digits, `-`, `_` and commas is modelled.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "delete" ] && [ "${4:-}" = "messages" ] && [ "${5:-}" = "ids" ]; then
  user=$2
  [ $# -ge 6 ] || missing_arg "MessageIDEntity"
  [ $# -eq 6 ] || invalid_arg "$7"
  case "$6" in *[!A-Za-z0-9_,-]*) not_modelled "a message ID list like $6" ;; esac
  case "$(printf '%s' "$6" | tr '[:upper:]' '[:lower:]' | tr -d '_-')" in csvkmd|csvsubkey|csv|csvfile|file|csvdata) not_modelled "delete messages ids from $6" ;; esac
  known_user "$user" || token_refused "$user" Delete
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; exit 73
  fi
  set -f; ids=$(printf '%s' "$6" | tr ',' ' '); set +f
  n=$(printf '%s\n' $ids | grep -c . || true); failed=""
  if [ "$n" -eq 0 ]; then printf 'User: %s, Messages: 0, Not Deleted: No Messages matched\n' "$user" 1>&2; exit 60; fi
  if [ "$n" -eq 1 ]; then noun=Message; else noun=Messages; fi
  printf 'User: %s, Delete %s %s\n' "$user" "$n" "$noun"
  have() { grep -q "^$user,$1," "$GAM_MOCK_FIXTURES/messages.csv" && ! { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/deleted/$1" ]; }; }
  done_count=0
  set -- $ids
  while [ $# -gt 0 ]; do
    batch=""; k=0
    while [ $# -gt 0 ] && [ "$k" -lt 50 ]; do batch="$batch $1"; k=$((k + 1)); shift; done
    bad=""
    for id in $batch; do have "$id" || bad=1; done
    if [ -n "$bad" ]; then
      shown=$(printf '%s\n' $batch | head -n 5 | paste -sd, -); [ "$k" -gt 5 ] && shown="$shown,..."
      printf '  User: %s, Message: %s, Delete Failed: Invalid message id(s) (%s-%s/%s)\n' "$user" "$shown" "$((done_count + 1))" \
        "$((done_count + k))" "$n" 1>&2
      failed=1; done_count=$((done_count + k)); continue
    fi
    for id in $batch; do
      done_count=$((done_count + 1)); of=""; [ "$n" -gt 1 ] && of=" ($done_count/$n)"
      if [ -n "${GAM_MOCK_STATE:-}" ]; then mkdir -p "$GAM_MOCK_STATE/deleted"; : > "$GAM_MOCK_STATE/deleted/$id"; fi
      # GAM skips a batch on serviceNotAvailable without a word, exit 0. $GAM_MOCK_STATE/gmail_unavailable.
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/gmail_unavailable" ]; then rm -f "$GAM_MOCK_STATE/deleted/$id"; continue; fi
      printf '  User: %s, Message: %s, Deleted%s\n' "$user" "$id" "$of"
    done
  done
  [ -z "$failed" ] || exit 50
  exit 0
fi

if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "messages" ] && [ "${5:-}" = "query" ] \
    && case "${6:-}" in rfc822msgid:*|in:scheduled) true ;; *) false ;; esac; then
  user=$2; query=$6
  shift 6
  spamtrash=""; all=""; labels=""; dates=""; most=0
  while [ $# -gt 0 ]; do
    word=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '_')
    case "$word" in
      includespamtrash) spamtrash=1; shift ;;
      maxtoprint)
        [ $# -ge 2 ] || missing_arg "integer x>=0"
        case "$2" in ''|*[!0-9]*) usage_error "Invalid argument: Expected <integer x>=0>" ;; esac
        most=$2; shift 2 ;;
      headers)
        [ $# -ge 2 ] || missing_arg "String"
        [ "$2" = all ] || not_modelled "print messages with headers other than all"
        all=1; shift 2 ;;
      showlabels) labels=1; shift ;;
      showdate) dates=1; shift ;;
      *) not_modelled "an rfc822msgid: search with $1" ;;
    esac
  done
  { [ -n "$spamtrash" ] && [ -n "$all" ] && [ -n "$labels" ] && [ -n "$dates" ]; } \
    || not_modelled "an rfc822msgid: search other than the recipients read"
  [ -n "$query" ] || empty_arg "Query"
  set -f
  for term in $query; do
    case "$term" in
      *[*?[]*) not_modelled "a Gmail term like $term" ;;
      rfc822msgid:?*|in:?*|from:?*|to:?*) ;;
      newer_than:[0-9]*[dh]) case "${term#newer_than:}" in *[!0-9dh]*|*[dh]?*) not_modelled "a Gmail term like $term" ;; esac ;;
      *) not_modelled "a Gmail term like $term" ;;
    esac
  done
  set +f
  # Each term of the query, against one message: its Message-ID, its labels, and its header file (`Gmail-` lines aside).
  matches() {  # <message-id> <labels> <id>; the terms hold no glob character (refused above)
    for term in $query; do
      case "$term" in
        rfc822msgid:*) [ "$1" = "${term#rfc822msgid:}" ] || return 1 ;;
        in:*) want=$(printf '%s' "${term#in:}" | tr '[:lower:]' '[:upper:]')
              case " $2 " in *" $want "*) ;; *) return 1 ;; esac ;;
        newer_than:*) ;;
        from:*|to:*)
          [ -f "$GAM_MOCK_FIXTURES/message_headers/$3" ] || not_modelled "message $3's headers"
          case "$term" in from:*) names='^From:' ;; *) names='^(To|Cc|CC|Bcc|BCC):' ;; esac
          grep -E "$names" "$GAM_MOCK_FIXTURES/message_headers/$3" | grep -qiF -- "${term#*:}" || return 1 ;;
      esac
    done
    return 0
  }
  base="User
threadId
id
Date
Subject
From
Reply-To
To
Delivered-To
Content-Type
Message-ID
LabelsCount
Labels"
  header_only() { gam_row $(printf '%s' "$base" | tr '\n' ' '); }
  if ! known_user "$user"; then header_only; token_refused "$user" Print; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2
    header_only; exit 73
  fi
  printf 'Getting all Messages that match query ((%s)) for %s\n' "$query" "$user" 1>&2
  ids=""; labels_of=""
  while IFS=, read -r owner id message tags; do
    [ "$owner" = "$user" ] || continue
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/trashed/$id" ]; then now="$tags TRASH"; else now=$tags; fi
    matches "$message" "$now" "$id" || continue
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/deleted/$id" ]; then continue; fi
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/trashed/$id" ]; then tags="$tags TRASH"; fi
    ids="$ids $id"
    labels_of="$labels_of
$id $tags"
    # At most max_to_print (GAM's maxToProcess; 0 is no limit).
    set -- $ids
    if [ "$most" -gt 0 ] && [ "$#" -ge "$most" ]; then break; fi
  done < "$GAM_MOCK_FIXTURES/messages.csv"
  if [ -z "$ids" ]; then
    printf '\rGot 0 Messages that matched query ((%s)) for %s...\r\n' "$query" "$user" 1>&2
    header_only; exit 60
  fi
  rows=$(mktemp -d)
  trap 'rm -rf "$rows"' EXIT
  n=0
  for id in $ids; do
    n=$((n + 1)); data="$GAM_MOCK_FIXTURES/message_headers/$id"
    [ -f "$data" ] || not_modelled "message $id's headers"
    tags=$(printf '%s\n' "$labels_of" | sed -n "s/^$id //p")
    {
      printf 'User\t%s\nthreadId\t%s\nid\t%s\n' "$user" "$(sed -n 's/^Gmail-ThreadId: //p' "$data")" "$id"
      # Each header under its own name, a repeat numbered from 1 (headerCounts); Date is replaced below.
      awk '/^Gmail-/ { next } { name = substr($0, 1, index($0, ": ") - 1); value = substr($0, index($0, ": ") + 2)
             c = seen[name]++; if (c > 0) name = name " " c; if (name != "Date") print name "\t" value }' "$data"
      printf 'Date\t%s\n' "$(sed -n 's/^Gmail-InternalDate: //p' "$data")"
      set -- $tags
      printf 'LabelsCount\t%s\nLabels\t%s\n' "$#" "$tags"
    } > "$rows/$n"
  done
  extras=$(cut -f1 "$rows"/* | LC_ALL=C sort -u | while IFS= read -r name; do
    printf '%s\n' "$base" | grep -qxF -- "$name" || printf '%s\n' "$name"; done)
  columns="$base
$extras"
  printf '\rGot %s Messages that matched query ((%s)) for %s...\r\n' "$n" "$query" "$user" 1>&2
  # The header, then each message's cells in the same order.
  old_ifs=$IFS; IFS='
'
  set --
  for column in $columns; do [ -n "$column" ] && set -- "$@" "$column"; done
  IFS=$old_ifs
  gam_row "$@"
  i=0
  while [ "$i" -lt "$n" ]; do
    i=$((i + 1))
    old_ifs=$IFS; IFS='
'
    set --
    for column in $columns; do
      [ -n "$column" ] || continue
      set -- "$@" "$(awk -F '\t' -v k="$column" '$1 == k { print substr($0, length($1) + 2); exit }' "$rows/$i")"
    done
    IFS=$old_ifs
    gam_row "$@"
  done
  exit 0
fi

if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "messages" ]; then
  case "$*" in
    *FAILME*) echo "ERROR: 400: Bad Request - precondptionFailed: a representative GAM failure detail" 1>&2; exit 1 ;;
  esac
  # `print messages` has no formatjson mode — real GAM returns CSV. One row carries a bulk-mailer
  # style Return-Path (a bounce address unlike the From) so the mailbox-search flow has an
  # envelope-sender to surface. Made up: never paste a real message's headers in here.
  cat <<'EOF'
User,id,Subject,From,Date,Return-Path
someone@example.com,msg_1001,Your receipt,billing@vendor.example,"Mon, 23 Jun 2026 14:29:10 +0000",<fixture-bounce-0001@bounces.vendor.example>
someone@example.com,msg_1002,Weekly digest,news@vendor.example,"Tue, 24 Jun 2026 09:00:00 +0000",<bounce@vendor.example>
EOF
  exit 0
fi

# `gam print cros [query <QueryCrOS>] [fields <CrOSFieldNameList>] formatjson` -> GAM's CSV, a `deviceId` and a `JSON`
# column per device (doPrintCrOSDevices; Builder: Find Chromebooks). Every device, whatever the query or fields.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "cros" ]; then
  shift 2; fj=""
  while [ $# -gt 0 ]; do
    case "$1" in
      query) need_value $# "QueryCrOS"; shift 2 ;;
      fields) need_value $# "CrOSFieldNameList"; [ -n "$2" ] || empty_arg "CrOSFieldNameList"; shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print cros with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print cros without formatjson"
  print_formatjson deviceId cros.json
  exit 0
fi

# `<user> print filelist showmimetype gscript fields <DriveFieldNameList> formatjson` -> GAM's CSV, `Owner`, `id`, `name` and a
# `JSON` column per file (printFileList, gam/__init__.py:61056-61700 at 7.48.30; the compromised-account check's Apps Script
# projects): the projects in mock_gam/script_projects.tsv the user owns (an owner, a tab, the file as GAM's JSON prints it),
# exit 0. GAM puts the MIME type into Drive's query beside its default `'me' in owners`, so only the user's own files of that
# type, the bin's included (no excludetrashed). printFileList exits 60 whenever it printed no row (`if not csvPF.rows:
# setSysExitRC(NO_ENTITIES_FOUND_RC)`), overwriting each failure's own code: none is "Got 0 Drive Files/Folders … for <u>…"
# (written once files.list returned) and the titles alone; a refused token is its warning before any listing ("User: <u>, User
# Print Failed: …"); Drive off is GAM_MOCK_STATE/nodrive/<user>, the listing begun and then userDriveServiceNotEnabledWarning;
# GAM_MOCK_STATE/quiet/<user> a refresh error handleOAuthTokenError drops without a word (REFRESH_PERM_ERRORS); all 60. Only
# this form: that MIME type, the app's fields (GAM fetches only those named; any other isn't modelled), formatjson; any other
# option is refused as not modelled, and any other `print filelist` falls to the refusal below. Header order approximate.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "filelist" ] \
   && [ "$(printf '%s' "${5:-}" | tr '[:upper:]' '[:lower:]' | tr -d '_')" = showmimetype ]; then
  user=$2; shift 4; mime=""; fields=""; fj=""
  while [ $# -gt 0 ]; do
    word=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '_')
    case "$word" in
      showmimetype) need_value $# "MimeTypeList"; mime=$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]'); shift 2 ;;
      fields) need_value $# "DriveFieldNameList"; fields=$2; shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print filelist with $1" ;;
    esac
  done
  [ "$mime" = gscript ] || not_modelled "print filelist other than the Apps Script projects (showmimetype gscript)"
  [ -n "$fj" ] || not_modelled "print filelist without formatjson"
  for field in $(printf '%s' "$fields" | tr ',' ' '); do
    case "$field" in id|name|createdtime|modifiedtime|trashed|lastmodifyinguser) ;; *) not_modelled "print filelist field $field" ;; esac
  done
  for field in id name createdtime modifiedtime trashed lastmodifyinguser; do
    case ",$fields," in *",$field,"*) ;; *) not_modelled "print filelist without field $field (the fixture holds it; GAM fetches only the fields named)" ;; esac
  done
  none="Owner,id,name,owners.emailAddress,JSON"
  if ! known_user "$user"; then
    printf 'User: %s, User Print Failed: invalid_grant: Invalid email or User ID\n' "$user" 1>&2; echo "$none"; exit 60
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$user" ]; then echo "$none"; exit 60; fi
  query="'me' in owners and (mimeType = 'application/vnd.google-apps.script')"
  printf 'Getting all Drive Files/Folders that match query (%s) for %s\n' "$query" "$user" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nodrive/$user" ]; then
    printf 'User: %s, Drive Service/App not enabled\n' "$user" 1>&2; echo "$none"; exit 60
  fi
  owned=$(awk -F '\t' -v who="$user" '$1 == who { print substr($0, length($1) + 2) }' "$GAM_MOCK_FIXTURES/script_projects.tsv")
  n=$(printf '%s' "$owned" | grep -c . || true)
  if [ "$n" -eq 1 ]; then noun="Drive File/Folder"; else noun="Drive Files/Folders"; fi
  printf '\rGot %s %s that matched query (%s) for %s...\r\n' "$n" "$noun" "$query" "$user" 1>&2
  if [ "$n" -eq 0 ]; then echo "$none"; exit 60; fi
  echo "Owner,id,name,JSON"
  printf '%s\n' "$owned" | while IFS= read -r record; do
    gam_row "$user" "$(json_text id "$record")" "$(json_text name "$record")" "$record"
  done
  exit 0
fi

# A folder of mixed ownership (roadmap 4.8): drive_folders.tsv holds, per folder, its owner and each item under it at any
# depth (a `-` item: the folder is empty). Under GAM_MOCK_STATE, folder_moved.tsv names the files a move took into a drive
# and folder_copied.tsv those a copy made there, so the count read after a move sees only what is left.
folder_items() {  # <folder>: the item records under it, minus those a move took
  TAB=$(printf '\t')
  grep "^$1$TAB" "$GAM_MOCK_FIXTURES/drive_folders.tsv" | cut -f 3 | grep -v '^-$' | while IFS= read -r record; do
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/folder_moved.tsv" ] \
      && grep -qx "$(json_text id "$record")" "$GAM_MOCK_STATE/folder_moved.tsv"; then continue; fi
    printf '%s\n' "$record"
  done
}
folder_owner() { grep "^$1$(printf '\t')" "$GAM_MOCK_FIXTURES/drive_folders.tsv" | head -n 1 | cut -f 2; }
item_owner() { printf '%s' "$1" | sed -n 's/.*"owners": \[{[^]]*"emailAddress": "\([^"]*\)".*/\1/p'; }
# `user <u> print filelist select id:<folder> showparent showownedby any excludetrashed fields id,name,mimeType,owners
# formatjson`, read as the folder's owner: the folder's own row first (showparent), then each item under it not in the trash.
# A folder Google doesn't show the person (not in the fixture, or someone else's) is notFound: entityActionFailedWarning sets
# 50, then printFileList's "no row" sets 60 over it (setSysExitRC is last-wins), so the titles alone and exit 60 — the same
# exit an empty folder would give without showparent. The titles with rows are approximate (Owner,id,name,JSON).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "filelist" ] && [ "${5:-}" = "select" ] \
  && [ "${6#id:}" != "${6:-}" ]; then
  { [ $# -eq 13 ] && [ "$7" = showparent ] && [ "$8" = showownedby ] && [ "$9" = any ] && [ "${10}" = excludetrashed ] \
    && [ "${11}" = fields ] && [ "${13}" = formatjson ]; } \
    || not_modelled "print filelist select id:<folder> other than showparent showownedby any excludetrashed fields … formatjson"
  [ "${12}" = "id,name,mimeType,owners" ] || not_modelled "print filelist select id:<folder> with fields ${12}"
  user=$(lower "$2"); folder=${6#id:}
  if ! known_user "$user"; then
    printf 'User: %s, User Print Failed: invalid_grant: Invalid email or User ID\n' "$user" 1>&2
    echo "Owner,id,name,owners.emailAddress"; exit 60
  fi
  if [ "$(folder_owner "$folder")" != "$user" ]; then
    printf 'User: %s, Drive Folder/File: %s, Print Failed: Not Found\n' "$user" "$folder" 1>&2
    echo "Owner,id,name,owners.emailAddress"; exit 60
  fi
  echo "Owner,id,name,JSON"
  gam_row "$user" "$folder" "$folder" \
    "{\"id\": \"$folder\", \"mimeType\": \"application/vnd.google-apps.folder\", \"name\": \"$folder\", \"owners\": [{\"emailAddress\": \"$user\"}]}"
  folder_items "$folder" | while IFS= read -r record; do
    case "$record" in *'"trashed": true'*) continue ;; esac
    gam_row "$user" "$(json_text id "$record")" "$(json_text name "$record")" "$record"
  done
  exit 0
fi

# A shared drive's files (roadmap 4.7, the Builder's "List a shared drive's files"), read as a member: only `select
# shareddriveid <id> showownedby any fields <the app's fields> formatjson`. Data: shared_drive_files.tsv (drive id, a file).
# Someone not among the drive's members (shared_drive_acls.tsv, or GAM_MOCK_STATE's copy once a member change made one) gets
# Google's notFound, which printFileList passes to entityActionFailedWarning: "User: <u>, Shared Drive ID: <id>, Print
# Failed: …", exit 50. A drive with no file writes the no-data titles (Owner,id,name,owners.emailAddress with formatjson
# and fields) and exits 60, as printFileList does with no row. The titles with rows are approximate (Owner,id,name,JSON).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "filelist" ] && [ "${5:-}" = "select" ]; then
  { [ $# -eq 12 ] && [ "$6" = shareddriveid ] && [ "$8" = showownedby ] && [ "$9" = any ] && [ "${10}" = fields ] \
    && [ "${12}" = formatjson ]; } || not_modelled "print filelist select other than shareddriveid <id> showownedby any fields … formatjson"
  [ "${11}" = "id,name,mimeType,modifiedTime,lastModifyingUser,webViewLink" ] \
    || not_modelled "print filelist select with fields ${11} (the fixture holds the app's; GAM fetches only those named)"
  user=$(lower "$2"); sd_id=$7; TAB=$(printf '\t')
  if ! known_user "$user"; then
    printf 'User: %s, User Print Failed: invalid_grant: Invalid email or User ID\n' "$user" 1>&2
    echo "Owner,id,name,owners.emailAddress"; exit 60
  fi
  acls="$GAM_MOCK_FIXTURES/shared_drive_acls.tsv"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/drive_acls.tsv" ]; then acls="$GAM_MOCK_STATE/drive_acls.tsv"; fi
  if ! grep "^$sd_id$TAB" "$acls" | grep -q "\"emailAddress\": \"$user\""; then
    printf 'User: %s, Shared Drive ID: %s, Print Failed: Shared drive not found: %s.\n' "$user" "$sd_id" "$sd_id" 1>&2
    echo "Owner,id,name,owners.emailAddress"; exit 50
  fi
  if ! grep -q "^$sd_id$TAB" "$GAM_MOCK_FIXTURES/shared_drive_files.tsv"; then echo "Owner,id,name,owners.emailAddress"; exit 60; fi
  echo "Owner,id,name,JSON"
  grep "^$sd_id$TAB" "$GAM_MOCK_FIXTURES/shared_drive_files.tsv" | cut -f 2 | while IFS= read -r record; do
    gam_row "$user" "$(json_text id "$record")" "$(json_text name "$record")" "$record"
  done
  exit 0
fi

# `gam user <email> print filelist [query <String>] fields <DriveFieldNameList> formatjson` -> GAM's CSV, `Owner`, `id`,
# `name`, the flattened owners, and a `JSON` column per file (printFileList; Builder: Find Drive files). `owners` in the
# JSON is Drive's list of objects. printFileList exits 60 when it printed no row; a refused token is its warning first.
# Every file for any user, whatever the query (the owners columns' exact set is approximate).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "filelist" ]; then
  user=$2; shift 4; fj=""
  while [ $# -gt 0 ]; do
    case "$1" in
      query) need_value $# "QueryDriveFile"; shift 2 ;;
      fields) need_value $# "DriveFieldNameList"; [ -n "$2" ] || empty_arg "DriveFieldNameList"; shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print filelist with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print filelist without formatjson"
  if ! known_user "$(lower "$user")"; then
    printf 'User: %s, User Print Failed: invalid_grant: Invalid email or User ID\n' "$user" 1>&2
    echo "Owner,id,name,owners.emailAddress,JSON"
    exit 60
  fi
  echo "Owner,id,name,owners,owners.0.displayName,owners.0.emailAddress,JSON"
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    gam_row "$user" "$(json_text id "$record")" "$(json_text name "$record")" 1 \
      "$(json_text displayName "$record")" "$(json_text emailAddress "$record")" "$record"
  done < "$GAM_MOCK_FIXTURES/drive_files.json"
  exit 0
fi

# `gam <UserTypeEntity> show backupcodes|verificationcodes` (no options) -> text; a Builder sensitive
# read. The canned codes are what the audit must never contain.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "show" ] && { [ "${4:-}" = "backupcodes" ] || [ "${4:-}" = "verificationcodes" ]; }; then
  [ $# -eq 4 ] || invalid_arg "$5"
  check_exists "User" "$2"
  printf 'User: %s, Backup Verification Codes (2)\n  1: 11112222\n  2: 33334444\n' "$2"
  exit 0
fi

# `gam user <u> print forward` (printShowForward): `User,forwardEnabled,forwardTo,disposition`, the address and disposition only
# while on. carol@ forwards to her own address; with GAM_MOCK_STATE, `forward` below keeps what it set.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "forward" ]; then
  user=$(lower "$2")
  enabledonly=""
  if [ $# -eq 5 ] && [ "$(lower "$5")" = "enabledonly" ]; then enabledonly=1   # the parallel mail review (docs/scale.md)
  elif [ $# -ne 4 ]; then not_modelled "print forward with $5"; fi
  titles='User,forwardEnabled,forwardTo,disposition'
  need_user "$user" Print
  # A refused token GAM drops without a word (buildGAPIServiceObject, `if not gmail: continue`): the titles alone, exit 0.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$user" ]; then printf '%s\n' "$titles"; exit 0; fi
  printf 'Getting Forward Enabled for %s\n' "$user" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; printf '%s\n' "$titles"; exit 73
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/forward/$user" ]; then
    row="$user,$(cat "$GAM_MOCK_STATE/forward/$user")"
  else
    case "$user" in
      carol@example.com) row="$user,True,carol.home@example.org,leaveInInbox" ;;
      *) row="$user,False,," ;;
    esac
  fi
  printf '%s\n' "$titles"
  case "$row" in "$user,True,"*) printf '%s\n' "$row" ;; *) [ -n "$enabledonly" ] || printf '%s\n' "$row" ;; esac
  exit 0
fi

# `gam user <u> print sendas verifyonly` (printShowSendAs): a row per address Gmail lists, the primary first, each signature a
# True/False (verifyonly). Column order approximate; the app reads by name. carol@ can also send as an outside address; with
# GAM_MOCK_STATE, one `delete sendas` removed is left out.
sendas_deleted() { [ -n "${GAM_MOCK_STATE:-}" ] && grep -qixF -- "$2" "$GAM_MOCK_STATE/sendas_deleted/$1" 2>/dev/null; }
sendas_of() {  # <user>: each address the user can send as, beyond the primary, one per line
  case "$1" in carol@example.com) printf 'billing.desk@example.net\n' ;; esac
}
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "sendas" ]; then
  user=$(lower "$2")
  [ "$#" -eq 5 ] && [ "$5" = "verifyonly" ] || not_modelled "print sendas with ${5:-no options}"
  titles='User,displayName,isDefault,isPrimary,replyToAddress,sendAsEmail,signature,treatAsAlias,verificationStatus'
  need_user "$user" Print
  printf 'Getting SendAs Addresses for %s\n' "$user" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; printf '%s\n' "$titles"; exit 73
  fi
  printf '%s\n%s,,True,True,,%s,False,,\n' "$titles" "$user" "$user"
  sendas_of "$user" | while IFS= read -r address; do
    sendas_deleted "$user" "$address" || printf '%s,Billing Desk,False,False,,%s,False,False,accepted\n' "$user" "$address"
  done
  exit 0
fi

# `gam user <u> delete sendas <EmailAddressEntity>` (deleteInfoSendAs): "User: <u>, Delete 1 SendAs Address", then the address
# indented, "Deleted"; one Gmail doesn't list fails notFound, the primary cannotDeletePrimarySendAs (exit 50; the API's words
# approximate). Only one plain address is modelled: GAM splits on commas and whitespace, and reads a file for a list selector.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "delete" ] && [ "${4:-}" = "sendas" ]; then
  user=$(lower "$2")
  [ $# -ge 5 ] || missing_arg "EmailAddressEntity"
  [ $# -eq 5 ] || invalid_arg "$6"
  case "$5" in *@*) ;; *) not_modelled "delete sendas $5" ;; esac
  case "$5" in *[,[:space:]]*) not_modelled "a send-as list like $5" ;; esac
  address=$(lower "$5")
  need_user "$user" Delete
  printf 'User: %s, Delete 1 SendAs Address\n' "$user"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf '  User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; exit 73
  fi
  if [ "$address" = "$user" ]; then
    printf '  User: %s, SendAs Address: %s, Delete Failed: Cannot delete the primary send-as address\n' "$user" "$address" 1>&2; exit 50
  fi
  if sendas_deleted "$user" "$address" || ! sendas_of "$user" | grep -qixF -- "$address"; then
    printf '  User: %s, SendAs Address: %s, Delete Failed: Not Found\n' "$user" "$address" 1>&2; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then mkdir -p "$GAM_MOCK_STATE/sendas_deleted"; printf '%s\n' "$address" >> "$GAM_MOCK_STATE/sendas_deleted/$user"; fi
  printf '  User: %s, SendAs Address: %s, Deleted\n' "$user" "$address"
  exit 0
fi

# `gam print admins user <u>` (doPrintShowAdmins): "Getting all Admin Role Assignments" then PRINT_ADMIN_TITLES and a row per role
# assigned to the person directly. alice@ is the super admin (_SEED_ADMIN_ROLE is that role's name); others hold none. An address
# that isn't a user is userNotFound: entityUnknownWarning, exit 56.
# `gam print admins recursive` (audit runs, F3): every assignment, a group's expanded to a row per member user with
# assignedToUser and assignedToGroup both set (doPrintShowAdmins at the 7.52.04 tag). alice@ is super admin directly; the
# it-admins@ group holds help desk admin and its member is bob@, who is suspended; a service account holds a role too, a row
# with no user. GAM_MOCK_STATE/denied/admins is ClientAPIAccessDeniedExit, 12, before any row.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "admins" ] && [ "${3:-}" = "recursive" ]; then
  [ $# -eq 3 ] || not_modelled "print admins recursive with $4"
  printf 'Getting all Admin Role Assignments\n' 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/admins" ]; then
    printf '\nERROR: Not Authorized to access this resource/api\n' 1>&2; exit 12
  fi
  printf 'roleAssignmentId,roleId,role,assignedTo,assignedToUser,assignedToGroup,assignedToServiceAccount,assignedToUnknown,'
  printf 'scopeType,orgUnitId,orgUnit,expirationDetails.expireTime\n'
  printf '9170001,9170000,_SEED_ADMIN_ROLE,100000000000000000001,alice@example.com,,,False,CUSTOMER,,,\n'
  printf '9170002,9170005,_HELP_DESK_ADMIN_ROLE,100000000000000000002,bob@example.com,it-admins@example.com,,False,CUSTOMER,,,\n'
  printf '9170003,9170006,_GROUPS_ADMIN_ROLE,104455,,,reports-bot@example-project.iam.gserviceaccount.com,False,CUSTOMER,,,\n'
  # GAM_MOCK_STATE/admin_unnamed: holders GAM couldn't name. _setNamesFromIds asks convertUIDtoEmailAddressWithType, whose
  # getUserEmailFromID passes over forbidden, badRequest, backendError, systemError and serviceNotAvailable; the bare ID comes
  # back as type `unknown`, so the row has assignedToUnknown True and no address, and GAM exits 0 without a word. carol's ID
  # (the directory has it), and an it-admins@ member expanded by `recursive` that no read can name.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/admin_unnamed" ]; then
    printf '9170004,9170007,_USER_MANAGEMENT_ADMIN_ROLE,100000000000000000003,,,,True,CUSTOMER,,,\n'
    printf '9170005,9170005,_HELP_DESK_ADMIN_ROLE,100000000000000000077,,it-admins@example.com,,True,CUSTOMER,,,\n'
  fi
  exit 0
fi
if [ "${1:-}" = "print" ] && [ "${2:-}" = "admins" ]; then
  [ "${3:-}" = "user" ] && [ $# -eq 4 ] || not_modelled "print admins ${3:-} ${5:-}"
  user=$(lower "$4")
  printf 'Getting all Admin Role Assignments\n' 1>&2
  in_directory "$user" || does_not_exist "Administrator" "$4"
  printf 'roleAssignmentId,roleId,role,assignedTo,assignedToUser,assignedToGroup,assignedToServiceAccount,assignedToUnknown,'
  printf 'scopeType,orgUnitId,orgUnit,expirationDetails.expireTime\n'
  case "$user" in alice@example.com)
    if [ -z "${GAM_MOCK_STATE:-}" ] || ! grep -qx 9170001 "$GAM_MOCK_STATE/admins_deleted" 2>/dev/null; then
      printf '9170001,9170000,_SEED_ADMIN_ROLE,1001,alice@example.com,,,False,CUSTOMER,,,\n'
    fi ;;
  esac
  exit 0
fi
# `gam delete admin <RoleAssignmentId>` (doDeleteAdmin at the 7.52.04 tag): exactly one argument, then the API. An ID Google
# doesn't have is notFound/invalidInput → entityActionFailedWarning on stderr, exit ACTION_FAILED_RC (50); the assignments
# are the ones `print admins` lists. Under GAM_MOCK_STATE a deleted one is gone from `print admins user` and a second delete
# fails the same way.
if [ "${1:-}" = "delete" ] && [ "${2:-}" = "admin" ]; then
  [ -n "${3:-}" ] || missing_arg "RoleAssignmentId"
  [ $# -eq 3 ] || invalid_arg "$4"
  gone=""
  if [ -n "${GAM_MOCK_STATE:-}" ] && grep -qx "$3" "$GAM_MOCK_STATE/admins_deleted" 2>/dev/null; then gone=1; fi
  case "$3" in
    9170001|9170002|9170003|9170004|9170005) ;;
    *) gone=1 ;;
  esac
  if [ -n "$gone" ]; then
    printf 'Admin Role Assignment: %s, Delete Failed: Does not exist\n' "$3" 1>&2; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then printf '%s\n' "$3" >> "$GAM_MOCK_STATE/admins_deleted"; fi
  printf 'Admin Role Assignment: %s, Deleted\n' "$3"
  exit 0
fi
# `gam create admin <EmailAddress> <RoleItem> customer|(org_unit <OrgUnitItem>)` (roadmap 5.1; doCreateAdmin, getRoleId at
# the 7.52.05 tag), in GAM's order: the holder (a user, else a group; neither ends the command, entityDoesNotExistExit, 56),
# the role by its name as roles.list gives it, without case (one it doesn't have is a usage error listing the names, 2),
# then the scope (an org unit it can't find ends it too, 56). Google refuses a role the holder has at that scope (Duplicate)
# and Super Admin over one org unit (invalid), both entityActionFailedWarning, 50. GAM_MOCK_STATE/admin_internal_error is
# Google's internalError: GAM tries it 10 times (a default retry reason; about 5 min of backoff, a line on stderr for each
# retry after the third, Retry: 4/10 to 9/10), then from 7.57.04 reports it, Create Failed, 50 (through 7.56.04 it passed over
# it at exit 0 with no word); whether the role was given is unknown either way. Live, the app's 120 s write timeout ends GAM
# in its sixth backoff, so the operator sees a timeout, also an unknown: this branch is GAM's answer when it isn't stopped.
# Under GAM_MOCK_STATE each grant is kept in admins_created and a second is Duplicate. Wording approximate.
if [ "${1:-}" = "create" ] && [ "${2:-}" = "admin" ]; then
  { [ $# -eq 5 ] && [ "$5" = customer ]; } || { [ $# -eq 6 ] && [ "$5" = org_unit ]; } \
    || not_modelled "create admin other than <holder> <role> customer|org_unit <unit>"
  holder=$(lower "$3")
  if known_user "$holder"; then kind=User; elif is_group "$holder"; then kind=Group; else does_not_exist_exit "User" "$holder"; fi
  role_names="_groups_admin_role|_help_desk_admin_role|_seed_admin_role|_user_management_admin_role"
  case "$(lower "$4")" in
    _groups_admin_role|_help_desk_admin_role|_seed_admin_role|_user_management_admin_role) ;;
    *) invalid_choice "$4" "$role_names" ;;
  esac
  scope=CUSTOMER
  if [ "$5" = org_unit ]; then
    unit=$(org_path "$6")
    is_org_unit "$unit" || does_not_exist_exit "Organizational Unit" "$6"
    scope="ORG_UNIT $unit"
    if [ "$(lower "$4")" = _seed_admin_role ]; then
      printf 'Administrator: %s, Create Failed: Invalid Input: scope type\n' "$3" 1>&2; exit 50
    fi
  fi
  grant="$holder	$(lower "$4")	$scope"
  if { [ "$holder" = alice@example.com ] && [ "$(lower "$4")" = _seed_admin_role ] && [ "$scope" = CUSTOMER ]; } \
     || { [ -n "${GAM_MOCK_STATE:-}" ] && grep -qxF -- "$grant" "$GAM_MOCK_STATE/admins_created" 2>/dev/null; }; then
    printf 'Administrator: %s, Admin Role: %s, Create Failed: Duplicate\n' "$3" "$4" 1>&2; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/admin_internal_error" ]; then
    for try in "4 16" "5 32" "6 60" "7 60" "8 60" "9 60"; do
      printf 'Temporary error: internalError - Internal error encountered., Backing off: %s seconds, Retry: %s/10\n' "${try#* }" "${try% *}" 1>&2
    done
    printf 'Administrator: %s, Admin Role: %s, Create Failed: Internal error encountered.\n' "$3" "$4" 1>&2; exit 50
  fi
  [ -z "${GAM_MOCK_STATE:-}" ] || printf '%s\n' "$grant" >> "$GAM_MOCK_STATE/admins_created"
  printf 'Admin Role Assignment: 9170100, Created: %s %s, Admin Role %s, Scope %s\n' "$kind" "$3" "$4" "$scope"
  exit 0
fi

# `gam user <u> print forwardingaddresses` (printShowForwardingAddresses): GAM acts as the person, so an address that
# isn't a user fails at the token, and Gmail off ($GAM_MOCK_STATE/nogmail/<u>) is exit 73 after its "Getting" line, with
# the titles alone. One row per address Gmail has, none for none: only alice@ has one.
gmail_off() { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$1" ]; }
gmail_read() {  # <user> <items> <titles>: the token, the "Getting" line, and Gmail off
  need_user "$1" Print "$3"
  printf 'Getting %s for %s\n' "$2" "$1" 1>&2
  if gmail_off "$1"; then printf 'User: %s, Gmail Service/App not enabled\n' "$1" 1>&2; printf '%s\n' "$3"; exit 73; fi
}
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "forwardingaddresses" ]; then
  user=$(lower "$2")
  [ $# -eq 4 ] || not_modelled "print forwardingaddresses with $5"
  titles='User,forwardingEmail,verificationStatus'
  gmail_read "$user" "Forwarding Addresses" "$titles"
  printf '%s\n' "$titles"
  case "$user" in
    alice@example.com) printf '%s,fwd@example.com,accepted\n' "$user" ;;
  esac
  exit 0
fi

# `gam user <email> print delegates` (no formatjson) -> THAT user's delegates as plain CSV, like real GAM.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "delegates" ]; then
  if [ $# -eq 5 ] && [ "$(lower "$5")" = "shownames" ]; then   # the parallel mail review (docs/scale.md): names, as all users
    user=$(lower "$2")
    titles='User,delegateName,delegateAddress,delegationStatus'
    need_user "$user" Print "$titles"
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$user" ]; then printf '%s\n' "$titles"; exit 0; fi
    printf 'Getting all Delegates for %s\n' "$user" 1>&2
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
      printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; printf '%s\n' "$titles"; exit 73
    fi
    printf '%s\n' "$titles"
    for d in $(delegates_of "$user"); do
      name=$(sed -n "s/.*\"primaryEmail\": \"$d\", \"name\": {\"givenName\": \"\([^\"]*\)\", \"familyName\": \"\([^\"]*\)\".*/\1 \2/p" \
        "$GAM_MOCK_FIXTURES/print_users.json")
      printf '%s,%s,%s,accepted\n' "$user" "${name:-$d}" "$d"
    done
    exit 0
  fi
  [ $# -eq 4 ] || invalid_arg "$5"
  need_user "$2" Print "User,delegateAddress,delegationStatus"
  printf 'User,delegateAddress,delegationStatus\n'
  delegates_of "$2" | while IFS= read -r d; do
    if [ -n "$d" ]; then printf '%s,%s,accepted\n' "$2" "$d"; fi
  done
  exit 0
fi

# `gam user <u> print calendaracls primary formatjson` (printShowCalendarACLs) -> primaryEmail,calendarId,JSON: THAT
# user's rules, each rule's id, role and scope only (the JSON holds neither key column). Without formatjson GAM
# flattens each rule into columns this mock doesn't model.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "calendaracls" ]; then
  [ -n "${5:-}" ] || missing_arg "UserCalendarEntity"
  [ $# -ge 6 ] || not_modelled "print calendaracls without formatjson"
  [ "$6" = "formatjson" ] || invalid_arg "$6"
  [ $# -eq 6 ] || invalid_arg "$7"
  in_directory "$2" || not_a_user "$2" Print
  [ "$5" = "primary" ] || [ "$5" = "$2" ] || does_not_exist "Calendar" "$5"
  user="$2"
  acl() {  # <scope value> <role>: one user-scoped rule on this user's primary calendar
    gam_row "$user" "$user" "{\"id\": \"user:$1\", \"role\": \"$2\", \"scope\": {\"type\": \"user\", \"value\": \"$1\"}}"
  }
  echo "primaryEmail,calendarId,JSON"
  case "$user" in
    alice@example.com) rows_with calendar_acls.json "$user" "$user" ;;
    carol@example.com) acl "$user" owner; acl helpdesk@example.com reader ;;
    *) acl "$user" owner ;;
  esac
  exit 0
fi

# `gam print resources fields id,name,email,resourcetype,buildingid formatjson` (doPrintShowResourceCalendars) ->
# resourceId,resourceName,JSON; GAM writes buildingId as `id:<id>` beside a looked-up buildingName.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "resources" ]; then
  shift 2; fj=""
  while [ $# -gt 0 ]; do
    case "$1" in
      fields) need_value $# "ResourceFieldNameList"; [ -n "$2" ] || empty_arg "ResourceFieldNameList"; shift 2 ;;
      query) need_value $# "String"; shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print resources with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print resources without formatjson"
  print_formatjson "resourceId resourceName" resources.json
  exit 0
fi

# `gam all users print calendars ...` -> real GAM shape: CSV with a `primaryEmail` sibling column
# next to the per-row `JSON` blob (the owning user is NOT inside the JSON). Used for name search.
if [ "${1:-}" = "all" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "calendars" ]; then
  cat "$GAM_MOCK_FIXTURES/all_calendars.csv"
  exit 0
fi

# `gam user <u> print calendars fields <CalendarListFieldList> formatjson` (printShowCalendars) ->
# primaryEmail,calendarId,JSON. An address that isn't a user fails at the token. alice@ has her two; anyone else their
# primary calendar alone.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "calendars" ]; then
  user=$2; shift 4; fj=""; owned=""; hidden=""
  while [ $# -gt 0 ]; do
    case "$1" in
      fields) need_value $# "CalendarListFieldList"; [ -n "$2" ] || empty_arg "CalendarListFieldList"; shift 2 ;;
      formatjson) fj=1; shift ;;
      ownedsecondary) owned=1; shift ;;
      showhidden) hidden=1; shift ;;
      *) not_modelled "print calendars with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print calendars without formatjson"
  known_user "$(lower "$user")" || not_a_user "$user" Print
  # `ownedsecondary`: the calendars on that list the person is dataOwner of. calendarList.list leaves hidden entries out
  # unless showHidden: `user_owned_calendars/<u>.json` are the visible ones, `<u>.hidden.json` the hidden ones. Calendar
  # off (GAM_MOCK_STATE/nocalendar/<u>) fails after the "Getting" line, exit 73.
  if [ -n "$owned" ]; then
    # validateCalendar: a refused token GAM drops without a word (REFRESH_PERM_ERRORS), `if not cal: continue`: no
    # "Getting" line, the titles alone, exit 0 (GAM_MOCK_STATE/quiet/<u>; SwiftGamGui's mock models it the same).
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$(lower "$user")" ]; then echo "primaryEmail,calendarId,JSON"; exit 0; fi
    printf 'Getting Calendars for %s\n' "$user" 1>&2
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nocalendar/$(lower "$user")" ]; then
      printf 'User: %s, Calendar Service/App not enabled\n' "$user" 1>&2; exit 73
    fi
    echo "primaryEmail,calendarId,JSON"
    for file in "$GAM_MOCK_FIXTURES/user_owned_calendars/$(lower "$user").json" ${hidden:+"$GAM_MOCK_FIXTURES/user_owned_calendars/$(lower "$user").hidden.json"}; do
      [ -f "$file" ] || continue
      while IFS= read -r record; do
        [ -n "$record" ] || continue
        # GAM keeps those whose dataOwner is the person: one handed over has left this read.
        [ "$(calendar_owner "$(json_text id "$record")")" = "$(lower "$user")" ] || continue
        gam_row "$user" "$(json_text id "$record")" "$record"
      done < "$file"
    done
    exit 0
  fi
  # The same silent skip as above, for the plain list the calendar index reads (validateCalendar → handleOAuthTokenError,
  # softErrors): no "Getting" line, the titles alone, exit 0. The index tells it apart by the missing primary row.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$(lower "$user")" ]; then echo "primaryEmail,calendarId,JSON"; exit 0; fi
  echo "primaryEmail,calendarId,JSON"
  if [ "$user" = "alice@example.com" ]; then
    while IFS= read -r record || [ -n "$record" ]; do
      [ -n "$record" ] || continue
      gam_row "$user" "$(json_text id "$record")" "$record"
    done < "$GAM_MOCK_FIXTURES/user_calendars.json"
  else
    gam_row "$user" "$user" "{\"accessRole\": \"owner\", \"id\": \"$user\", \"primary\": true, \"summary\": \"$user\"}"
  fi
  # The same person's rows from the domain-wide fixture (what `all users print calendars` answers), past the ones above:
  # the calendar index reads each person this way since it went parallel (docs/scale.md), so one tenant answers both.
  tail -n +2 "$GAM_MOCK_FIXTURES/all_calendars.csv" | while IFS= read -r line; do
    [ "${line%%,*}" = "$(lower "$user")" ] || continue
    rest=${line#*,}; cid=${rest%%,*}
    [ "$cid" = "$(lower "$user")" ] && continue                                         # the primary, written above
    [ "$user" = "alice@example.com" ] && grep -qF "\"id\": \"$cid\"" "$GAM_MOCK_FIXTURES/user_calendars.json" && continue
    printf '%s\n' "$line"
  done
  exit 0
fi

# `gam calendars <id> print calendaracls formatjson` (doCalendarsPrintShowACLs) -> calendarId,JSON.
if [ "${1:-}" = "calendars" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "calendaracls" ]; then
  [ $# -ge 5 ] || not_modelled "print calendaracls without formatjson"
  [ "$5" = "formatjson" ] || invalid_arg "$5"
  [ $# -eq 5 ] || invalid_arg "$6"
  echo "calendarId,JSON"
  case "$2" in
    *orphan*) rows_with calendar_acls_orphan.json "$2" ;;  # sole owner is a suspended user
    *coowned*|*bobdata*) rows_with calendar_acls_coowned.json "$2" ;;  # alice, carol and bob all own it
    *)        rows_with calendar_acls.json "$2" ;;
  esac
  exit 0
fi

# A secondary calendar's one data owner (Calendars resource dataOwner): the account that created it, which
# may not be the first owner in its ACL. *coowned*: carol, though alice is listed first; *bobdata*: bob,
# who is suspended, with active co-owners.
data_owner_of() {  # <calendar id>
  case "$1" in
    *orphan*|*bobdata*) echo bob@example.com ;;
    *coowned*) echo carol@example.com ;;
    *) echo alice@example.com ;;
  esac
}

# `gam calendars <id> print settings fields <CalendarSettingsFieldList> formatjson` (doCalendarsPrintShowSettings, one
# calendars.get as the admin) -> calendarId,JSON with the fields asked for, sort_keys. `dataowner` is in GAM 7.52.01's
# CALENDAR_SETTINGS_FIELDS_CHOICE_MAP though the reference omits it; only `id,dataowner` is modelled. An unknown
# calendar is entityActionFailedWarning, ACTION_FAILED_RC.
if [ "${1:-}" = "calendars" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "settings" ]; then
  [ $# -eq 7 ] && [ "$5" = fields ] && [ "$7" = formatjson ] || not_modelled "print settings other than fields … formatjson"
  [ "$(lower "$6")" = "id,dataowner" ] || not_modelled "print settings fields $6"
  case "$2" in *missing*|*nonexistent*)
    printf 'Calendar: %s, Print Failed: Not Found\n' "$2" 1>&2; exit 50 ;;
  esac
  echo "calendarId,JSON"
  gam_row "$2" "{\"dataOwner\": \"$(data_owner_of "$2")\", \"id\": \"$2\"}"
  exit 0
fi
# `gam calendars <id> print events [query <S>] [after <T>] [before <T>] [eventid <id>] fields <…> formatjson`
# (_validateCalendarGetEvents, _printCalendarEvent) -> calendarId,id,JSON. `eventid` answers that one event, not every
# event; one that doesn't exist is entityActionFailedWarning, ACTION_FAILED_RC, with the titles alone (Google's words
# approximate). A list that finds nothing is NO_ENTITIES_FOUND_RC (a NOMATCH query here). The query otherwise selects
# nothing. `after`/`before` are timeMin/timeMax (TYPE_DATETIME, getTimeOrDeltaFromNow): a bare yyyy-mm-dd is midnight in
# GAM's timezone (UTC here), a full time keeps its offset; Google keeps an event whose END is after timeMin and whose
# START is before timeMax, compared as instants. A day or time that isn't one (Feb 30, hour 25) is GAM's usage error
# (wording approximate); the grammar's relative times and now/today/never aren't modelled.
event_epoch() {  # <yyyy-mm-dd | yyyy-mm-dd(T| )hh:mm[:ss[.ms]](Z|±hh:mm)>: seconds since the epoch, or nothing
  t=$(printf '%s' "$1" | sed -E 's/^([0-9-]{10}) /\1T/; s/\.[0-9]+(Z|[+-])/\1/')
  case "$t" in
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) t="${t}T00:00:00Z" ;;
    *T[0-9][0-9]:[0-9][0-9][Z+-]*) t=$(printf '%s' "$t" | sed 's/\(T[0-9][0-9]:[0-9][0-9]\)/\1:00/') ;;
  esac
  printf '%s' "$t" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](Z|[+-][0-9]{2}:[0-9]{2})$' \
    || return 0
  day=${t%%T*}
  # macOS's date rolls a day that isn't one over (Feb 30 -> Mar 2); GNU's refuses it. Both must read it back the same.
  # `|| true`: under set -eu, dash (CI's Linux /bin/sh) exits on a failed assignment from $(...), so GNU's refusal
  # would end the mock silently with 1 instead of reaching GAM's usage error.
  back=$(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "${day}T00:00:00Z" +%Y-%m-%d 2>/dev/null \
    || date -u -d "$day" +%Y-%m-%d 2>/dev/null || true)
  [ "$back" = "$day" ] || return 0
  bsd=$(printf '%s' "$t" | sed 's/Z$/+0000/; s/\([+-][0-9][0-9]\):\([0-9][0-9]\)$/\1\2/')
  date -j -f '%Y-%m-%dT%H:%M:%S%z' "$bsd" +%s 2>/dev/null || date -d "$t" +%s 2>/dev/null || true
}
event_when() {  # <start|end> <json line>: that side's dateTime (or all-day date)
  printf '%s' "$2" | sed -n "s/.*\"$1\": {\"date[A-Za-z]*\": \"\([^\"]*\)\".*/\1/p"
}
if [ "${1:-}" = "calendars" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "events" ]; then
  cal=$2; shift 4; fj=""; only=""; tmin=""; tmax=""
  while [ $# -gt 0 ]; do
    case "$1" in
      after|before)
        need_value $# "String"
        case "$(lower "$2")" in [+-][0-9]*|now|today|never) not_modelled "print events $1 $2" ;; esac
        e=$(event_epoch "$2")
        # getTimeOrDeltaFromNow: a bare day fails strptime (YYYYMMDD_FORMAT_REQUIRED), anything else arrow.get
        # (YYYYMMDDTHHMMSS_FORMAT_REQUIRED), both invalidArgumentExit.
        if [ -z "$e" ]; then
          case "$2" in
            [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) usage_error "Invalid argument: Expected <yyyy-mm-dd>" ;;
            *) usage_error "Invalid argument: Expected <yyyy-mm-ddThh:mm:ss[.fff](Z|(+|-(hh:mm)))>" ;;
          esac
        fi
        if [ "$1" = after ]; then tmin=$e; else tmax=$e; fi
        shift 2 ;;
      query) need_value $# "String"; shift 2 ;;
      eventid) need_value $# "EventId"; only=$2; shift 2 ;;
      fields) need_value $# "EventFieldNameList"; [ -n "$2" ] || empty_arg "EventFieldNameList"; shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print events with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print events without formatjson"
  echo "calendarId,id,JSON"
  if [ -n "$only" ] && ! grep -qF "\"id\": \"$only\"" "$GAM_MOCK_FIXTURES/events.json"; then
    printf 'Calendar: %s, Event: %s, Print Failed: Not Found\n' "$cal" "$only" 1>&2
    exit 50
  fi
  case "$ARGS" in *NOMATCH*) exit 60 ;; esac
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    id=$(json_text id "$record")
    if [ -n "$tmin" ] && [ "$(event_epoch "$(event_when end "$record")")" -le "$tmin" ]; then continue; fi
    if [ -n "$tmax" ] && [ "$(event_epoch "$(event_when start "$record")")" -ge "$tmax" ]; then continue; fi
    if [ -z "$only" ] || [ "$only" = "$id" ]; then gam_row "$cal" "$id" "$record"; fi
  done < "$GAM_MOCK_FIXTURES/events.json"
  exit 0
fi

# `gam user <admin> check serviceaccount (scope|scopes <APIScopeURLList>)*`, as the vendored 7.48.11
# build's checkServiceAccount prints it: `{label:73} PASS`, then each scope checked, sorted, as
# `  {scope:73} PASS (j/n)`. A scope asked for must be a SERVICE-ACCOUNT scope (lowercased, commas or
# spaces between) or GAM exits with an invalid choice — admin.directory.* are client-access scopes (the
# admin token, `gam oauth create`) and are refused here as GAM refuses them. The simulated tenant
# authorized exactly the scopes GamGUI pre-fills (core/setup.py DWD_SCOPES), and the Sheets one its link offers
# (SHEETS_SCOPE; less any listed in GAM_MOCK_STATE/dwd_missing, which a todrive upload reads too). A bare check asks about
# GAM's own larger default set, so its extra scopes FAIL and GAM exits SCOPES_NOT_AUTHORIZED_RC (10).
# A `*partialdwd*` admin's tenant authorized all of those but gmail.settings.sharing and tasks. On a FAIL,
# checkServiceAccount appends userinfo.email to the scopes checked and prints SCOPE_AUTHORIZATION_FAILED
# with the short link and the admin.google.com one (clientScopeToAdd = those scopes, sorted; authuser =
# the admin) — all on STDOUT (printLine), nothing on stderr — then exits SCOPES_NOT_AUTHORIZED_RC (10).
# The exit codes are the build's *_RC values; tests/test_gam_exit_codes.py holds them to it.
SA_AUTHORIZED="https://mail.google.com/ https://www.googleapis.com/auth/calendar https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/gmail.settings.basic https://www.googleapis.com/auth/gmail.settings.sharing https://www.googleapis.com/auth/spreadsheets https://www.googleapis.com/auth/tasks"
# A sample of GAM's other default-on service-account scopes (gamlib glapi _SVCACCT_SCOPES).
SA_OTHER="https://www.googleapis.com/auth/documents https://www.googleapis.com/auth/drive.activity https://www.googleapis.com/auth/forms.body https://www.googleapis.com/auth/keep"
if [ "${1:-}" = "user" ] && [ "${3:-}" = "check" ] && [ "${4:-}" = "serviceaccount" ]; then
  sa_user="$2"; shift 4
  asked=""
  while [ $# -gt 0 ]; do
    case "$1" in
      scope|scopes)
        need_value $# "APIScopeURLList"
        [ -n "$2" ] || empty_arg "APIScopeURLList"
        for s in $(printf '%s' "$2" | tr 'A-Z,' 'a-z '); do
          case " $SA_AUTHORIZED $SA_OTHER " in
            *" $s "*) asked="$asked $s" ;;
            *) invalid_choice "$s" "$(printf '%s' "$SA_AUTHORIZED $SA_OTHER" | tr ' ' '|')" ;;
          esac
        done
        shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  [ -n "$asked" ] || asked="$SA_AUTHORIZED $SA_OTHER"
  checked=$(printf '%s\n' $asked | sort -u)
  n=$(printf '%s\n' "$checked" | wc -l | tr -d ' ')
  # A rejected service-account key (deleted or rotated in the Cloud console): the key row FAILs and GAM
  # stops before any scope is checked — no delegation table, no link. invalidOauth2serviceJsonExit then
  # writes its error and instructions to stderr and exits OAUTH2SERVICE_JSON_REQUIRED_RC (16).
  case "$sa_user" in
    *badkey*)
      printf '%-73s %s\n' "System time status" "PASS" \
        "Service Account Private Key Authentication" "FAIL"
      printf '\nERROR: Service Account OAuth2 File: %s, Does not exist or has invalid format, Authentication\n' \
        "$GAMCFGDIR/oauth2service.json" 1>&2
      printf 'Please run\n\ngam create|use project\ngam user <user> update serviceaccount\n\nto create and authorize a Service account.\n' 1>&2
      exit 16 ;;
  esac
  printf '%-73s %s\n' "System time status" "PASS" \
    "Service Account Private Key Authentication" "PASS" \
    "Service Account Private Key age; Google recommends rotating keys on a routine basis" "PASS"
  printf 'Domain-wide Delegation authentication:, User: %s, Scopes: %s\n' "$sa_user" "$n"
  granted="$SA_AUTHORIZED"
  case "$sa_user" in
    *partialdwd*) granted=$(printf '%s\n' $SA_AUTHORIZED | grep -v -e '/gmail\.settings\.sharing$' -e '/tasks$' | tr '\n' ' ') ;;
  esac
  j=0; failed=0
  for s in $checked; do
    j=$((j + 1))
    case " $granted " in *" $s "*) st=PASS ;; *) st=FAIL; failed=1 ;; esac
    if [ "$st" = PASS ] && dwd_missing "$s"; then st=FAIL; failed=1; fi
    printf '  %-73s %s (%d/%d)\n' "$s" "$st" "$j" "$n"
  done
  if [ "$failed" = 1 ]; then
    to_add=$(printf '%s\n' $checked https://www.googleapis.com/auth/userinfo.email | sort -u | paste -sd, -)
    printf '\nSome scopes FAILED or should be DISABLED!\nTo update authorization, please go to the following link in your browser:\n%s\n    %s\n\n' \
      "https://gam-shortn.appspot.com/mockdwd" \
      "https://admin.google.com/ac/owl/domainwidedelegation?clientScopeToAdd=$to_add&clientIdToAdd=1234567890&overwriteClientId=true&authuser=$sa_user"
    printf '%s\n' "You will be directed to the Google Workspace admin console Security > API Controls > Domain-wide Delegation page" \
      'The "Add a new Client ID" box will open' 'Make sure that "Overwrite existing client ID" is checked' 'Click AUTHORIZE' \
      "When the box closes you're done" \
      'After authorizing it may take some time for this test to pass so wait a few moments and then try this command again.' '' ''
    exit 10
  fi
  printf '\nAll scopes PASSED!\n\nService Account Client name: 1234567890 is fully authorized.\n\n'
  exit 0
fi

# `gam print datatransfers [olduser <email>]` (doPrintShowDataTransfers at the 7.52.04 tag) -> CSV; a *pending* user has an
# in-flight transfer. CSVPrintFile(['id'], DATA_TRANSFER_SORT_TITLES): no transfer is the `id` title alone, exit 0. A row is
# one application of one transfer, titles id,requestTime,oldOwnerUserEmail,newOwnerUserEmail,overallTransferStatusCode,
# application,applicationId,status, then each transfer param (PRIVACY_LEVEL, RELEASE_RESOURCES). The transfer apps are read
# first (getTransferApplications): refused, accessErrorExit, INVALID_DOMAIN_RC 61, no CSV; the transfers list refused,
# entityActionFailedExit, ACTION_FAILED_RC 50, no CSV. Bare (a named report, plan F7a): the domain's transfers,
# mock_gam/datatransfers_all.csv; GAM_MOCK_STATE/no_transfers is none, GAM_MOCK_STATE/denied/datatransfers the list refused,
# GAM_MOCK_STATE/denied/transferapps the apps refused.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "datatransfers" ]; then
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/transferapps" ]; then
    echo "ERROR: Access Denied: Domain: example.com, Customer ID: C03az79cb" 1>&2; exit 61
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/datatransfers" ]; then
    echo "ERROR: Transfer Request: , Failed: Forbidden" 1>&2; exit 50
  fi
  if [ $# -eq 2 ]; then
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/no_transfers" ]; then echo "id"; exit 0; fi
    cat "$GAM_MOCK_FIXTURES/datatransfers_all.csv"
    exit 0
  fi
  [ "${3:-}" = "olduser" ] && [ $# -eq 4 ] || not_modelled "print datatransfers with these options"
  case "${4:-}" in
    *pending*) cat "$GAM_MOCK_FIXTURES/datatransfers_pending.csv" ;;
    # A read that fails, and one that exits 0 without its table: neither answers "nothing pending".
    *xferfail*) echo "ERROR: 403: Forbidden - insufficientPermissions: Request had insufficient authentication scopes." 1>&2; exit 1 ;;
    *xfernotable*) ;;
    *)         echo "id" ;;
  esac
  exit 0
fi

# ================================ writes (strict) ================================================

# <UserAttribute>* plus the notify clause, as `gam create|add user` / `gam update user` take them. Only
# the attributes GamGUI emits are modelled; anything else is an invalid argument.
check_user_attrs() {
  phone_primary="" phones_sent="" phones_json="" org_primary=""
  while [ $# -gt 0 ]; do
    case "$1" in
      phone)
        # Grammar `phone clear`, or `phone [type <type>|custom <String>] [value <String>] notprimary|primary`, as
        # getUserAttributes reads it: a type GAM doesn't know is kept as a custom type, so any word passes; `custom` needs a
        # name that isn't blank; a second primary is a usage error; an empty value is dropped, none at all stops GAM.
        shift
        phones_sent=1
        if [ "${1:-}" = "clear" ]; then shift; phones_json=""; continue; fi
        phone_value="" phone_kept="" phone_type="" phone_custom="" phone_text=""
        while :; do
          case "${1:-}" in
            type)
              need_value $# "phone type"
              if [ "$(lower "$2" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')" = custom ]; then
                case "${3:-}" in *[![:space:]]*) phone_type=custom; phone_custom=$3; shift 3 ;; *) missing_arg "custom attribute type" ;; esac
              else
                phone_type=$2; shift 2
              fi ;;
            value) need_value $# "String"; phone_value=1; phone_text=$2; if [ -n "$2" ]; then phone_kept=1; fi; shift 2 ;;
            primary|notprimary)
              if [ -z "$phone_value" ]; then
                printf 'Traceback (most recent call last):\n  File "gam/__init__.py", in appendItemToBodyList\nKeyError: %s\n' "'value'" 1>&2
                exit 1
              fi
              if [ "$1" = primary ] && [ -n "$phone_kept" ]; then
                [ -z "$phone_primary" ] || usage_error "Multiple phones are marked primary, only one can be primary"
                phone_primary=1
              fi
              if [ -n "$phone_kept" ]; then
                phones_json="${phones_json:+$phones_json, }{\"type\": \"$(json_quote "$phone_type")\", \"customType\": \"$(json_quote "$phone_custom")\", \"value\": \"$(json_quote "$phone_text")\", \"primary\": $([ "$1" = primary ] && echo true || echo false)}"
              fi
              shift; break ;;
            "") missing_arg "notprimary|primary" ;;
            *) invalid_arg "$1" ;;
          esac
        done ;;
      suspended|suspend|changepassword|changepasswordatnextlogin|archived|archive)
        need_value $# "Boolean"; need_bool "$2"; shift 2 ;;
      password)
        need_value $# "Password"
        case "$2" in
          random|uniquerandom) shift 2; case "${1:-}" in [0-9]*) shift ;; esac ;;
          *) shift 2 ;;
        esac ;;
      firstname|givenname|lastname|familyname)
        # getUserAttributes reads a name with getString(maxLen=60): longer is a usage error, which echoes the
        # whole command line, password and all.
        need_value $# "String"
        [ "$(printf '%s' "$2" | LC_ALL=C tr -d '\200-\277' | wc -c)" -le 60 ] || invalid_arg "Expected <string length 0<=x<=60 for String>"
        shift 2 ;;
      gal|includeinglobaladdresslist)
        need_value $# "Boolean"; need_bool "$2"; shift 2 ;;
      displayname|recoveryemail|recoveryphone|ou|org|orgunitpath)
        need_value $# "String"; shift 2 ;;
      notify|subject|notifypassword|from|mailbox|replyto|message|textmessage|htmlmessage)
        need_value $# "String"; shift 2 ;;
      notifyrecoveryemail|ignorenullpassword) shift ;;
      html) shift; if is_bool "${1:-}"; then shift; fi ;;
      organization)
        # Grammar `organization clear`, or `organization [type domain_only|school|unknown|work] [customtype <String>] [<field>
        # <String>]* [fulltimeequivalent <Integer>] notprimary|primary`, as getUserAttributes reads it: the type one of its four
        # (any other is refused here), fulltimeequivalent an integer 0..100000, and a second primary a usage error.
        shift
        if [ "${1:-}" = "clear" ]; then shift; continue; fi
        while :; do  # (organization [<field> <String>]* notprimary|primary)
          case "${1:-}" in
            type)
              need_value $# "organization type"
              case "$(lower "$2")" in domain_only|school|unknown|work) ;; *) invalid_choice "$2" "domain_only|school|unknown|work" ;; esac
              shift 2 ;;
            fulltimeequivalent)
              need_value $# "Integer"
              case "$2" in ""|*[!0-9]*) invalid_arg "Expected <0<=x<=100000>" ;; esac
              [ "$2" -le 100000 ] || invalid_arg "Expected <0<=x<=100000>"
              shift 2 ;;
            customtype|name|title|department|symbol|costcenter|costcentre|location|description|domain)
              need_value $# "String"; shift 2 ;;
            primary)
              [ -z "${org_primary:-}" ] || usage_error "Multiple organizations are marked primary, only one can be primary"
              org_primary=1; shift; break ;;
            notprimary) shift; break ;;
            "") missing_arg "notprimary|primary" ;;
            *) invalid_arg "$1" ;;
          esac
        done ;;
      *) invalid_arg "$1" ;;
    esac
  done
}

# `gam create user <email> <UserAttribute>* [notify ...]` -> new account. An address already taken fails as
# doCreateUser's `except GAPI.duplicate` does: duplicateAliasGroupUserWarning names what holds it (a user, a user's
# alias, a group), ENTITY_DUPLICATE_RC. Taken: a directory user, one of their aliases, a group, an account made earlier
# in this state, or an *exists* address. An org unit that doesn't exist fails the command (entityActionFailedExit,
# ACTION_FAILED_RC). Read from GAM's source, not captured from a tenant.
duplicate_of() {  # <address, lowercased>: what GAM names as holding it, or nothing
  if in_directory "$1" || was_created "$1" || case "$1" in *exists*) true ;; *) false ;; esac; then
    printf 'User: %s' "$1"; return
  fi
  while IFS= read -r record || [ -n "$record" ]; do
    case "$(printf '%s' "$record" | sed -n 's/.*"aliases": \[\([^]]*\)\].*/\1/p')" in
      *"\"$1\""*) printf 'User Alias: %s, User: %s' "$1" "$(json_text primaryEmail "$record")"; return ;;
    esac
  done < "$GAM_MOCK_FIXTURES/print_users.json"
  if is_group "$1"; then printf 'Group: %s' "$1"; fi
}
if { [ "${1:-}" = "create" ] || [ "${1:-}" = "add" ]; } && [ "${2:-}" = "user" ]; then
  [ -n "${3:-}" ] || missing_arg "EmailAddress"
  user="$3"; shift 3
  check_user_attrs "$@"
  org=""
  while [ $# -gt 0 ]; do case "$1" in ou|org|orgunitpath) org="$2"; shift 2 ;; *) shift ;; esac; done
  held=$(duplicate_of "$(lower "$user")")
  if [ -n "$held" ]; then
    printf 'User: %s, Create Failed: Duplicate, %s\n' "$user" "$held" 1>&2
    exit 57
  fi
  case "$(lower "$org")" in
    *missing*|*nonexistent*) printf '\nERROR: User: %s, Create Failed: Invalid Organizational Unit\n' "$user" 1>&2; exit 50 ;;
  esac
  case "$user" in
    # Seen live 2026-09-30, when the subscription had no free license.
    *USERLIMIT*) echo "ERROR: User: $user, Create Failed: Domain user limit reached. Contact Support." 1>&2; exit 50 ;;
  esac
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    mkdir -p "$GAM_MOCK_STATE/created"
    : > "$GAM_MOCK_STATE/created/$(lower "$user")"
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/new_account_lag" ]; then
    mkdir -p "$GAM_MOCK_STATE/provisioning"
    cp "$GAM_MOCK_STATE/new_account_lag" "$GAM_MOCK_STATE/provisioning/$user"
  fi
  echo "User: $user, Added"
  exit 0
fi

# `gam update user <UserItem> primaryemail <EmailAddress> noactionifalias` (roadmap 5.1; updateUsers and
# verifyUserPrimaryEmail at the 7.52.05 tag). Only the app's shape. noactionifalias reads the account first: an address no
# account has (a group's too: it is users.get) is entityUnknownWarning (56), one that is an alias is "Not Performed" (51) and nothing changes. A new address
# someone holds (a user, a user's alias, a group, one renamed to earlier in this state, an *exists* address) is Google's
# duplicate, caught as entityActionFailedWarning naming both addresses: ACTION_FAILED_RC (50), not 57 as a create is. A
# new address outside the tenant's domains is Google's refusal, 50 too. Under GAM_MOCK_STATE renamed.tsv keeps each rename,
# and the old address then reads as the new one's alias. Wording approximate (Act/Msg strings aren't in the source read).
renamed_to() { [ -n "${GAM_MOCK_STATE:-}" ] && awk -F '\t' -v a="$1" '$1 == a { n = $2 } END { if (n) print n; else exit 1 }' "$GAM_MOCK_STATE/renamed.tsv" 2>/dev/null; }
renamed_from() { [ -n "${GAM_MOCK_STATE:-}" ] && awk -F '\t' -v a="$1" '$2 == a { f = 1 } END { exit !f }' "$GAM_MOCK_STATE/renamed.tsv" 2>/dev/null; }
if [ "${1:-}" = "update" ] && [ "${2:-}" = "user" ] && [ "$(lower "${4:-}")" = "primaryemail" ]; then
  { [ $# -eq 6 ] && [ "$6" = noactionifalias ]; } || not_modelled "update user <u> primaryemail <new> without noactionifalias last"
  old=$(lower "$3"); new=$(lower "$5")
  if renamed_to "$old" >/dev/null; then held="User Alias: $old"
  elif renamed_from "$old"; then held="User: $old"
  else held=$(duplicate_of "$old"); fi
  case "$held" in
    "User: "*) ;;
    "User Alias: "*) printf 'User: %s, Update Not Performed: Not a primary email address\n' "$old" 1>&2; exit 51 ;;
    *) does_not_exist "User" "$old" ;;
  esac
  taken=$(duplicate_of "$new")
  if [ -n "$taken" ] || renamed_from "$new" || renamed_to "$new" >/dev/null; then
    printf 'User: %s, User: %s, Update Failed: Entity already exists.\n' "$old" "$new" 1>&2; exit 50
  fi
  case "${new#*@}" in
    example.com|example.net|alias.example.net) ;;
    *) printf 'User: %s, User: %s, Update Failed: Domain not found.\n' "$old" "$new" 1>&2; exit 50 ;;
  esac
  [ -z "${GAM_MOCK_STATE:-}" ] || printf '%s\t%s\n' "$old" "$new" >> "$GAM_MOCK_STATE/renamed.tsv"
  echo "User: $old, Updated"
  exit 0
fi

# `gam update user <email> <UserAttribute>*` -> organization / suspended / password random.
if [ "${1:-}" = "update" ] && [ "${2:-}" = "user" ]; then
  [ -n "${3:-}" ] || missing_arg "UserItem"
  user="$3"; shift 3
  check_user_attrs "$@"
  check_exists "User" "$user"
  if [ -n "$phones_sent" ] && [ -n "${GAM_MOCK_STATE:-}" ]; then   # the list sent is the list Google keeps
    mkdir -p "$GAM_MOCK_STATE/phones"; printf '[%s]\n' "$phones_json" > "$GAM_MOCK_STATE/phones/$(lower "$user")"
  fi
  echo "User: $user, Updated"
  exit 0
fi

# `gam delete user <UserItem> [noactionifalias]` / `gam undelete user <UserItem> [ou|org|orgunit <path>]`
if [ "${1:-}" = "delete" ] && [ "${2:-}" = "user" ]; then
  [ -n "${3:-}" ] || missing_arg "UserItem"
  case "${4:-}" in ""|noactionifalias) ;; *) invalid_arg "$4" ;; esac
  [ $# -le 4 ] || invalid_arg "$5"
  check_exists "User" "$3"
  echo "User: $3, Deleted"
  exit 0
fi
if [ "${1:-}" = "undelete" ] && [ "${2:-}" = "user" ]; then
  [ -n "${3:-}" ] || missing_arg "UserItem"
  if [ $# -gt 3 ]; then
    case "$4" in ou|org|orgunit) [ -n "${5:-}" ] || missing_arg "OrgUnitPath" ;; *) invalid_arg "$4" ;; esac
    [ $# -le 5 ] || invalid_arg "$6"
  fi
  check_exists "User" "$3"
  echo "User: $3, Undeleted"
  exit 0
fi

# `gam user <email> create|add license <SKUIDList>`, `update license <NewSKUID> [from] <OldSKUID>`, `delete license
# <SKUIDList>` (8527-8530; getLicenseParameters, _createLicenses, updateLicense, _deleteLicenses at the 7.52.04 tag). Only
# the `nv:<productId>:<skuId>` spelling the app sends is modelled; getProductAndSKU splits it at the first `:`. Google's
# refusals are entityActionFailedWarning, ACTION_FAILED_RC: a seat they already hold (duplicate), none left
# (conditionNotMet: GAM_MOCK_STATE/no_seats), a SKU the domain has no subscription to (not in license_skus.csv), a seat
# they don't hold (notFound), and a swap to a SKU that isn't the old one's product's. An address Google doesn't know is
# entityUnknownWarning, ENTITY_DOES_NOT_EXIST_RC. With GAM_MOCK_STATE the seats change: `print licenses` lists what's left.
license_seat() {  # <nv:P:S>: sets lic_product and lic_sku, or refuses as GAM would
  case "$1" in
    nv:*) lic_rest=${1#nv:}; lic_product=${lic_rest%%:*}; lic_sku=${lic_rest#*:}
          { [ "$lic_rest" != "$lic_product" ] && [ -n "$lic_product" ] && [ -n "$lic_sku" ]; } \
            || invalid_choice "$1" "SKUID" ;;
    *) not_modelled "a SKU not spelled nv:<productId>:<skuId>" ;;
  esac
}
seats_file() {  # the seats `print licenses` lists: the kept copy once a write changed them
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/licenses.csv" ]; then echo "$GAM_MOCK_STATE/licenses.csv"
  else echo "$GAM_MOCK_FIXTURES/licenses.csv"; fi
}
seat_known() {  # a SKU the domain subscribes to (license_skus.csv): one with no seat assigned too
  awk -F, -v p="$1" -v s="$2" 'NR > 1 && $1 == p && $3 == s { f = 1 } END { exit !f }' "$GAM_MOCK_FIXTURES/license_skus.csv"
}
seat_held() { awk -F, -v u="$1" -v p="$2" -v s="$3" 'NR > 1 && $1 == u && $2 == p && $4 == s { f = 1 } END { exit !f }' "$(seats_file)"; }
seat_failed() {  # <user> <sku> <Add|Update|Delete> <reason>
  printf 'User: %s, License: %s, %s Failed: %s\n' "$1" "$2" "$3" "$4" 1>&2
  exit 50
}
seats_keep() { [ -z "${GAM_MOCK_STATE:-}" ] || [ -e "$GAM_MOCK_STATE/licenses.csv" ] || cp "$GAM_MOCK_FIXTURES/licenses.csv" "$GAM_MOCK_STATE/licenses.csv"; }
seat_drop() {  # <user> <product> <sku>
  seats_keep; [ -n "${GAM_MOCK_STATE:-}" ] || return 0
  awk -F, -v u="$1" -v p="$2" -v s="$3" '!(NR > 1 && $1 == u && $2 == p && $4 == s)' "$GAM_MOCK_STATE/licenses.csv" > "$GAM_MOCK_STATE/licenses.tmp"
  mv "$GAM_MOCK_STATE/licenses.tmp" "$GAM_MOCK_STATE/licenses.csv"
}
seat_add() {  # <user> <product> <sku>: the names as the subscription gives them
  seats_keep; [ -n "${GAM_MOCK_STATE:-}" ] || return 0
  awk -F, -v u="$1" -v p="$2" -v s="$3" 'NR > 1 && $1 == p && $3 == s { print u "," p "," $2 "," s "," $4; exit }' \
    "$GAM_MOCK_FIXTURES/license_skus.csv" >> "$GAM_MOCK_STATE/licenses.csv"
}
if [ "${1:-}" = "user" ] && [ "${4:-}" = "license" ]; then
  case "${3:-}" in add|create|update|delete) ;; *) not_modelled "license $3" ;; esac
  lic_user=$(lower "$2"); lic_verb=$3; shift 4
  [ $# -ge 1 ] || missing_arg "$([ "$lic_verb" = update ] && echo SKUID || echo SKUIDList)"
  case "$1" in *,*) [ "$lic_verb" = update ] || not_modelled "more than one SKU" ;; esac
  license_seat "$1"; shift
  new_product=$lic_product; new_sku=$lic_sku
  if [ "$lic_verb" = update ]; then
    [ "${1:-}" != "from" ] || shift
    [ $# -ge 1 ] || missing_arg "SKUID"
    license_seat "$1"; shift
  fi
  for arg in "$@"; do
    case "$arg" in
      product|productid|preview|actioncsv) not_modelled "license with $arg" ;;
      archive) [ "$lic_verb" = update ] && not_modelled "license with archive" ;;
    esac
    usage_error "Unknown argument: $arg"
  done
  known_user "$lic_user" || does_not_exist "User" "$lic_user"
  case "$lic_verb" in
    add|create)
      seat_known "$new_product" "$new_sku" || seat_failed "$lic_user" "$new_sku" "Add" "Invalid sku: $new_sku"
      ! seat_held "$lic_user" "$new_product" "$new_sku" \
        || seat_failed "$lic_user" "$new_sku" "Add" "User already has a license for the specified product and SKU"
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/no_seats" ]; then
        seat_failed "$lic_user" "$new_sku" "Add" "Conditional check failed. There aren't enough available licenses for the specified product and SKU."
      fi
      seat_add "$lic_user" "$new_product" "$new_sku"
      echo "User: $lic_user, License: $new_sku, Added" ;;
    update)   # the product is the old SKU's (updateLicense): the new one must be a SKU of it
      seat_held "$lic_user" "$lic_product" "$lic_sku" \
        || seat_failed "$lic_user" "$lic_sku" "Update" "User does not have a license for specified sku and product"
      seat_known "$lic_product" "$new_sku" || seat_failed "$lic_user" "$lic_sku" "Update" "Invalid sku: $new_sku"
      ! seat_held "$lic_user" "$lic_product" "$new_sku" \
        || seat_failed "$lic_user" "$lic_sku" "Update" "User already has a license for the specified product and SKU"
      seat_drop "$lic_user" "$lic_product" "$lic_sku"; seat_add "$lic_user" "$lic_product" "$new_sku"
      echo "User: $lic_user, License: $new_sku, Updated, From: $lic_sku" ;;
    delete)
      seat_held "$lic_user" "$new_product" "$new_sku" \
        || seat_failed "$lic_user" "$new_sku" "Delete" "User does not have a license for specified sku and product"
      seat_drop "$lic_user" "$new_product" "$new_sku"
      echo "User: $lic_user, License: $new_sku, Deleted" ;;
  esac
  exit 0
fi

# `gam user <email> signout` (8938). SIGNOUTFAIL: Google refuses users.signOut the way a missing
# admin.directory.user.security scope does — GAM's entityActionFailedWarning, ACTION_FAILED_RC.
signout_refused() {
  printf 'User: %s, Sign Out Failed: Not Authorized to access this resource/api\n' "$1" 1>&2
  exit 50
}
if [ "${1:-}" = "user" ] && [ "${3:-}" = "signout" ]; then
  [ $# -eq 3 ] || invalid_arg "$4"
  check_exists "User" "$2"
  case "$2" in *SIGNOUTFAIL*) signout_refused "$2" ;; esac
  echo "User: $2, Signed Out"
  exit 0
fi

# `gam user <email> deprovision|deprov [popimap] [signout] [turnoff2sv]` (7899): GAM's parser takes the
# three words in any order. Per user it deletes the app passwords, invalidates the backup codes and
# deletes the OAuth tokens, then (options) turns off 2SV, signs out, disables POP/IMAP. A failure is
# reported against the user and stops that user's remaining parts (deprovisionUser, read statically).
# The stdout wording is GAM's shape from its source conventions, not captured from a tenant. Before each
# part GAM says on stderr what it is getting (printGettingEntityItemForWhom; one user, so no counter).
# A suspended user's backup codes aren't touched (checkUserSuspended): when they have codes, "Not Deprovisioned" with
# GAM's reason (IS_SUSPENDED_NO_BACKUPCODES) and ACTION_NOT_PERFORMED_RC once the other parts have run; without codes
# nothing is said and it exits 0. Everyone has codes here, except an account in $GAM_MOCK_STATE/nobackupcodes/<user>.
if [ "${1:-}" = "user" ] && { [ "${3:-}" = "deprovision" ] || [ "${3:-}" = "deprov" ]; }; then
  user="$2"; signout=""; shift 3
  while [ $# -gt 0 ]; do
    case "$1" in
      popimap|turnoff2sv) ;;
      signout) signout=1 ;;
      *) invalid_arg "$1" ;;
    esac
    shift
  done
  check_exists "User" "$user"
  printf 'Getting Application Specific Password IDs for %s\n' "$user" 1>&2
  echo "User: $user, Application Specific Passwords: 0"
  printf 'Getting Backup Verification Codes for %s\n' "$user" 1>&2
  rc=0
  if grep -F "\"primaryEmail\": \"$(lower "$user")\"" "$GAM_MOCK_FIXTURES/print_users.json" | grep -qF '"suspended": true' \
     && ! { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nobackupcodes/$(lower "$user")" ]; }; then
    printf 'User: %s, Backup Verification Codes Not Deprovisioned: User is suspended. You must unsuspend to process backupcodes\n' "$user" 1>&2
    rc=51
  else
    echo "User: $user, Backup Verification Codes, Invalidated"
  fi
  printf 'Getting Access Tokens for %s\n' "$user" 1>&2
  echo "User: $user, Access Tokens: 0"
  if [ -n "$signout" ]; then
    case "$user" in *SIGNOUTFAIL*) signout_refused "$user" ;; esac
    echo "User: $user, Signed Out"
  fi
  echo "User: $user, Deprovisioned"
  exit $rc
fi

# `gam user <email> signature <String> [html [<Boolean>]] [replyto <addr>] [default] [treatasalias <B>]
#  [name <String>] [primary]` — the signature text is required (an empty string clears it).
if [ "${1:-}" = "user" ] && { [ "${3:-}" = "signature" ] || [ "${3:-}" = "sig" ]; }; then
  [ $# -ge 4 ] || missing_arg "String"
  # getStringOrFile (read from the vendored build): a value that is one of SORF_FILE_ARGUMENTS (stripped, lowercased, `_`
  # removed) isn't the signature — GAM reads the next argument as a file or document to load, and a missing one ends
  # it with FILE_ERROR_RC (6). The app's next argument is `html`. Wording approximate; a real file of that name would be
  # read as the signature, which the app must never risk.
  case "$(printf '%s' "$4" | tr '[:upper:]' '[:lower:]' | tr -d '_' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')" in
    file|htmlfile|textfile|gdoc|ghtml|gcsdoc|gcshtml)
      printf "ERROR: File: %s, Read Failed: [Errno 2] No such file or directory: '%s'\n" "${5:-}" "${5:-}" 1>&2; exit 6 ;;
  esac
  user="$2"; sig_value="$4"; shift 4
  while [ $# -gt 0 ]; do
    case "$1" in
      html) shift; if is_bool "${1:-}"; then shift; fi ;;
      default|primary) shift ;;
      replyto|name) need_value $# "String"; shift 2 ;;
      treatasalias) need_value $# "Boolean"; need_bool "$2"; shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  check_exists "User" "$user"
  if still_provisioning "$user"; then not_ready_token "$user" "User Set"; fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then   # kept byte for byte for `print signature` (roadmap 4.1's Put Back)
    mkdir -p "$GAM_MOCK_STATE/signatures"
    printf '%s' "$sig_value" > "$GAM_MOCK_STATE/signatures/$(lower "$user")"
  fi
  # setSignature → _processSendAs → entityActionPerformed([USER, user, SIGNATURE, user]) with Act.SET (glentity, glaction at the
  # 7.52.05 tag): "Signature" and "Set". It once said "SendAs Address: <…>, Updated", which nothing read until 5.4 did.
  echo "User: $user, Signature: $user, Set"
  exit 0
fi

# `gam user <email> add|create|delete delegate|delegates [convertalias] <UserEntity>`
if [ "${1:-}" = "user" ] && { [ "${4:-}" = "delegate" ] || [ "${4:-}" = "delegates" ]; }; then
  case "${3:-}" in
    add|create) verb="Add" ;;
    delete) verb="Delete" ;;
    *) echo "ERROR: mock: unhandled argv: $*" 1>&2; exit 2 ;;
  esac
  n=5
  if [ "${5:-}" = "convertalias" ]; then n=6; fi
  eval "delegate=\${$n:-}"
  [ -n "$delegate" ] || missing_arg "UserEntity"
  if [ $# -gt $n ]; then eval "invalid_arg \"\${$((n + 1))}\""; fi
  case "$delegate" in
    *missing*|*nonexistent*)
      printf 'User: %s, Delegate: %s, %s Failed: Does not exist\n' "$2" "$delegate" "$verb" 1>&2; exit 50 ;;
  esac
  # A delegate the user doesn't have: Gmail's delete is notFound, reported against the pair (processDelegates,
  # entityActionFailedWarning, ACTION_FAILED_RC; the API's words approximate).
  if [ "$verb" = "Delete" ] && ! has_delegate "$2" "$delegate"; then
    printf 'User: %s, Delegate: %s, Delete Failed: Not Found\n' "$2" "$delegate" 1>&2; exit 50
  fi
  # A delegate the user already has: GAM's processDelegates catches Gmail's alreadyExists and reports it
  # against the pair (entityActionFailedWarning, ACTION_FAILED_RC; read from the vendored build; Google's
  # wording approximate). *exists* is the trigger; a delegate the user has (delegates_of) fails the same way.
  if [ "$verb" = "Add" ]; then
    case "$delegate" in *exists*) already=1 ;; *) already="" ;; esac
    if has_delegate "$2" "$delegate"; then already=1; fi
    if [ -n "$already" ]; then
      printf 'User: %s, Delegate: %s, Add Failed: Delegate already exists.\n' "$2" "$delegate" 1>&2; exit 50
    fi
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then   # keep the list the way Gmail does, for the next print delegates
    ddir="$GAM_MOCK_STATE/delegates"; mkdir -p "$ddir"
    [ -f "$ddir/$2" ] || canned_delegates "$2" > "$ddir/$2"
    if [ "$verb" = "Add" ]; then
      printf '%s\n' "$delegate" >> "$ddir/$2"
    else
      grep -vixF -- "$delegate" "$ddir/$2" > "$ddir/$2.new" || true
      mv "$ddir/$2.new" "$ddir/$2"
    fi
  fi
  echo "User: $2, Delegate: $delegate, ${verb}ed"
  exit 0
fi

# `gam user <email> vacation [<Boolean>] [subject <S>] [message <S>] [html [<B>]] [contactsonly [<B>]]
#  [domainonly [<B>]] [start|startdate <Date>|Started] [end|enddate <Date>|NotSpecified]`
# GAM (setVacation, read from the vendored build) does NOT replace the settings: it reads them
# (getVacation), overwrites only the fields the command names and writes the result back — a flag or
# date left out keeps its old value. With GAM_MOCK_STATE the mock keeps them the same way.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "vacation" ]; then
  user="$2"; shift 3
  v_on=""; v_co=""; v_do=""; v_start=""; v_end=""; v_subject=""; v_message=""; has_subject=""; has_message=""
  if is_bool "${1:-}"; then v_on="$(bool_word "$1")"; shift; fi
  while [ $# -gt 0 ]; do
    case "$1" in
      subject) need_value $# "String"; v_subject="$2"; has_subject=1; shift 2 ;;
      message|textmessage|htmlmessage) need_value $# "String"; v_message="$2"; has_message=1; shift 2 ;;
      html) shift; if is_bool "${1:-}"; then shift; fi ;;
      contactsonly) shift; v_co=True; if is_bool "${1:-}"; then v_co="$(bool_word "$1")"; shift; fi ;;
      domainonly) shift; v_do=True; if is_bool "${1:-}"; then v_do="$(bool_word "$1")"; shift; fi ;;
      start|startdate) need_value $# "Date"; [ "$2" = "Started" ] || need_date "$2"; v_start="$2"; shift 2 ;;
      end|enddate) need_value $# "Date"; [ "$2" = "NotSpecified" ] || need_date "$2"; v_end="$2"; shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  check_exists "User" "$user"
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    vdir="$GAM_MOCK_STATE/vacation/$user"; mkdir -p "$vdir"
    [ -z "$v_on" ] || printf '%s' "$v_on" > "$vdir/enabled"
    [ -z "$v_co" ] || printf '%s' "$v_co" > "$vdir/contactsonly"
    [ -z "$v_do" ] || printf '%s' "$v_do" > "$vdir/domainonly"
    [ -z "$has_subject" ] || printf '%s' "$v_subject" > "$vdir/subject"
    [ -z "$has_message" ] || printf '%s' "$v_message" > "$vdir/message"
    case "$v_start" in "") ;; Started) rm -f "$vdir/start" ;; *) printf '%s' "$v_start" > "$vdir/start" ;; esac
    case "$v_end" in "") ;; NotSpecified) rm -f "$vdir/end" ;; *) printf '%s' "$v_end" > "$vdir/end" ;; esac
  fi
  echo "User: $user, Vacation: Updated"
  exit 0
fi

# `gam user <email> add|create forwardingaddress|forwardingaddresses <EmailAddressEntity>`
if [ "${1:-}" = "user" ] && { [ "${3:-}" = "add" ] || [ "${3:-}" = "create" ]; } \
    && { [ "${4:-}" = "forwardingaddress" ] || [ "${4:-}" = "forwardingaddresses" ]; }; then
  [ -n "${5:-}" ] || missing_arg "EmailAddressEntity"
  [ $# -eq 5 ] || invalid_arg "$6"
  echo "User: $2, Forwarding Address: $5, Added"
  exit 0
fi

# `gam user <email> forward <FalseValues>` / `forward <TrueValues> <action> <EmailAddress>`
if [ "${1:-}" = "user" ] && [ "${3:-}" = "forward" ]; then
  [ -n "${4:-}" ] || missing_arg "Boolean"
  case "$4" in
    false|off|no|disabled|0) [ $# -eq 4 ] || invalid_arg "$5" ;;
    true|on|yes|enabled|1)
      actions="keep|leaveininbox|archive|delete|trash|markread"
      case "${5:-}" in
        keep|leaveininbox|archive|delete|trash|markread) ;;
        "") missing_arg "$actions" ;;
        *) invalid_choice "$5" "$actions" ;;
      esac
      [ -n "${6:-}" ] || missing_arg "EmailAddress"
      [ $# -eq 6 ] || invalid_arg "$7" ;;
    *) invalid_choice "$4" "true|on|yes|enabled|1|false|off|no|disabled|0" ;;
  esac
  check_exists "User" "$2"
  # FWDFAIL: a user without Gmail — GAM's userServiceNotEnabledWarning, SERVICE_NOT_APPLICABLE_RC (73).
  case "$2" in *FWDFAIL*) printf 'User: %s, Gmail Service/App not enabled\n' "$2" 1>&2; exit 73 ;; esac
  if [ -n "${GAM_MOCK_STATE:-}" ]; then   # what `print forward` reads next
    mkdir -p "$GAM_MOCK_STATE/forward"
    case "$4" in
      true|on|yes|enabled|1) printf 'True,%s,%s' "$6" "$5" ;;
      *) printf 'False,,' ;;
    esac > "$GAM_MOCK_STATE/forward/$(lower "$2")"
  fi
  echo "User: $2, Forward: Updated"
  exit 0
fi

# `gam create|add alias|aliases <EmailAddressEntity> user|group|target <UniqueID>|<EmailAddress>
#  [verifynotinvitable]` / `gam delete alias|aliases [user|group|target] <EmailAddressEntity>`
if { [ "${1:-}" = "create" ] || [ "${1:-}" = "add" ]; } && { [ "${2:-}" = "alias" ] || [ "${2:-}" = "aliases" ]; }; then
  [ -n "${3:-}" ] || missing_arg "EmailAddressEntity"
  case "${4:-}" in
    user|group|target) ;;
    "") missing_arg "user|group|target" ;;
    *) invalid_choice "$4" "user|group|target" ;;
  esac
  [ -n "${5:-}" ] || missing_arg "EmailAddress"
  case "${6:-}" in ""|verifynotinvitable) ;; *) invalid_arg "$6" ;; esac
  [ $# -le 6 ] || invalid_arg "$7"
  case "$3" in *exists*) echo "ERROR: 409: Entity already exists - duplicate: $3" 1>&2; exit 1 ;; esac
  check_exists "User" "$5"
  echo "User: $5, Alias: $3, Added"
  exit 0
fi
if [ "${1:-}" = "delete" ] && { [ "${2:-}" = "alias" ] || [ "${2:-}" = "aliases" ]; }; then
  alias="${3:-}"
  case "$alias" in user|group|target) alias="${4:-}"; n=4 ;; *) n=3 ;; esac
  [ -n "$alias" ] || missing_arg "EmailAddressEntity"
  if [ $# -gt $n ]; then eval "invalid_arg \"\${$((n + 1))}\""; fi
  check_exists "Alias" "$alias"
  echo "Alias: $alias, Deleted"
  exit 0
fi
# `gam update alias|aliases <EmailAddressEntity> user|group|target <UniqueID>|<EmailAddress> [notargetverify]
#  [waitafterdelete <Integer>]` (doCreateUpdateAliases at the 7.57.04 tag): the new owner is checked first (entityUnknownWarning,
# 56, nothing changed), then the alias deleted from whoever holds it, a user ("User Alias: <a>, Deleted") or else a group (no
# line), so a group's alias moves to the user; one nobody has is "Group Alias: <a>, Does not exist", 56 (an address outside the
# domain is Service not applicable, 73: not modelled). Then the add, Act.UPDATE's words, trying it 7 times on a Duplicate (6
# retries, about 125 s of backoff, a line on stderr for each retry after the third, Retry: 4/7 to 6/7). Triggers in the alias: *grpalias* a group's alias; *addfail* the add
# refused after the delete (Invalid Alias, 50); *dupretry* a Duplicate that clears by the 7th try (exit 0); *dupfail* one that
# doesn't (duplicateAliasGroupUserWarning, 57; the holder lookup finding nobody). After a failed add the alias is on nobody.
# The users' aliases are the directory's (print_users.json); a user target only, the one the app sends.
if [ "${1:-}" = "update" ] && { [ "${2:-}" = "alias" ] || [ "${2:-}" = "aliases" ]; }; then
  [ -n "${3:-}" ] || missing_arg "EmailAddressEntity"
  case "${4:-}" in
    user) ;;
    group|target) not_modelled "update alias to a $4" ;;
    "") missing_arg "user|group|target" ;;
    *) invalid_choice "$4" "user|group|target" ;;
  esac
  [ -n "${5:-}" ] || missing_arg "UniqueID|EmailAddress"
  alias=$(lower "$3"); to=$(lower "$5"); shift 5
  while [ $# -gt 0 ]; do
    case "$1" in
      notargetverify|waitafterdelete) not_modelled "update alias with $1" ;;   # GAM bounds waitafterdelete to 2..10
      *) invalid_arg "$1" ;;
    esac
  done
  in_directory "$to" || does_not_exist "Alias Target" "$to"
  case "$alias" in
    *grpalias*) ;;                                       # the group delete prints nothing
    *addfail*|*dupretry*|*dupfail*) printf 'User Alias: %s, Deleted\n' "$alias" ;;
    *) grep -o '"aliases": \[[^]]*\]' "$GAM_MOCK_FIXTURES/print_users.json" | grep -qF "\"$alias\"" \
         || does_not_exist "Group Alias" "$alias"
       printf 'User Alias: %s, Deleted\n' "$alias" ;;
  esac
  case "$alias" in
    *addfail*) printf 'User Alias: %s, User: %s, Update Failed: Invalid Alias\n' "$alias" "$to" 1>&2; exit 50 ;;
    *dupretry*|*dupfail*)
      for try in "4 16" "5 32" "6 60"; do
        printf 'Temporary error: duplicate - Entity already exists., Backing off: %s seconds, Retry: %s/7\n' "${try#* }" "${try% *}" 1>&2
      done ;;
  esac
  case "$alias" in *dupfail*)
    printf 'User Alias: %s, User: %s, Update Failed: Duplicate, Email: %s\n' "$alias" "$to" "$alias" 1>&2; exit 57 ;;
  esac
  printf 'User Alias: %s, User: %s, Updated\n' "$alias" "$to"
  exit 0
fi

# `gam create|add group <EmailAddress> <GroupAttribute>*` (GamGUI sends name/description only).
if { [ "${1:-}" = "create" ] || [ "${1:-}" = "add" ]; } && [ "${2:-}" = "group" ]; then
  [ -n "${3:-}" ] || missing_arg "EmailAddress"
  group="$3"; shift 3
  while [ $# -gt 0 ]; do
    case "$1" in
      name|description) need_value $# "String"; shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  case "$group" in *exists*) echo "ERROR: 409: Entity already exists - duplicate: $group" 1>&2; exit 1 ;; esac
  echo "Group: $group, Added"
  exit 0
fi

# `gam delete group <GroupEntity> noactionifalias` (roadmap 5.1; doDeleteGroups, verifyGroupPrimaryEmail at the 7.52.05
# tag). Only the app's shape: one address, the flag after it. GAM splits the entity on commas and spaces and acts on each,
# so the mock refuses either rather than delete one. noactionifalias reads the group first: everyone@ is all hands'
# alias (made up), "Not Performed" (51), nothing deleted; an address that is no group is entityUnknownWarning (56). Under
# GAM_MOCK_STATE a deleted group stays gone: groups_deleted lists it. Wording approximate.
if [ "${1:-}" = "delete" ] && { [ "${2:-}" = "group" ] || [ "${2:-}" = "groups" ]; }; then
  { [ $# -eq 4 ] && [ "$4" = noactionifalias ]; } || not_modelled "delete group other than <group> noactionifalias"
  case "$3" in *,*|*" "*|"") not_modelled "delete group with a list of groups" ;; esac
  group=$(lower "$3")
  if [ "$group" = everyone@example.com ]; then
    printf 'Group: %s, Delete Not Performed: Not a primary email address\n' "$group" 1>&2; exit 51
  fi
  if ! is_group "$group" || { [ -n "${GAM_MOCK_STATE:-}" ] && grep -qxF -- "$group" "$GAM_MOCK_STATE/groups_deleted" 2>/dev/null; }; then
    does_not_exist "Group" "$group"
  fi
  [ -z "${GAM_MOCK_STATE:-}" ] || printf '%s\n' "$group" >> "$GAM_MOCK_STATE/groups_deleted"
  echo "Group: $group, Deleted"
  exit 0
fi

# A group's settings (roadmap 4.4), from group_settings.tsv (made up; one row a group, setting and Google's value), or as an
# `update group` under GAM_MOCK_STATE left them. A group is one the file lists; GAM reads and writes no settings of an
# abuse@ or postmaster@ group (GroupIsAbuseOrPostmaster at the 7.52.04 tag), and its update still says Updated.
settings_file() {
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/group_settings.tsv" ]; then echo "$GAM_MOCK_STATE/group_settings.tsv"
  else echo "$GAM_MOCK_FIXTURES/group_settings.tsv"; fi
}
settings_group() { awk -F '\t' -v g="$1" '$1 == g { f = 1 } END { exit !f }' "$(settings_file)"; }
settings_skipped() { case "$1" in abuse@*|postmaster@*) return 0 ;; esac; return 1; }
gs_value() {  # <attribute> <value>: Google's value as GAM sends it (getChoice drops `_`/`-`, lowercased), or GAM's refusal
  v=$(lower "$2" | tr -d '_-')
  case "$1" in
    allowexternalmembers|allowwebposting|isarchived)
      case "$v" in true|on|yes|enabled|1) echo true ;; false|off|no|disabled|0) echo false ;;
        *) not_modelled "a group setting's <Boolean> left out" ;; esac ;;
    whocanpostmessage) case "$v" in
      nonecanpost|allmanagerscanpost|allmemberscanpost|allownerscanpost|allindomaincanpost|anyonecanpost) ;;
      *) invalid_choice "$2" "nonecanpost|allmanagerscanpost|allmemberscanpost|allownerscanpost|allindomaincanpost|anyonecanpost" ;; esac ;;
    whocanjoin) case "$v" in anyonecanjoin|allindomaincanjoin|invitedcanjoin|canrequesttojoin) ;;
      *) invalid_choice "$2" "anyonecanjoin|allindomaincanjoin|invitedcanjoin|canrequesttojoin" ;; esac ;;
    whocanviewmembership) case "$v" in allindomaincanview|allmemberscanview|allmanagerscanview|allownerscanview) ;;
      *) invalid_choice "$2" "allindomaincanview|allmemberscanview|allmanagerscanview|allownerscanview" ;; esac ;;
    messagemoderationlevel) case "$v" in moderateallmessages|moderatenonmembers|moderatenewmembers|moderatenone) ;;
      *) invalid_choice "$2" "moderateallmessages|moderatenonmembers|moderatenewmembers|moderatenone" ;; esac ;;
  esac
  case "$1" in allowexternalmembers|allowwebposting|isarchived) return ;; esac
  # Google's name, as GAM's choice map gives it whichever spelling it was handed
  case "$v" in
    nonecanpost) echo NONE_CAN_POST ;;
    allmanagerscanpost) echo ALL_MANAGERS_CAN_POST ;;
    allmemberscanpost) echo ALL_MEMBERS_CAN_POST ;;
    allownerscanpost) echo ALL_OWNERS_CAN_POST ;;
    allindomaincanpost) echo ALL_IN_DOMAIN_CAN_POST ;;
    anyonecanpost) echo ANYONE_CAN_POST ;;
    anyonecanjoin) echo ANYONE_CAN_JOIN ;;
    allindomaincanjoin) echo ALL_IN_DOMAIN_CAN_JOIN ;;
    invitedcanjoin) echo INVITED_CAN_JOIN ;;
    canrequesttojoin) echo CAN_REQUEST_TO_JOIN ;;
    allindomaincanview) echo ALL_IN_DOMAIN_CAN_VIEW ;;
    allmemberscanview) echo ALL_MEMBERS_CAN_VIEW ;;
    allmanagerscanview) echo ALL_MANAGERS_CAN_VIEW ;;
    allownerscanview) echo ALL_OWNERS_CAN_VIEW ;;
    moderateallmessages) echo MODERATE_ALL_MESSAGES ;;
    moderatenonmembers) echo MODERATE_NON_MEMBERS ;;
    moderatenewmembers) echo MODERATE_NEW_MEMBERS ;;
    moderatenone) echo MODERATE_NONE ;;
  esac
}
gs_field() {  # <attribute>: the Groups Settings API's name
  case "$1" in
    allowexternalmembers) echo allowExternalMembers ;; allowwebposting) echo allowWebPosting ;; isarchived) echo isArchived ;;
    whocanpostmessage) echo whoCanPostMessage ;; whocanjoin) echo whoCanJoin ;; whocanviewmembership) echo whoCanViewMembership ;;
    messagemoderationlevel) echo messageModerationLevel ;;
  esac
}

# `gam info group <group> quick fields <the app's list> formatjson` -> one JSON line, keys sorted, the settings merged into the
# group's own fields (infoGroups). A group the file doesn't list fails as GAM's per-group failure does (exit 50, no line).
if [ "${1:-}" = "info" ] && { [ "${2:-}" = "group" ] || [ "${2:-}" = "groups" ]; }; then
  [ -n "${3:-}" ] || missing_arg "GroupEntity"
  group=$(lower "$3")
  [ $# -eq 7 ] && [ "$4" = quick ] && [ "$5" = fields ] && [ "$7" = formatjson ] || not_modelled "info group $*"
  [ "$6" = "email,whocanpostmessage,whocanjoin,whocanviewmembership,allowexternalmembers,messagemoderationlevel,allowwebposting,isarchived" ] \
    || not_modelled "info group fields $6"
  if settings_skipped "$group"; then printf '{"email": "%s"}\n' "$group"; exit 0; fi
  settings_group "$group" || { printf 'Group: %s, Show Failed: Does not exist\n' "$group" 1>&2; exit 50; }
  { awk -F '\t' -v g="$group" '$1 == g { print $2 "\t" $3 }' "$(settings_file)"; printf 'email\t%s\n' "$group"; } | LC_ALL=C sort \
    | awk -F '\t' 'BEGIN { printf "{" } { printf "%s\"%s\": \"%s\"", (NR > 1 ? ", " : ""), $1, $2 } END { print "}" }'
  exit 0
fi

# `gam update group <group> <setting> <value>...` -> each of the seven settings the app offers, checked as GAM checks it; any
# other attribute isn't modelled. GAM sends them in one settings update: Google keeps the rest. locked@example.com is a group
# whose update Google refuses (the wording is made up: Google's own reaches the screen as it comes).
if [ "${1:-}" = "update" ] && { [ "${2:-}" = "group" ] || [ "${2:-}" = "groups" ]; } && \
   case "${4:-}" in whocanpostmessage|whocanjoin|whocanviewmembership|allowexternalmembers|messagemoderationlevel|allowwebposting|isarchived) true ;; *) false ;; esac; then
  group=$(lower "$3"); shift 3; changes=""
  while [ $# -gt 0 ]; do
    case "$1" in
      whocanpostmessage|whocanjoin|whocanviewmembership|allowexternalmembers|messagemoderationlevel|allowwebposting|isarchived) ;;
      *) not_modelled "update group attribute $1" ;;
    esac
    [ $# -ge 2 ] || missing_arg "value for $1"
    value=$(gs_value "$1" "$2") || exit $?
    changes="$changes$(gs_field "$1")	$value
"
    shift 2
  done
  if settings_skipped "$group"; then echo "Group: $group, Updated"; exit 0; fi   # GAM's word, though it wrote nothing
  settings_group "$group" || { printf 'Group: %s, Update Failed: Does not exist\n' "$group" 1>&2; exit 50; }
  if [ "$group" = "locked@example.com" ]; then
    printf 'Group: %s, Update Failed: Invalid Value\n' "$group" 1>&2; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    [ -e "$GAM_MOCK_STATE/group_settings.tsv" ] || cp "$GAM_MOCK_FIXTURES/group_settings.tsv" "$GAM_MOCK_STATE/group_settings.tsv"
    printf '%s' "$changes" | awk -F '\t' -v g="$group" 'NR == FNR { if ($1 != "") v[$1] = $2; next }
      $1 == g && ($2 in v) { print g "\t" $2 "\t" v[$2]; next } { print }' - "$GAM_MOCK_STATE/group_settings.tsv" \
      > "$GAM_MOCK_STATE/group_settings.tmp"
    mv "$GAM_MOCK_STATE/group_settings.tmp" "$GAM_MOCK_STATE/group_settings.tsv"
  fi
  echo "Group: $group, Updated"
  exit 0
fi

# `gam update group <group> add|create [<GroupRole>] <member>` / `delete|remove [<GroupRole>] <member>`.
# Real GAM 404s if the group doesn't exist (a typo'd group address is the common onboarding mistake).
if [ "${1:-}" = "update" ] && { [ "${2:-}" = "group" ] || [ "${2:-}" = "groups" ]; }; then
  [ -n "${3:-}" ] || missing_arg "GroupEntity"
  group="$3"
  case "${4:-}" in
    add|create) verb="added" ;;
    delete|remove) verb="removed" ;;
    *) echo "ERROR: mock: unhandled argv: $*" 1>&2; exit 2 ;;
  esac
  shift 4
  role="member"
  case "${1:-}" in owner|manager|member) role="$1"; shift ;; esac
  [ $# -ge 1 ] || missing_arg "UserItem"
  [ $# -eq 1 ] || invalid_arg "$2"
  case "$group" in
    *missing*|*nonexistent*) echo "ERROR: 404: Resource Not Found: groupKey - notFound" 1>&2; exit 1 ;;
  esac
  echo "Group: $group, $verb $1 as $role"
  exit 0
fi

# `gam user <email> add|create calendaracls <UserCalendarEntity> <CalendarACLRole> <scope>
#  [sendnotifications <B>]` / `delete calendaracls <UserCalendarEntity> [<CalendarACLRole>] <scope>`
if [ "${1:-}" = "user" ] && [ "${4:-}" = "calendaracls" ]; then
  user="$2"; op="${3:-}"
  [ -n "${5:-}" ] || missing_arg "UserCalendarEntity"
  cal="$5"; shift 5
  case "$op" in
    add|create)
      need_acl_role "${1:-}"
      [ -n "${2:-}" ] || missing_arg "CalendarACLScopeEntity"
      scope="$2"; verb="Added"; shift 2
      acl_notify_tail "$@" ;;
    delete)
      if [ $# -eq 2 ]; then need_acl_role "$1"; shift; fi
      [ $# -ge 1 ] && [ -n "$1" ] || missing_arg "CalendarACLScopeEntity"
      [ $# -eq 1 ] || invalid_arg "$2"
      scope="$1"; verb="Deleted" ;;
    *) echo "ERROR: mock: unhandled argv: $ARGS" 1>&2; exit 2 ;;
  esac
  check_exists "User" "$user"
  echo "User: $user, Calendar: $cal, Calendar ACL: (Scope: $scope), $verb"
  exit 0
fi

# `gam calendars <id> add|create calendaracls <CalendarACLRole> <scope> [sendnotifications <B>]` /
# `gam calendars <id> delete calendaracls [<CalendarACLRole>] <scope>` — standalone admin share/unshare.
if { [ "${1:-}" = "calendars" ] || [ "${1:-}" = "calendar" ]; } && { [ "${4:-}" = "calendaracls" ] || [ "${4:-}" = "acls" ]; }; then
  [ -n "${2:-}" ] || missing_arg "CalendarEntity"
  cal="$2"; op="${3:-}"; shift 4
  case "$op" in
    add|create)
      need_acl_role "${1:-}"
      [ -n "${2:-}" ] || missing_arg "CalendarACLScopeEntity"
      scope="$2"; verb="Added"; shift 2
      acl_notify_tail "$@" ;;
    delete)
      if [ $# -eq 2 ]; then need_acl_role "$1"; shift; fi
      [ $# -ge 1 ] && [ -n "$1" ] || missing_arg "CalendarACLScopeEntity"
      [ $# -eq 1 ] || invalid_arg "$2"
      scope="$1"; verb="Deleted" ;;
    *) echo "ERROR: mock: unhandled argv: $ARGS" 1>&2; exit 2 ;;
  esac
  check_exists "Calendar" "$cal"
  scope=$(acl_rule "$scope")   # GAM names the rule as Google keeps it: a bare address is user:<address>
  if [ -n "${GAM_MOCK_STATE:-}" ]; then   # kept, so a later subscribe is judged by the rules written
    mkdir -p "$GAM_MOCK_STATE/calacl"; f="$GAM_MOCK_STATE/calacl/$cal"
    if [ "$verb" = Added ]; then printf '%s\n' "$scope" >> "$f"
    elif [ -f "$f" ]; then
      # acl.delete of a rule the calendar doesn't hold is Google's 404 (GAM's wording approximate): a
      # bare address is user:<address>, so it never removes a group:<address> rule.
      if ! grep -qxF "$scope" "$f"; then
        printf 'Calendar: %s, Calendar ACL: (Scope: %s), Delete Failed: Not Found\n' "$cal" "$scope" 1>&2; exit 50
      fi
      grep -vxF "$scope" "$f" > "$f.new" || true; mv "$f.new" "$f"
    fi
  fi
  echo "Calendar: $cal, Calendar ACL: (Scope: $scope), $verb"
  exit 0
fi

# `gam all users delete calendaracls <UserCalendarEntity> [<CalendarACLRole>] <scope>` -> the offboarding
# sweep. Succeeds by default. OWNACL: the sweep also hits the departing user's OWN primary calendar and
# Google refuses to remove their owner ACL — the EXACT real stderr (leading spaces preserved), exit 50,
# which the connector tolerates. SWEEPFAIL: a real failure it must not tolerate. SWEEPBENIGN: a multi-user
# stderr (GAM's "Getting all/Got N" chatter, as in GamUpdate.txt, then one line per entity) where every
# line is tolerable; SWEEPMIXED: the same with one real per-user failure among them, exit 50 either way.
# SWEEPSLOW: a sweep still walking the domain when the runner's timeout fires (exec keeps the PID it kills).
if [ "${1:-}" = "all" ] && [ "${2:-}" = "users" ] && [ "${3:-}" = "delete" ] && [ "${4:-}" = "calendaracls" ]; then
  [ -n "${5:-}" ] || missing_arg "UserCalendarEntity"
  shift 5
  if [ $# -eq 2 ]; then need_acl_role "$1"; shift; fi
  [ $# -ge 1 ] && [ -n "$1" ] || missing_arg "CalendarACLScopeEntity"
  [ $# -eq 1 ] || invalid_arg "$2"
  scope="$1"
  case "$scope" in
    *SWEEPSLOW*) exec sleep 30 ;;
    *SWEEPCLEAN*)
      # A leaver suspended before offboarding is not among `all users`: no own calendar visited, exit 0.
      printf 'User: alice@example.com, Calendar: alice@example.com, Calendar ACL: (Scope: user:%s), Deleted\n' "$scope"
      exit 0 ;;
    *OWNACL*)
      printf '    Calendar: %s, Calendar ACL: (Scope: user:%s), Delete Failed: Cannot change your own access level.\n' "$scope" "$scope" 1>&2
      exit 50 ;;
    *SWEEPFAIL*)
      echo "ERROR: 403: Request had insufficient authentication scopes" 1>&2; exit 1 ;;
    *SWEEPBENIGN*|*SWEEPMIXED*)
      printf 'Getting all Users, may take some time on a large Google Workspace Account...\nGot 4 Users: alice@example.com - %s\n' "$scope" 1>&2
      echo "User: bob@example.com, Service not applicable/Does not exist" 1>&2
      # A user without Calendar: GAM's userCalServiceNotEnabledWarning (calendars.get primary →
      # notACalendarUser), SERVICE_NOT_APPLICABLE_RC — `all users` includes every active user.
      echo "User: dave@example.com, Calendar Service/App not enabled (3/4)" 1>&2
      case "$scope" in *SWEEPMIXED*)
        printf '    Calendar: carol@example.com, Calendar ACL: (Scope: user:%s), Delete Failed: Internal error encountered.\n' "$scope" 1>&2 ;;
      esac
      printf '    Calendar: %s, Calendar ACL: (Scope: user:%s), Delete Failed: Cannot change your own access level.\n' "$scope" "$scope" 1>&2
      exit 50 ;;
  esac
  # Seen live (2026-10-07, GAM 7.48.14): `all users` includes the leaver, who is still active after the
  # reset, so every sweep ends on their own primary calendar, which GAM refuses to change — exit 50 with
  # this line, tolerated as OWN_ACL. A clean exit 0 never happens for an active leaver.
  printf 'User: alice@example.com, Calendar: alice@example.com, Calendar ACL: (Scope: user:%s), Deleted\n' "$scope"
  printf '    Calendar: %s, Calendar ACL: (Scope: user:%s), Delete Failed: Cannot change your own access level.\n' "$scope" "$scope" 1>&2
  exit 50
fi

# `gam user <owner> remove calendars <UserCalendarEntity>` -> PERMANENTLY delete a secondary calendar.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "remove" ] && [ "${4:-}" = "calendars" ]; then
  [ -n "${5:-}" ] || missing_arg "UserCalendarEntity"
  [ $# -eq 5 ] || invalid_arg "$6"
  check_exists "Calendar" "$5"
  # Only the data owner is modelled as able to delete it; a co-owner may not be (Google's words approximate).
  if [ "$(lower "$2")" != "$(data_owner_of "$5")" ]; then
    printf 'User: %s, Calendar: %s, Remove Failed: Forbidden\n' "$2" "$5" 1>&2; exit 50
  fi
  echo "User: $2, Calendar: $5, Removed"
  exit 0
fi

# `gam user <email> add calendars <id> <CalendarAttribute>*` (addCalendars, _processCalendarList) -> subscribe, GAM
# acting as them. One who isn't a user fails at the token. Calendar off, or an account Google is still setting up, exits
# 73 from validateCalendar, before GAM steps in a level, so unindented. Each calendar's line is one level in (two
# spaces): `  User: <u>, Calendar: <c>, Added`; a calendar GAM can't get, or one already in their list,
# `  User: <u>, Calendar: <c>, Add Failed: <why>`, exit 50 (Google's words approximate). With GAM_MOCK_STATE the
# calendars added are kept. A SUBFAIL target simulates GAM refusing to act as that recipient (partial-success path).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "add" ] && [ "${4:-}" = "calendars" ]; then
  [ -n "${5:-}" ] || missing_arg "UserCalendarAddEntity"
  case "$*" in
    *SUBFAIL*) echo "ERROR: 403: Not authorized to act as user" 1>&2; exit 1 ;;
  esac
  user="$2"; cal="$5"; shift 5
  while [ $# -gt 0 ]; do
    case "$1" in
      selected|hidden) need_value $# "Boolean"; need_bool "$2"; shift 2 ;;
      color|colorindex|colorid|backgroundcolor|foregroundcolor|summary) need_value $# "String"; shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  known_user "$(lower "$user")" || not_a_user "$user" Add
  if still_provisioning "$user"; then
    printf 'User: %s, Calendar Service/App not enabled\n' "$user" 1>&2
    exit 73
  fi
  case "$cal" in
    *missing*|*nonexistent*) printf '  User: %s, Calendar: %s, Add Failed: Not Found\n' "$user" "$cal" 1>&2; exit 50 ;;
  esac
  listed=""
  if [ "$cal" = "$user" ]; then listed=1; fi
  if [ "$user" = "alice@example.com" ] && grep -qF "\"id\": \"$cal\"" "$GAM_MOCK_FIXTURES/user_calendars.json"; then listed=1; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/subscribed/$user" ] && grep -qxF "$cal" "$GAM_MOCK_STATE/subscribed/$user"; then listed=1; fi
  # calendarList.insert answers Not Found for a calendar the person has no access to. With GAM_MOCK_STATE,
  # a calendar the run has shared is judged by the rules written to it (acl_lets); one it hasn't is not.
  if [ -z "$listed" ] && [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/calacl/$cal" ] \
      && ! acl_lets "$(lower "$user")" "$GAM_MOCK_STATE/calacl/$cal"; then
    printf '  User: %s, Calendar: %s, Add Failed: Not Found\n' "$user" "$cal" 1>&2; exit 50
  fi
  if [ -n "$listed" ]; then
    printf '  User: %s, Calendar: %s, Add Failed: Duplicate\n' "$user" "$cal" 1>&2; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    mkdir -p "$GAM_MOCK_STATE/subscribed"
    printf '%s\n' "$cal" >> "$GAM_MOCK_STATE/subscribed/$user"
  fi
  printf '  User: %s, Calendar: %s, Added\n' "$user" "$cal"
  exit 0
fi

# `gam user <email> add|create event <UserCalendarEntity> [id <S>] <EventAttribute>+ [<notification>]`
if [ "${1:-}" = "user" ] && { [ "${3:-}" = "add" ] || [ "${3:-}" = "create" ]; } && [ "${4:-}" = "event" ]; then
  [ -n "${5:-}" ] || missing_arg "UserCalendarEntity"
  user="$2"; cal="$5"; shift 5
  attrs=0
  while [ $# -gt 0 ]; do
    case "$1" in
      id) need_value $# "String"; shift 2 ;;
      summary|description|location|attendee|optionalattendee|timezone|color|recurrence|resource)
        need_value $# "String"; shift 2; attrs=$((attrs + 1)) ;;
      start|starttime|end|endtime)
        need_value $# "Time"
        if [ "$2" = "allday" ]; then need_date "${3:-}"; shift 3; else shift 2; fi
        attrs=$((attrs + 1)) ;;
      allday|birthday) need_value $# "Date"; need_date "$2"; shift 2; attrs=$((attrs + 1)) ;;
      available|tentative|googlemeet|hangoutsmeet|noreminders) shift; attrs=$((attrs + 1)) ;;
      notifyattendees) shift ;;
      sendnotifications) need_value $# "Boolean"; need_bool "$2"; shift 2 ;;
      sendupdates)
        case "${2:-}" in all|externalonly|none) ;; *) invalid_choice "${2:-}" "all|externalonly|none" ;; esac
        shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  [ "$attrs" -gt 0 ] || missing_arg "EventAttribute"
  check_exists "User" "$user"
  echo "User: $user, Calendar: $cal, Event: MockEvent_1, Added"
  exit 0
fi

# `gam calendars <id> delete events [<EventEntity>] [doit] [<EventNotificationAttribute>]`. Without `doit`
# GAM only reports what it would delete and does NOT delete — an app that forgot `doit` would show
# "Event deleted." for an event that still exists — so a doit-less delete fails here.
if { [ "${1:-}" = "calendars" ] || [ "${1:-}" = "calendar" ]; } && [ "${3:-}" = "delete" ] && [ "${4:-}" = "events" ]; then
  [ -n "${2:-}" ] || missing_arg "CalendarEntity"
  cal="$2"; shift 4
  eid=""; doit=""
  while [ $# -gt 0 ]; do
    case "$1" in
      id|eventid|event|events) need_value $# "EventId"; eid="$2"; shift 2 ;;
      doit) doit=1; shift ;;
      notifyattendees) shift ;;
      sendnotifications) need_value $# "Boolean"; need_bool "$2"; shift 2 ;;
      sendupdates)
        case "${2:-}" in all|externalonly|none) ;; *) invalid_choice "${2:-}" "all|externalonly|none" ;; esac
        shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  if [ -z "$eid" ]; then
    echo "ERROR: mock: delete events with no event id would select every event - never emitted" 1>&2; exit 2
  fi
  if [ -z "$doit" ]; then
    printf 'Calendar: %s, Event: %s, Delete not performed: Use doit argument to perform action\n' "$cal" "$eid" 1>&2
    exit 51
  fi
  check_exists "Event" "$eid"
  echo "Calendar: $cal, Event: $eid, Deleted"
  exit 0
fi

# `gam user <assignee> create tasklist <TasklistAttribute>* [returnidonly] [formatjson]` -> with
# returnidonly, GAM prints just the new tasklist id.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "create" ] && [ "${4:-}" = "tasklist" ]; then
  user="$2"; shift 4
  idonly=""
  while [ $# -gt 0 ]; do
    case "$1" in
      title) need_value $# "String"; shift 2 ;;
      returnidonly) idonly=1; shift ;;
      formatjson) shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  check_exists "User" "$user"
  # The token failure is per account, not per API, so the signature's live wording is assumed here.
  if still_provisioning "$user"; then not_ready_token "$user" "Tasklist Create"; fi
  if [ -n "$idonly" ]; then echo "MockTasklist_abc123"; else echo "User: $user, Tasklist: MockTasklist_abc123, Added"; fi
  exit 0
fi

# `gam user <a> create task <TasklistEntity> <TaskAttribute>* [parent <id>] [previous <id>]` -> a task on
# the list. Real GAM 404s if the tasklist id doesn't exist, so only the id our create-tasklist handler
# returned succeeds — before this, ANY id passed and "Created N of N" proved nothing (the mock lied).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "create" ] && [ "${4:-}" = "task" ]; then
  [ -n "${5:-}" ] || missing_arg "TasklistEntity"
  user="$2"; list="$5"; shift 5
  while [ $# -gt 0 ]; do
    case "$1" in
      title|notes|due|parent|previous) need_value $# "String"; shift 2 ;;
      status)
        case "${2:-}" in needsaction|completed) ;; *) invalid_choice "${2:-}" "needsaction|completed" ;; esac
        shift 2 ;;
      *) invalid_arg "$1" ;;
    esac
  done
  case "$list" in
    MockTasklist_abc123) echo "User: $user, Task: MockTask created" ;;
    *) echo "ERROR: 404: Tasklist not found - notFound" 1>&2; exit 1 ;;
  esac
  exit 0
fi

# `gam sendemail [recipient|to] <RecipientEntity> [subject <S>] [message <S>] [html [<B>]] ...` -> send.
# Real GAM 400s on a bad recipient, so a *SENDFAIL* address fails like an invalid `to` header.
if [ "${1:-}" = "sendemail" ]; then
  shift
  case "${1:-}" in recipient|to) shift ;; esac
  [ -n "${1:-}" ] || missing_arg "RecipientEntity"
  to="$1"; shift
  while [ $# -gt 0 ]; do
    case "$1" in
      from|mailbox|replyto|cc|bcc|subject|message|textmessage|htmlmessage) need_value $# "String"; shift 2 ;;
      html) shift; if is_bool "${1:-}"; then shift; fi ;;
      singlemessage) shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  case "$to" in
    *SENDFAIL*) echo "ERROR: 400: Bad Request - invalidArgument: Invalid to header" 1>&2; exit 1 ;;
  esac
  echo "Email sent to $to"
  exit 0
fi

# `gam create|add datatransfer|transfer <old> <DataTransferServiceList> <new> [private|shared|all] [release_resources]`
# (doCreateDataTransfer). GAM resolves each owner to a user ID as it reads it (convertEmailAddressToUID): an address that
# isn't a user ends the command there, before any transfer (entityDoesNotExistExit). The same account twice, an alias of
# the old owner included, is a usage error. On success GAM prints "Transfer Request Performed", then the transfer's ID,
# services, From and To (the Data Transfer API's app names). With GAM_MOCK_STATE a transfer stays in progress for the old
# owner, and a second one is Google's 409, which GAM's callGAPI doesn't expect: systemErrorExit(HTTP_ERROR_RC, 9). An <old>
# containing CONFLICT409 does the same without state.
transfer_owner() {  # <address>: the primary it resolves to, or the command ends as GAM's lookup does
  owner=$(lower "$1")
  # A failure trigger is not an account's absence: a pseudo-user, as *pending* is for print datatransfers.
  case "$owner" in *conflict409*|*pending*|*sweep*|*signoutfail*|*fwdfail*) printf '%s' "$owner"; return ;; esac
  if known_user "$owner"; then printf '%s' "$owner"; return; fi
  held=$(duplicate_of "$owner")
  case "$held" in
    "User Alias: "*) printf '%s' "${held##*, User: }"; return ;;
  esac
  does_not_exist_exit "User" "$1"
}
if { [ "${1:-}" = "create" ] || [ "${1:-}" = "add" ]; } && { [ "${2:-}" = "datatransfer" ] || [ "${2:-}" = "transfer" ]; }; then
  [ -n "${3:-}" ] || missing_arg "OldOwnerID"
  old_owner=$(transfer_owner "$3")
  [ -n "${4:-}" ] || missing_arg "DataTransferServiceList"
  services="calendar|datastudio|lookerstudio|data studio|googledrive|gdrive|drive|drive and docs"
  apps=""
  old_ifs=$IFS; IFS=,
  for svc in $4; do
    case "$svc" in
      calendar) app="Calendar" ;;
      datastudio|lookerstudio|"data studio") app="Looker Studio" ;;
      googledrive|gdrive|drive|"drive and docs") app="Drive and Docs" ;;
      *) IFS=$old_ifs; invalid_choice "$svc" "$services" ;;
    esac
    apps="${apps:+$apps,}$app"
  done
  IFS=$old_ifs
  [ -n "${5:-}" ] || missing_arg "NewOwnerID"
  new_owner=$(transfer_owner "$5")
  [ "$old_owner" != "$new_owner" ] || usage_error "New owner must differ from old owner"
  old="$3"; svcs="$4"; new="$5"; shift 5
  while [ $# -gt 0 ]; do
    case "$1" in
      # PRIVACY_LEVEL is a Drive parameter: GAM's _assignAppParameter refuses it (usage error) when no
      # listed app takes it.
      private|shared|all)
        case ",$svcs," in
          *,drive,*|*,googledrive,*|*,gdrive,*|*",drive and docs,"*) ;;
          *) usage_error "No data transfer application for key PRIVACY_LEVEL" ;;
        esac
        shift ;;
      # RELEASE_RESOURCES is a Calendar parameter: refused the same way when Calendar isn't listed (it was accepted alone,
      # more permissive than GAM, until roadmap 3.4 offered it).
      release_resources)
        case ",$svcs," in
          *,calendar,*) ;;
          *) usage_error "No data transfer application for key RELEASE_RESOURCES" ;;
        esac
        shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  conflict() { echo "ERROR: 409: conflict - Data transfer already in progress for the user." 1>&2; exit 9; }
  case "$old" in *CONFLICT409*) conflict ;; esac
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    [ ! -e "$GAM_MOCK_STATE/transfers/$old_owner" ] || conflict
    mkdir -p "$GAM_MOCK_STATE/transfers"
    printf '%s\n' "$new_owner" > "$GAM_MOCK_STATE/transfers/$old_owner"
  fi
  echo "Transfer Request Performed"
  echo "  Transfer ID: MockTransfer_$(printf '%s' "$old_owner" | cksum | cut -d' ' -f1)"
  echo "  Service: $apps"
  echo "  From: $old"
  echo "  To: $new"
  exit 0
fi

# `gam user <u> print tokens` -> GAM's CSV (_printShowTokens), the grants in tokens.csv of that account; an account with none writes the
# header and no row. An address that isn't a user is entityUnknownWarning: "User: <u>, Does not exist", 56; outside the domain "Service
# not applicable", 73. GAM_MOCK_STATE/denied/tokens is ClientAPIAccessDeniedExit, 12. No option is modelled.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && { [ "${4:-}" = "tokens" ] || [ "${4:-}" = "token" ]; }; then
  owner=$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')
  [ $# -eq 4 ] || not_modelled "print tokens with $5"
  # _printShowTokens at the 7.52.05 tag: the person is announced (printGettingEntityItemForWhom, 74648) before the API call,
  # as `print tokens` does for every account (failure-log 2026-10-30). A refused admin token is ClientAPIAccessDeniedExit,
  # API_ACCESS_DENIED_RC 12, before writeCSVfile: no titles. A person who doesn't exist is entityUnknownWarning, then the
  # titles as usual and 56 (73 outside the domain).
  printf 'Getting Access Tokens for %s\n' "$owner" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/tokens" ]; then
    printf '\nERROR: Not Authorized to access this resource/api\n\nERROR: Reauthentication is needed, please run\n\ngam oauth create\n' 1>&2
    exit 12
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/tokens_gone/$owner" ]; then   # deleted mid-read
    printf 'User: %s, Does not exist\n' "$owner" 1>&2; head -n 1 "$GAM_MOCK_FIXTURES/tokens.csv"; exit 56
  fi
  if ! in_directory "$owner"; then
    case "$owner" in
      *@example.com) printf 'User: %s, Does not exist\n' "$owner" 1>&2; head -n 1 "$GAM_MOCK_FIXTURES/tokens.csv"; exit 56 ;;
      *) printf 'User: %s, Service not applicable/Does not exist\n' "$owner" 1>&2; head -n 1 "$GAM_MOCK_FIXTURES/tokens.csv"; exit 73 ;;
    esac
  fi
  head -n 1 "$GAM_MOCK_FIXTURES/tokens.csv"
  tail -n +2 "$GAM_MOCK_FIXTURES/tokens.csv" | while IFS= read -r line; do
    if [ "${line%%,*}" = "$owner" ]; then printf '%s\n' "$line"; fi
  done
  exit 0
fi

# `gam print tokens` -> GAM's CSV (_printShowTokens, gam/__init__.py:74077 at 7.50.00): tokens.csv's grants for every
# account but the suspended ones (the default entity, ENTITY_ALL_USERS_NS), a row per grant, the scopes space-joined
# (csv_output_field_delimiter's default). Each account gets its "Getting Access Tokens for" line on stderr, grants or
# not (printGettingEntityItemForWhom). GAM_MOCK_STATE/denied/tokens is ClientAPIAccessDeniedExit, API_ACCESS_DENIED_RC
# 12, on the first account. GAM_MOCK_STATE/tokens_gone/<address> names an account it can't read: entityUnknownWarning,
# then the CSV as usual, and 56 at the end. No option or entity is modelled.
# `gam print tokens users <a,b,…>` (audit runs, F3): those accounts' grants, suspended ones included (`users` is
# convertEntityToList: no suspension filter), each announced, the same CSV. An address the directory doesn't hold is
# entityUnknownWarning, 56 at the end (73 outside the domain), the rest read; GAM_MOCK_STATE/denied/tokens is 12.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "tokens" ] && [ "${3:-}" = "users" ]; then
  [ $# -eq 4 ] && [ -n "$4" ] || not_modelled "print tokens users with other than one list"
  listed=$(lower "$4" | tr ',' ' ')
  count=$(printf '%s' "$listed" | wc -w | tr -d ' ')
  i=0; rc=0; gone=""
  for user in $listed; do
    i=$((i + 1))
    printf 'Getting Access Tokens for %s (%s/%s)\n' "$user" "$i" "$count" 1>&2
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/tokens" ]; then
      printf '\nERROR: Not Authorized to access this resource/api\n' 1>&2; exit 12
    fi
    if ! in_directory "$user" || { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/tokens_gone/$user" ]; }; then
      case "$user" in *@example.com) printf 'User: %s, Does not exist (%s/%s)\n' "$user" "$i" "$count" 1>&2; rc=56 ;;
        *) printf 'User: %s, Service not applicable/Does not exist (%s/%s)\n' "$user" "$i" "$count" 1>&2; [ "$rc" = 56 ] || rc=73 ;; esac
      gone="$gone $user"
    fi
  done
  head -n 1 "$GAM_MOCK_FIXTURES/tokens.csv"
  tail -n +2 "$GAM_MOCK_FIXTURES/tokens.csv" | while IFS= read -r line; do
    user=${line%%,*}
    case "$gone " in *" $user "*) continue ;; esac   # an account GAM couldn't read has no row
    case " $listed " in *" $user "*) printf '%s\n' "$line" ;; esac
  done
  exit $rc
fi
if [ "${1:-}" = "print" ] && { [ "${2:-}" = "tokens" ] || [ "${2:-}" = "token" ]; }; then
  [ $# -eq 2 ] || not_modelled "print tokens with $3"
  active=$(grep -vF '"suspended": true' "$GAM_MOCK_FIXTURES/print_users.json" | sed -n 's/.*"primaryEmail": "\([^"]*\)".*/\1/p' | tr '\n' ' ')
  count=$(printf '%s' "$active" | wc -w | tr -d ' ')
  i=0
  rc=0
  gone=""
  for user in $active; do
    i=$((i + 1))
    printf 'Getting Access Tokens for %s (%s/%s)\n' "$user" "$i" "$count" 1>&2
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/tokens" ]; then
      printf '\nERROR: Not Authorized to access this resource/api\n\nERROR: Reauthentication is needed, please run\n\ngam oauth create\n' 1>&2
      exit 12
    fi
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/tokens_gone/$user" ]; then
      printf 'User: %s, Does not exist (%s/%s)\n' "$user" "$i" "$count" 1>&2
      gone="$gone $user"
      rc=56
    fi
  done
  head -n 1 "$GAM_MOCK_FIXTURES/tokens.csv"
  tail -n +2 "$GAM_MOCK_FIXTURES/tokens.csv" | while IFS= read -r line; do
    user=${line%%,*}
    case "$gone " in *" $user "*) continue ;; esac
    case " $active " in *" $user "*) printf '%s\n' "$line" ;; esac
  done
  exit $rc
fi

# `gam print licenses` -> GAM's CSV (doPrintLicenses, read at the 7.52.04 tag): `userId,productId,productDisplay,skuId,
# skuDisplay`, userId lowercased, the seats in licenses.csv (left@example.com holds one and isn't in the directory; bob,
# suspended, holds two). Only the bare command is modelled: the app names no product or SKU. With none named GAM lists
# every product it knows and passes over one Google refuses (invalid, forbidden, invalidArgument) without a word or a
# code: GAM_MOCK_STATE/licenses_silent is every product refused, the titles alone and exit 0. GAM_MOCK_STATE/nolicensing
# is an admin token without the License Manager scope (buildGAPIObject: NO_SCOPES_FOR_API_RC, 15, before any read).
if [ "${1:-}" = "print" ] && [ "${2:-}" = "licenses" ]; then
  [ $# -eq 2 ] || not_modelled "print licenses with $3"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nolicensing" ]; then
    printf '\nERROR: There are no scopes authorized for the API(s): License Manager API\n' 1>&2
    exit 15
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/licenses_silent" ]; then
    head -n 1 "$(seats_file)"
    exit 0
  fi
  # GAM_MOCK_STATE/licenses_partial: Google refused one product (Google Vault), passed over the same way: the other
  # products' seats and exit 0, nothing to tell it from a whole read.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/licenses_partial" ]; then
    grep -v ',Google-Vault,' "$(seats_file)"
    exit 0
  fi
  cat "$(seats_file)"
  exit 0
fi

# Audit runs' shared drive permissions (F3), as the 7.52.04 tag's doPrintShowSharedDrives and doPrintShowSharedDriveACLs
# print them: both run as the admin with domain admin access (the `User` column), one row per drive or permission, sorted by
# drive name. Data: shared_drives.json (one drive a line) and shared_drive_acls.tsv (drive id, a permission). Only the shapes
# the app sends are modelled. GAM_MOCK_STATE/nodrives is a domain with no shared drive: the titles and NO_ENTITIES_FOUND_RC
# (60). GAM_MOCK_STATE/denied/drives is drives.list refused: entityActionFailedWarning, the titles alone, exit 50.
# GAM_MOCK_STATE/acl_dropped/<drive id> is a drive whose permissions.list Google refused: printShowSharedDriveACLs passes
# fileNotFound, forbidden, insufficient*Permissions, internalError, unknownError and invalid WITHOUT a word or a code, so
# the drive is simply missing from the table, exit 0; with every drive dropped, the table is empty and GAM sets 60 as for
# none. GAM_MOCK_STATE/drive_token_silent is a service-account token Google refuses with one of REFRESH_PERM_ERRORS:
# buildGAPIServiceObject -> handleOAuthTokenError(softErrors) returns None with no word, the loop `continue`s before the
# none check, so both reads write their titles alone and exit 0 (printShowSharedDrives, printShowSharedDriveACLs).
drives_admin() { printf 'admin@example.com'; }
# The drives' permissions: the fixture, or under GAM_MOCK_STATE the copy a member change (roadmap 4.7) made, so every read
# after a write sees it.
drive_acls_file() {
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/drive_acls.tsv" ]; then printf '%s' "$GAM_MOCK_STATE/drive_acls.tsv"
  else printf '%s' "$GAM_MOCK_FIXTURES/shared_drive_acls.tsv"; fi
}
drives_refused() {  # <titles>
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/drive_token_silent" ]; then printf '%s\n' "$1"; exit 0; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/drives" ]; then
    printf 'User: %s, Shared Drive: , Print Failed: The user does not have sufficient permissions\n' "$(drives_admin)" 1>&2
    printf '%s\n' "$1"; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nodrives" ]; then printf '%s\n' "$1"; exit 60; fi
}
if [ "${1:-}" = "print" ] && [ "${2:-}" = "shareddrives" ] && [ $# -eq 2 ]; then
  # Bare (a named report, plan F7a): each drive flattened (fields='*'), User,id,name first; the fixture's fields only.
  # showOrgUnitPaths defaults on with admin access, so GAM first reads the org units with the admin token
  # (getOrgUnitIdToPathMap) and adds `orgUnit`, the path, or Unknown for an ID that read didn't list. GAM_MOCK_STATE/
  # orgs_failed is that read failing: _getOrgUnits warns and returns None, which the map then iterates: a traceback, exit
  # 1, no CSV.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/orgs_failed" ]; then
    printf 'Organizational Unit: /, Failed: Does not exist\nTraceback (most recent call last):\nTypeError: '"'"'NoneType'"'"' object is not iterable\n' 1>&2
    exit 1
  fi
  drives_refused 'User,id,name'
  printf 'User,id,name,createdTime,hidden,orgUnit,orgUnitId\n'
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    hid=$(printf '%s' "$record" | sed -n 's/.*"hidden": \([a-z]*\).*/\1/p')
    sd_ou=$(json_opt orgUnitId "$record")
    sd_path=$(org_units | sed -n "${sd_ou#03ph8a2z}p")
    gam_row "$(drives_admin)" "$(json_text id "$record")" "$(json_text name "$record")" "$(json_opt createdTime "$record")" \
      "$( [ "$hid" = true ] && echo True || echo False)" "${sd_path:-Unknown}" "$sd_ou"
  done < "$GAM_MOCK_FIXTURES/shared_drives.json"
  exit 0
fi
if [ "${1:-}" = "print" ] && [ "${2:-}" = "shareddrives" ]; then
  [ "$*" = "print shareddrives noorgunits formatjson" ] || not_modelled "print shareddrives other than noorgunits formatjson"
  drives_refused 'User,id,name,JSON'
  printf 'User,id,name,JSON\n'
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    gam_row "$(drives_admin)" "$(json_text id "$record")" "$(json_text name "$record")" "$record"
  done < "$GAM_MOCK_FIXTURES/shared_drives.json"
  exit 0
fi
if [ "${1:-}" = "print" ] && { [ "${2:-}" = "shareddriveacls" ] || [ "${2:-}" = "shareddriveorganizers" ]; } && [ $# -eq 2 ]; then
  # Bare (named reports, plan F7a), from the same data. shareddriveacls: one row per drive, its permissions flattened
  # (flattenJSON writes the list's length, `permissions`, then permissions.N.emailAddress/role/type), a drive with no
  # permission left out (shownopermissionsdrives defaults false). shareddriveorganizers: id,name,organizers,createdTime,
  # every drive, `organizers` its FIRST user organizer in the primary domain with an address (oneOrganizer defaults True),
  # blank for none. Both drop a drive whose permissions Google refused (acl_dropped) without a word, set 60 when no drive
  # is left, sort by name.
  if [ "$2" = "shareddriveorganizers" ]; then drives_refused 'id,name,organizers,createdTime'
  else drives_refused 'User,id,name,createdTime'; fi
  TAB=$(printf '\t'); sd_wrote=""; sd_max=0
  sd_out=$(while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    sd_id=$(json_text id "$record")
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/acl_dropped/$sd_id" ]; then continue; fi
    printf '%s\t%s\t%s' "$sd_id" "$(json_text name "$record")" "$(json_text createdTime "$record")"
    grep "^$sd_id$TAB" "$(drive_acls_file)" | cut -f 2 | while IFS= read -r perm; do
      printf '\t%s|%s|%s' "$(json_opt emailAddress "$perm")" "$(json_opt role "$perm")" "$(json_opt type "$perm")"
    done
    printf '\n'
  done < "$GAM_MOCK_FIXTURES/shared_drives.json" | sort -t "$TAB" -k2,2)
  if [ "$2" = "shareddriveorganizers" ]; then
    printf 'id,name,organizers,createdTime\n'
    printf '%s\n' "$sd_out" | while IFS= read -r line; do
      [ -n "$line" ] || continue
      orgs=$(printf '%s\n' "$line" | tr '\t' '\n' | tail -n +4 | awk -F'|' '$2 == "organizer" && $3 == "user" && $1 ~ /@example\.com$/ {print $1; exit}')
      gam_row "$(printf '%s' "$line" | cut -f1)" "$(printf '%s' "$line" | cut -f2)" "$orgs" "$(printf '%s' "$line" | cut -f3)"
    done
    [ -n "$sd_out" ] || exit 60
    exit 0
  fi
  sd_max=$(printf '%s\n' "$sd_out" | awk -F'\t' '{ if (NF - 3 > m) m = NF - 3 } END { print m + 0 }')
  sd_titles="User,id,name,createdTime,permissions"; k=0
  while [ "$k" -lt "$sd_max" ]; do sd_titles="$sd_titles,permissions.$k.emailAddress,permissions.$k.role,permissions.$k.type"; k=$((k + 1)); done
  printf '%s\n' "$sd_titles"
  printf '%s\n' "$sd_out" | while IFS= read -r line; do
    [ -n "$line" ] || continue
    [ "$(printf '%s' "$line" | awk -F'\t' '{ print NF }')" -gt 3 ] || continue     # no permission: left out
    sd_wrote=1
    US=$(printf '\037')    # a separator that isn't whitespace to IFS, so an empty cell stays a cell
    cells=$(printf '%s' "$line" | awk -F'\t' -v m="$sd_max" -v us="$US" '{ out = ""; for (i = 4; i < 4 + m; i++) { split($i, p, "|"); out = out us p[1] us p[2] us p[3] } print substr(out, 2) }')
    set -- "$(drives_admin)" "$(printf '%s' "$line" | cut -f1)" "$(printf '%s' "$line" | cut -f2)" "$(printf '%s' "$line" | cut -f3)" \
      "$(printf '%s' "$line" | awk -F'\t' '{ print NF - 3 }')"
    old_ifs=$IFS; IFS=$US
    # shellcheck disable=SC2086
    for c in $cells; do set -- "$@" "$c"; done
    IFS=$old_ifs
    gam_row "$@"
  done
  printf '%s\n' "$sd_out" | awk -F'\t' 'NF > 3 { found = 1 } END { exit !found }' || exit 60
  exit 0
fi
if [ "${1:-}" = "print" ] && [ "${2:-}" = "shareddriveacls" ]; then
  [ "$*" = "print shareddriveacls oneitemperrow shownopermissionsdrives true formatjson" ] \
    || not_modelled "print shareddriveacls other than oneitemperrow shownopermissionsdrives true formatjson"
  drives_refused 'User,id,name,createdTime,JSON'
  printf 'User,id,name,createdTime,JSON\n'
  TAB=$(printf '\t')
  sd_wrote=""
  while IFS= read -r record || [ -n "$record" ]; do
    [ -n "$record" ] || continue
    sd_id=$(json_text id "$record"); sd_name=$(json_text name "$record"); sd_made=$(json_text createdTime "$record")
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/acl_dropped/$sd_id" ]; then continue; fi
    sd_wrote=1
    if ! grep -q "^$sd_id$TAB" "$(drive_acls_file)"; then
      gam_row "$(drives_admin)" "$sd_id" "$sd_name" "$sd_made" '{}'   # shownopermissionsdrives true: the drive, no permission
      continue
    fi
    grep "^$sd_id$TAB" "$(drive_acls_file)" | cut -f 2 | while IFS= read -r perm; do
      gam_row "$(drives_admin)" "$sd_id" "$sd_name" "$sd_made" "{\"permission\": $perm}"
    done
  done < "$GAM_MOCK_FIXTURES/shared_drives.json"
  [ -n "$sd_wrote" ] || exit 60      # every drive dropped: matchFeed empty, NO_ENTITIES_FOUND_RC, as for none
  exit 0
fi

# One shared drive's members (roadmap 4.7): the top-level drivefileacl commands as the 7.52.05 tag runs them, the admin with
# domain admin access on the drive itself (doPrintShowDriveFileACLs, doCreateDriveFileACL, doUpdateDriveFileACLs,
# doDeleteDriveFileACLs). Only the shapes the app sends: `shareddriveid <id>`, a member as `id:<permission ID>`, formatjson.
# The read writes one row per drive it read, `Owner,id,JSON`, JSON {"permissions": [...]} even with none. Google not knowing
# the drive (notFound) or refusing it (GAM_MOCK_STATE/acl_dropped/<id>: forbidden) is entityActionFailedWarning, exit 50,
# the titles alone. GAM_MOCK_STATE/drive_token_silent skips the admin without a word (_validateUserGetFileIDs gets no
# service): the read writes its titles alone and a write writes nothing, both exit 0. A write that ran says "Drive
# File/Folder ID: <drive>, Permission ID: <id>, <Created|Updated|Deleted>" on stdout (entityActionPerformed). Google's own
# refusals: a role of owner (ownerOnTeamDriveItemNotSupported), an outside address on a drive limited to the domain's users
# (teamDriveDomainUsersOnlyRestriction), each exit 50; an update or a delete of a permission the drive doesn't hold is
# entityDoesNotHaveItemWarning, exit 56. Under GAM_MOCK_STATE a write changes drive_acls.tsv there, which every read uses.
drive_known() { grep -q "\"id\": \"$1\"" "$GAM_MOCK_FIXTURES/shared_drives.json"; }
drive_silent() { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/drive_token_silent" ]; }
drive_acls_copy() {  # the permissions a write may change: GAM_MOCK_STATE's copy (without a state dir, nothing is kept)
  [ -n "${GAM_MOCK_STATE:-}" ] || return 1
  [ -e "$GAM_MOCK_STATE/drive_acls.tsv" ] || cp "$GAM_MOCK_FIXTURES/shared_drive_acls.tsv" "$GAM_MOCK_STATE/drive_acls.tsv"
}
drive_role() {  # <GAM's word>: Drive's role (DRIVEFILE_ACL_ROLES_MAP), nothing for a word getChoice refuses
  case "$(lower "$1")" in
    commenter) echo commenter ;; contentmanager|fileorganizer|fileorganiser) echo fileOrganizer ;;
    contributor|editor|writer) echo writer ;; manager|organizer|organiser) echo organizer ;; owner) echo owner ;;
    read|reader|viewer) echo reader ;;
  esac
}
DRIVE_ROLE_WORDS='commenter|contentmanager|contributor|editor|fileorganizer|fileorganiser|manager|organizer|organiser|owner|read|reader|viewer|writer'
drive_acl_member() {  # <drive> <permission ID>: whether the drive holds it
  awk -F '\t' -v d="$1" -v p="\"id\": \"$2\"" '$1 == d && index($2, p) { found = 1 } END { exit !found }' "$(drive_acls_file)"
}
drive_acl_unknown() {  # <verb> <drive>: Google doesn't know the drive
  printf '  User: %s, Shared Drive: %s, %s Failed: Shared drive not found: %s\n' "$(drives_admin)" "$2" "$1" "$2" 1>&2
  exit 50
}
if [ "${1:-}" = "print" ] && [ "${2:-}" = "drivefileacls" ]; then
  { [ $# -eq 5 ] && [ "$3" = shareddriveid ] && [ "$5" = formatjson ]; } \
    || not_modelled "print drivefileacls other than shareddriveid <id> formatjson"
  sd_id=$4
  if drive_silent; then printf 'Owner,id,JSON\n'; exit 0; fi
  if ! drive_known "$sd_id"; then
    printf 'User: %s, Shared Drive: %s, Print Failed: Shared drive not found: %s\n' "$(drives_admin)" "$sd_id" "$sd_id" 1>&2
    printf 'Owner,id,JSON\n'; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/acl_dropped/$sd_id" ]; then
    printf 'User: %s, Drive File/Folder ID: %s, Print Failed: The user does not have sufficient permissions for this file.\n' \
      "$(drives_admin)" "$sd_id" 1>&2
    printf 'Owner,id,JSON\n'; exit 50
  fi
  TAB=$(printf '\t')
  perms=$(grep "^$sd_id$TAB" "$(drive_acls_file)" | cut -f 2 | paste -sd ',' -)
  printf 'Owner,id,JSON\n'
  gam_row "$(drives_admin)" "$sd_id" "{\"permissions\": [$perms]}"
  exit 0
fi
if { [ "${1:-}" = "create" ] || [ "${1:-}" = "add" ]; } && [ "${2:-}" = "drivefileacl" ]; then
  { [ $# -eq 8 ] && [ "$3" = shareddriveid ] && [ "$7" = role ]; } \
    || not_modelled "create drivefileacl other than shareddriveid <id> user|group <address> role <role>"
  sd_id=$4; kind=$(lower "$5"); who=$(lower "$6")
  case "$kind" in
    user|group) ;;
    anyone|domain) not_modelled "create drivefileacl $kind" ;;
    *) usage_error "Invalid choice ($5): Expected <anyone|domain|group|user>" ;;
  esac
  role=$(drive_role "$8"); [ -n "$role" ] || usage_error "Invalid choice ($8): Expected <$DRIVE_ROLE_WORDS>"
  if drive_silent; then exit 0; fi
  if [ "$1" = create ]; then verb=Create; done_word=Created; else verb=Add; done_word=Added; fi
  printf 'User: %s, %s 1 Drive File/Folder ACL\n' "$(drives_admin)" "$verb"
  drive_known "$sd_id" || drive_acl_unknown "$verb" "$sd_id"
  failed() { printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, %s Failed: %s\n' "$(drives_admin)" "$sd_id" "$who" "$verb" "$1" 1>&2; exit 50; }
  [ "$role" != owner ] || failed "Owner role is not supported for items in shared drives."
  if grep "\"id\": \"$sd_id\"" "$GAM_MOCK_FIXTURES/shared_drives.json" | grep -q '"domainUsersOnly": true' \
     && [ "${who#*@}" != example.com ]; then
    failed "This shared drive only allows members from its own domain."
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/drive_acl_refused" ]; then failed "Bad Request"; fi
  if drive_acls_copy; then
    new_id="09$(wc -l < "$GAM_MOCK_STATE/drive_acls.tsv" | tr -d ' ')1"
    printf '%s\t{"deleted": false, "domain": "%s", "emailAddress": "%s", "id": "%s", "kind": "drive#permission", "role": "%s", "type": "%s"}\n' \
      "$sd_id" "${who#*@}" "$who" "$new_id" "$role" "$kind" >> "$GAM_MOCK_STATE/drive_acls.tsv"
  fi
  printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, %s\n' "$(drives_admin)" "$sd_id" "$who" "$done_word"
  exit 0
fi
if [ "${1:-}" = "update" ] && [ "${2:-}" = "drivefileacl" ]; then
  { [ $# -eq 7 ] && [ "$3" = shareddriveid ] && [ "$6" = role ]; } \
    || not_modelled "update drivefileacl other than shareddriveid <id> id:<permission ID> role <role>"
  sd_id=$4
  case "$5" in id:?*) pid=${5#id:} ;; *) not_modelled "a drive member named other than id:<permission ID>" ;; esac
  role=$(drive_role "$7"); [ -n "$role" ] || usage_error "Invalid choice ($7): Expected <$DRIVE_ROLE_WORDS>"
  if drive_silent; then exit 0; fi
  printf 'User: %s, Update 1 Drive File/Folder ACL\n' "$(drives_admin)"
  drive_known "$sd_id" || drive_acl_unknown Update "$sd_id"
  failed() { printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, Update Failed: %s\n' "$(drives_admin)" "$sd_id" "$pid" "$1" 1>&2; exit 50; }
  if ! drive_acl_member "$sd_id" "$pid"; then   # permissionNotFound: entityDoesNotHaveItemWarning, as for a delete
    printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, Does not exist\n' "$(drives_admin)" "$sd_id" "$pid" 1>&2
    exit 56
  fi
  [ "$role" != owner ] || failed "Owner role is not supported for items in shared drives."
  if drive_acls_copy; then
    awk -F '\t' -v OFS='\t' -v d="$sd_id" -v p="\"id\": \"$pid\"" -v r="$role" \
      '$1 == d && index($2, p) { gsub(/"role": "[A-Za-z]*"/, "\"role\": \"" r "\"", $2) } { print }' \
      "$GAM_MOCK_STATE/drive_acls.tsv" > "$GAM_MOCK_STATE/drive_acls.tmp" && mv "$GAM_MOCK_STATE/drive_acls.tmp" "$GAM_MOCK_STATE/drive_acls.tsv"
  fi
  printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, Updated\n' "$(drives_admin)" "$sd_id" "$pid"
  exit 0
fi
if [ "${1:-}" = "delete" ] && [ "${2:-}" = "drivefileacl" ]; then
  { [ $# -eq 5 ] && [ "$3" = shareddriveid ]; } || not_modelled "delete drivefileacl other than shareddriveid <id> id:<permission ID>"
  sd_id=$4
  case "$5" in id:?*) pid=${5#id:} ;; *) not_modelled "a drive member named other than id:<permission ID>" ;; esac
  if drive_silent; then exit 0; fi
  printf 'User: %s, Delete 1 Drive File/Folder ACL\n' "$(drives_admin)"
  drive_known "$sd_id" || drive_acl_unknown Delete "$sd_id"
  if ! drive_acl_member "$sd_id" "$pid"; then
    printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, Does not exist\n' "$(drives_admin)" "$sd_id" "$pid" 1>&2
    exit 56
  fi
  if drive_acls_copy; then
    awk -F '\t' -v d="$sd_id" -v p="\"id\": \"$pid\"" '!($1 == d && index($2, p))' \
      "$GAM_MOCK_STATE/drive_acls.tsv" > "$GAM_MOCK_STATE/drive_acls.tmp" && mv "$GAM_MOCK_STATE/drive_acls.tmp" "$GAM_MOCK_STATE/drive_acls.tsv"
  fi
  printf '  User: %s, Drive File/Folder ID: %s, Permission ID: %s, Deleted\n' "$(drives_admin)" "$sd_id" "$pid"
  exit 0
fi

# Create and rename a shared drive (roadmap 5.1), createSharedDrive and updateSharedDrive at the 7.52.05 tag, as the app
# sends them:
#   user <u> create shareddrive <Name>                 as that person, who becomes its Manager
#   update shareddrive shareddriveid <id> name <Name>  as the admin, useDomainAdminAccess
# The name is a getString with checkBlank: blank is a usage error (2). Create: an address that isn't a user fails at its
# token (50); GAM_MOCK_STATE/no_drive_create is the admin's policy (userCannotCreateTeamDrives, 50); a name another drive has
# is created anyway (Drive doesn't check). Rename: a drive Google doesn't have is entityActionFailedWarning (50). Under
# GAM_MOCK_STATE drives_created.tsv and drives_renamed.tsv keep what was done. Wording approximate.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "create" ] && [ "${4:-}" = "shareddrive" ]; then
  [ $# -eq 5 ] || not_modelled "create shareddrive with options"
  case "$5" in *[![:space:]]*) ;; *) usage_error "Blank argument: Expected <Name>" ;; esac
  known_user "$(lower "$2")" || not_a_user "$2" Create
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/no_drive_create" ]; then
    printf 'User: %s, Request ID: 6f1c0d2e-0000-4000-8000-000000000001, Create Failed: The user does not have sufficient permissions to create shared drives.\n' "$2" 1>&2
    exit 50
  fi
  n=1
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    n=$(( $(wc -l < "$GAM_MOCK_STATE/drives_created.tsv" 2>/dev/null || echo 0) + 1 ))
    printf '%s\t%s\n' "$(lower "$2")" "$5" >> "$GAM_MOCK_STATE/drives_created.tsv"
  fi
  printf 'User: %s, Shared Drive Name: %s, Shared Drive ID: 0ANEW%sUk9PVA, Created\n' "$(lower "$2")" "$5" "$n"
  exit 0
fi
if [ "${1:-}" = "update" ] && [ "${2:-}" = "shareddrive" ]; then
  { [ $# -eq 6 ] && [ "$3" = shareddriveid ] && [ "$5" = name ]; } || not_modelled "update shareddrive other than shareddriveid <id> name <name>"
  case "$6" in *[![:space:]]*) ;; *) usage_error "Blank argument: Expected <Name>" ;; esac
  if ! drive_known "$4"; then
    printf 'User: %s, Shared Drive ID: %s, Update Failed: Shared drive not found: %s\n' "$(drives_admin)" "$4" "$4" 1>&2
    exit 50
  fi
  [ -z "${GAM_MOCK_STATE:-}" ] || printf '%s\t%s\n' "$4" "$6" >> "$GAM_MOCK_STATE/drives_renamed.tsv"
  printf 'User: %s, Shared Drive Name: %s, Shared Drive ID: %s, Updated: name\n' "$(drives_admin)" "$6" "$4"
  exit 0
fi

# A folder into a shared drive (roadmap 4.8), moveDriveFile and copyDriveFile at the 7.52.05 tag, as the app sends them:
#   user <u> move drivefile id:<folder> teamdriveparentid <drive> retainsourcefolders duplicatefolders merge duplicatefiles skip
#   user <u> copy drivefile id:<folder> teamdriveparentid <drive> recursive copysubfilesownedby others duplicatefolders merge
#        duplicatefiles skip excludetrashed suppressnotselectedmessages
# The target drive is read first, before any file: one Google doesn't know is entityActionNotPerformedWarning, exit 51.
# verifyorganizer (on by default) then asks Drive for the person's own permission on the drive: anything but organizer is
# entityActionNotPerformedWarning "Role must be organizer", exit 51, and nothing moves. A folder the person doesn't own
# (drive_folders.tsv) is fileNotFound: entityActionFailedWarning, exit 50. The move lists each folder's children trashed or not: a trashed one into a shared drive is NOT_MOVABLE_IN_TRASH (not performed, 51). Each other
# file is one Drive update: the person's own moves; another's in the domain moves only when its owner is a member of the
# drive (else fileOwnerNotMemberOfTeamDrive); one owned outside the domain (example.com here) Drive refuses
# (crossDomainMoveRestriction). A refusal is entityActionFailedWarning, 50, and the rest still move. The copy skips the trash
# (excludetrashed) and, silently (suppressnotselectedmessages), the person's own files; it copies each other file still in
# the folder, and one it already copied is a duplicate the `skip` leaves (not performed, 51). setSysExitRC is last-wins, so
# the exit is the last warning's. Line wording approximate. Under GAM_MOCK_STATE, folder_moved.tsv and folder_copied.tsv keep
# what each run did.
if [ "${1:-}" = "user" ] && { [ "${3:-}" = "move" ] || [ "${3:-}" = "copy" ]; } && [ "${4:-}" = "drivefile" ]; then
  verb=$3
  if [ "$verb" = move ]; then
    { [ $# -eq 12 ] && [ "${5#id:}" != "$5" ] && [ "$6" = teamdriveparentid ] && [ "$8" = retainsourcefolders ] \
      && [ "$9" = duplicatefolders ] && [ "${10}" = merge ] && [ "${11}" = duplicatefiles ] && [ "${12}" = skip ]; } \
      || not_modelled "move drivefile other than id:<folder> teamdriveparentid <drive> retainsourcefolders duplicatefolders merge duplicatefiles skip"
  else
    { [ $# -eq 16 ] && [ "${5#id:}" != "$5" ] && [ "$6" = teamdriveparentid ] && [ "$8" = recursive ] \
      && [ "$9" = copysubfilesownedby ] && [ "${10}" = others ] && [ "${11}" = duplicatefolders ] && [ "${12}" = merge ] \
      && [ "${13}" = duplicatefiles ] && [ "${14}" = skip ] && [ "${15}" = excludetrashed ] \
      && [ "${16}" = suppressnotselectedmessages ]; } \
      || not_modelled "copy drivefile other than id:<folder> teamdriveparentid <drive> recursive copysubfilesownedby others duplicatefolders merge duplicatefiles skip excludetrashed suppressnotselectedmessages"
  fi
  user=$(lower "$2"); folder=${5#id:}; sd_id=$7; TAB=$(printf '\t')
  Verb=$( [ "$verb" = move ] && echo Move || echo Copy )
  if ! known_user "$user"; then
    printf 'User: %s, Drive File/Folder ID: %s, %s Failed: invalid_grant: Invalid email or User ID\n' "$user" "$folder" "$Verb" 1>&2
    exit 50
  fi
  # The target first (_getDriveFileParentInfo), before any file: a drive the person can't see is not performed, 51.
  drive_known "$sd_id" || { printf 'User: %s, Drive File: , Not Performed: shareddriveparentid: %s, File not found: %s.\n' \
    "$user" "$sd_id" "$sd_id" 1>&2; exit 51; }
  role=$(grep "^$sd_id$TAB" "$(drive_acls_file)" | cut -f 2 | grep "\"emailAddress\": \"$user\"" \
    | sed -n 's/.*"role": "\([a-zA-Z]*\)", "type".*/\1/p' | head -n 1)
  if [ "$role" != organizer ]; then
    printf 'User: %s, Shared Drive ID: %s, Role: %s, Not Performed: Role must be organizer\n' "$user" "$sd_id" "${role:-Unknown}" 1>&2
    exit 51
  fi
  if [ "$(folder_owner "$folder")" != "$user" ]; then
    printf 'User: %s, Drive File/Folder ID: %s, %s Failed: File not found: %s.\n' "$user" "$folder" "$Verb" "$folder" 1>&2
    exit 50
  fi
  rc=0
  printf 'User: %s, %s 1 Drive File/Folder\n' "$user" "$Verb"
  items=$(folder_items "$folder")
  while IFS= read -r record; do
    [ -n "$record" ] || continue
    id=$(json_text id "$record"); name=$(json_text name "$record"); owner=$(lower "$(item_owner "$record")")
    case "$record" in *'"mimeType": "application/vnd.google-apps.folder"'*) continue ;; esac
    trashed=""; case "$record" in *'"trashed": true'*) trashed=1 ;; esac
    if [ "$verb" = move ]; then
      if [ -n "$trashed" ]; then
        printf '  User: %s, Drive File: %s(%s), Not Performed: Not movable, in trash\n' "$user" "$name" "$id" 1>&2
        rc=51; continue
      fi
      member=""
      grep "^$sd_id$TAB" "$(drive_acls_file)" | grep -q "\"emailAddress\": \"$owner\"" && member=1
      why=""
      case "$owner" in
        "$user") ;;
        *@example.com) [ -n "$member" ] || why="The file owner is not a member of the shared drive." ;;
        *) why="Moving files across domains is not allowed." ;;
      esac
      if [ -n "$why" ]; then
        printf '  User: %s, Drive File: %s(%s), Move Failed: %s\n' "$user" "$name" "$id" "$why" 1>&2
        rc=50; continue
      fi
      [ -n "${GAM_MOCK_STATE:-}" ] && printf '%s\n' "$id" >> "$GAM_MOCK_STATE/folder_moved.tsv"
      printf '  User: %s, Drive File: %s(%s), Moved To: Shared Drive ID: %s, Drive File: %s(%s)\n' \
        "$user" "$name" "$id" "$sd_id" "$name" "$id"
    else
      { [ -n "$trashed" ] || [ "$owner" = "$user" ]; } && continue
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/folder_copied.tsv" ] && grep -qx "$id" "$GAM_MOCK_STATE/folder_copied.tsv"; then
        printf '  User: %s, Drive File: %s, Drive File: %s, Not Performed: Duplicate\n' "$user" "$name" "$name" 1>&2
        rc=51; continue
      fi
      [ -n "${GAM_MOCK_STATE:-}" ] && printf '%s\n' "$id" >> "$GAM_MOCK_STATE/folder_copied.tsv"
      printf '  User: %s, Drive File: %s(%s), Copied To: Shared Drive ID: %s, Drive File: %s(c%s)\n' \
        "$user" "$name" "$id" "$sd_id" "$name" "$id"
    fi
  done <<EOF_ITEMS
$items
EOF_ITEMS
  [ "$verb" = move ] && printf '  User: %s, Drive Folder: (%s), Retained\n' "$user" "$folder"
  exit $rc
fi

# `gam print alerts` (doPrintShowAlerts at the 7.56.00 tag; a named report, plan F7a): the Alert Center through the service
# account as the admin. Titles alertId,createTime always, then (sort titles) startTime,endTime,customerId,type,source,
# deleted and the flattened rest; none the two titles alone, exit 0 (60 never set). GAM_MOCK_STATE/denied/alerts is the
# service refused: 7.56.00 throws only badRequest/invalidArgument, so a 403 reaches callGAPI's systemErrorExit,
# "ERROR: 403: permissionDenied - <message>", HTTP_ERROR_RC 9, and no CSV (7.53.01 caught it as "Alerts Service/App not
# enabled", 73). GAM_MOCK_STATE/alerts_token_silent is a token Google refuses with one of REFRESH_PERM_ERRORS:
# handleOAuthTokenError returns None without a word and buildGAPIAlertCenterServiceObject exits with the unset rc, so
# nothing at all is written, exit 0.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "alerts" ]; then
  [ $# -eq 2 ] || not_modelled "print alerts with options"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/alerts_token_silent" ]; then exit 0; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/alerts" ]; then
    printf '\nERROR: 403: permissionDenied - The caller does not have permission\n' 1>&2; exit 9
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/no_alerts" ]; then echo "alertId,createTime"; exit 0; fi
  # flattenJSON(alert, timeObjects=ALERT_TIME_OBJECTS) also writes updateTime and metadata.* raw (not time objects; etag is
  # dropped at every level), and they move with any edit to an alert. GAM_MOCK_STATE/alerts_edited moves both times alone;
  # GAM_MOCK_STATE/alerts_closed is the first alert closed (its status changed, and both times with it).
  upd1="2026-11-18T07:12:05.120Z"; upd2="2026-11-20T15:40:03.004Z"; st1="NOT_STARTED"
  if [ -n "${GAM_MOCK_STATE:-}" ] && { [ -e "$GAM_MOCK_STATE/alerts_edited" ] || [ -e "$GAM_MOCK_STATE/alerts_closed" ]; }; then
    upd1="2026-11-23T09:01:44.871Z"; upd2="2026-11-23T09:02:10.302Z"
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/alerts_closed" ]; then st1="CLOSED"; fi
  echo "alertId,createTime,startTime,endTime,customerId,type,source,deleted,data.@type,data.email,metadata.alertId,metadata.customerId,metadata.severity,metadata.status,metadata.updateTime,updateTime"
  gam_row "a1b2c3d4-0001" "2026-11-18T07:12:00Z" "2026-11-18T07:10:00Z" "2026-11-18T07:10:00Z" "C03az79cb" \
    "Suspicious login" "Google identity" "False" "type.googleapis.com/google.apps.alertcenter.type.AccountWarning" "bob@example.com" \
    "a1b2c3d4-0001" "C03az79cb" "HIGH" "$st1" "$upd1" "$upd1"
  gam_row "a1b2c3d4-0002" "2026-11-20T15:40:00Z" "2026-11-20T15:38:00Z" "2026-11-20T15:38:00Z" "C03az79cb" \
    "User reported phishing" "Gmail phishing" "False" "type.googleapis.com/google.apps.alertcenter.type.MailPhishing" "" \
    "a1b2c3d4-0002" "C03az79cb" "MEDIUM" "NOT_STARTED" "$upd2" "$upd2"
  exit 0
fi

# `gam print chromeprofiles filter user_email="<address>" fields <ChromeProfileFieldNameList> formatjson` -> GAM's CSV,
# `name`, `profileId` and a `JSON` column per profile (doPrintShowChromeProfiles, gam/__init__.py:26525-26592 at 7.48.30;
# a person's page, Security tab): the profiles in mock_gam/chrome_profiles.json signed in with that address, none the
# titles alone (exit 0). Only that filter is modelled (the Chrome Management API's own field name, the address quoted);
# any other filter or option, or no formatjson, is refused; a field outside the grammar's <ChromeProfileFieldName> is
# getFieldsList's invalid choice. GAM_MOCK_STATE/noscope/chromemanagement is an authorization with no Chrome Management
# scope (buildGAPIObject: NO_SCOPES_FOR_API_RC, 15, before any request); GAM_MOCK_STATE/denied/chromeprofiles the API's
# refusal, without the Profiles scope (entityActionFailedExit, ACTION_FAILED_RC, 50; Google's words approximate).
# Not modelled: whether the API matches the address in another case, and what an unreported profile lacks.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "chromeprofiles" ]; then
  shift 2; fj=""; owner=""
  while [ $# -gt 0 ]; do
    case "$1" in
      filter|filters) need_value $# "String"
        case "$2" in user_email=\"?*\") owner=${2#user_email=\"}; owner=${owner%\"} ;; *) not_modelled "print chromeprofiles filter $2" ;; esac
        case "$owner" in *\"*|*\\*|*\**|*[[:space:]]*) not_modelled "print chromeprofiles filter $2" ;; esac
        shift 2 ;;
      fields) need_value $# "ChromeProfileFieldNameList"; [ -n "$2" ] || empty_arg "ChromeProfileFieldNameList"
        for field in $(printf '%s' "$2" | tr ',' ' '); do
          case "$field" in
            affiliationstate|annotatedlocation|annotateduser|attestationcredential|browserchannel|browserversion|deviceinfo|\
            displayname|extensioncount|firstenrollmenttime|identityprovider|lastactivitytime|lastpolicyfetchtime|\
            lastpolicysynctime|laststatusreporttime|name|osplatformtype|osplatformversion|osversion|policycount|profileid|\
            profilepermanentid|reportingdata|useremail|userid) ;;
            *) invalid_choice "$field" "affiliationstate|annotatedlocation|annotateduser|attestationcredential|browserchannel|browserversion|deviceinfo|displayname|extensioncount|firstenrollmenttime|identityprovider|lastactivitytime|lastpolicyfetchtime|lastpolicysynctime|laststatusreporttime|name|osplatformtype|osplatformversion|osversion|policycount|profileid|profilepermanentid|reportingdata|useremail|userid" ;;
          esac
        done
        shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print chromeprofiles with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print chromeprofiles without formatjson"
  [ -n "$owner" ] || not_modelled "print chromeprofiles without a user_email filter"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/noscope/chromemanagement" ]; then
    printf '\nERROR: There are no scopes authorized for the API(s): Chrome Management API\n' 1>&2; exit 15
  fi
  printf 'Getting all Chrome Profiles that match query (user_email="%s")\n' "$owner" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/chromeprofiles" ]; then
    printf '\nERROR: Chrome Profile: user_email="%s", Print Failed: Request had insufficient authentication scopes.\n' "$owner" 1>&2
    exit 50
  fi
  echo "name,profileId,JSON"
  while IFS= read -r record; do
    [ "$(json_text userEmail "$record")" = "$owner" ] || continue
    gam_row "$(json_text name "$record")" "$(json_text profileId "$record")" "$record"
  done < "$GAM_MOCK_FIXTURES/chrome_profiles.json"
  exit 0
fi

# `gam print mobile query email:<address> fields <MobileFieldNameList> formatjson` -> GAM's CSV, `resourceId` and a `JSON`
# column per device (doPrintMobileDevices, gam/__init__.py:34750-34891 at 7.48.30; the compromised-account check): the
# devices in mock_gam/mobile_devices.json with an owner the address starts, as the API's `email:` search matches a
# prefix (carol@example.com.au's phone answers carol@example.com), none the titles alone (exit 0). Only that
# query (_validateDeviceQuery: a field, a colon, a value, no `?`, else a usage error) and the grammar's field names;
# formatjson needs `resourceid` among them (its row is written from it). GAM_MOCK_STATE/denied/mobile is the API's
# refusal: ClientAPIAccessDeniedExit, the error then "Reauthentication is needed", API_ACCESS_DENIED_RC 12. Not modelled:
# Google's search beyond an owner's prefix.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "mobile" ] && [ $# -eq 2 ]; then
  # Bare (a named report, plan F7a): every device, one column per field; `email` (and name) its first item joined
  # (listLimit 1: `delimiter.join(mobile[attrib][0:listLimit])`), sort titles resourceId,deviceId,serialNumber,name,email,
  # status first; none the titles alone, exit 0 (doPrintMobileDevices never sets 60). denied/mobile as below.
  printf 'Getting all Mobile Devices\n' 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/mobile" ]; then
    printf '\nERROR: Not Authorized to access this resource/api\n\nERROR: Reauthentication is needed, please run\n\ngam oauth create\n' 1>&2
    exit 12
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/no_mobile" ]; then echo "resourceId"; exit 0; fi
  echo "resourceId,email,status,deviceCompromisedStatus,firstSync,lastSync,model,os,type"
  while IFS= read -r record; do
    owner0=$(printf '%s' "$record" | sed -n 's/.*"email": \["\([^"]*\)".*/\1/p')
    gam_row "$(json_text resourceId "$record")" "$owner0" "$(json_opt status "$record")" \
      "$(json_opt deviceCompromisedStatus "$record")" "$(json_opt firstSync "$record")" "$(json_opt lastSync "$record")" \
      "$(json_opt model "$record")" "$(json_opt os "$record")" "$(json_opt type "$record")"
  done < "$GAM_MOCK_FIXTURES/mobile_devices.json"
  exit 0
fi
if [ "${1:-}" = "print" ] && [ "${2:-}" = "mobile" ]; then
  shift 2; fj=""; owner=""; fields=""; limit=1
  while [ $# -gt 0 ]; do
    case "$1" in
      listlimit) need_value $# "Number"; limit=$2; shift 2 ;;
      query) need_value $# "QueryMobile"
        case "$2" in *\?*|:*|*:) usage_error "Invalid Mobile Device query: $2" ;; email:?*) owner=${2#email:} ;;
          *:*) not_modelled "print mobile query $2" ;; *) usage_error "Invalid Mobile Device query: $2" ;; esac
        shift 2 ;;
      fields) need_value $# "MobileFieldNameList"; [ -n "$2" ] || empty_arg "MobileFieldNameList"; fields="$2"
        for field in $(printf '%s' "$2" | tr ',' ' '); do
          case "$field" in
            adbstatus|applications|basebandversion|bootloaderversion|brand|buildnumber|defaultlanguage|developeroptionsstatus|\
            devicecompromisedstatus|deviceid|devicepasswordstatus|email|encryptionstatus|firstsync|hardware|hardwareid|imei|\
            kernelversion|lastsync|managedaccountisonownerprofile|manufacturer|meid|model|name|networkoperator|os|\
            otheraccountsinfo|privilege|releaseversion|resourceid|securitypatchlevel|serialnumber|status|supportsworkprofile|\
            type|unknownsourcesstatus|useragent|wifimacaddress) ;;
            *) invalid_choice "$field" "MobileFieldName" ;;
          esac
        done
        shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print mobile with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print mobile without formatjson"
  [ -n "$owner" ] || not_modelled "print mobile without an email: query"
  case ",$fields," in *,resourceid,*) ;; *) not_modelled "print mobile formatjson without resourceid (GAM's row needs it)" ;; esac
  printf 'Getting all Mobile Devices that match query (email:%s)\n' "$owner" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/mobile" ]; then
    printf '\nERROR: Not Authorized to access this resource/api\n\nERROR: Reauthentication is needed, please run\n\ngam oauth create\n' 1>&2
    exit 12
  fi
  echo "resourceId,JSON"
  while IFS= read -r record; do
    # GAM's listLimit defaults to 1 and cleanJSON cuts every list to it, so a shared device shows only its first owner.
    shown=$record
    [ "$limit" = 0 ] || shown=$(printf '%s' "$record" | sed -E 's/("email": \["[^"]*")(, "[^"]*")*\]/\1]/')
    case "$record" in *"\"$owner"*) gam_row "$(json_text resourceId "$record")" "$shown" ;; esac   # a prefix, as the API's
  done < "$GAM_MOCK_FIXTURES/mobile_devices.json"
  exit 0
fi

# `gam block|delete deviceuser devices/<id>/deviceUsers/<id>` (doBlockCIDeviceUser, doDeleteCIDeviceUser:
# _performCIDeviceUserAction, gam/__init__.py:32740-32790 at 7.48.30; the compromised-account plan's computer step): one
# device user by its name, which GAM takes without `doit` (getCIDeviceUserEntity, DEVICE_USERNAME_PATTERN); a name not of
# that form is invalidArgumentExit, exit 2. The service first, as `print devices` and before any argument (denied 12, a dead
# key 12, noscope 73: buildGAPICIDeviceServiceObject before getString in getCIDeviceUserEntity). A device user in
# mock_gam/ci_devices.json: "Device User: <name>, Blocked" (or "Deleted"), then the operation GAM shows, done; kept in
# GAM_MOCK_STATE/deviceusers, so `print devices` shows it blocked, or the person gone from it. One deleted already, or not
# in the fixture: the API's notFound, entityUnknownWarning, "Device User: <name>, Does not exist", exit 56.
# GAM_MOCK_STATE/refused/deviceusers: the API's failedPrecondition, entityActionFailedWarning, exit 50 (Google's words
# approximate). Not modelled: `doit`, a `query:`, the other actions (approve, wipe, cancelwipe), an operation not done at once.
if { [ "${1:-}" = "block" ] || [ "${1:-}" = "delete" ]; } && [ "${2:-}" = "deviceuser" ]; then
  verb=$1
  denied='ERROR: API access Denied\nPlease make sure the Service Account Client ID: 1 is authorized for the appropriate API or scopes: Cloud Identity API - Devices\n\nRun: gam user admin@example.com update serviceaccount\n'
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/devices" ]; then printf "\n$denied" 1>&2; exit 12; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/badkey/devices" ]; then
    printf "\nERROR: Authentication Token Error - invalid_grant: Invalid JWT Signature\n\n$denied" 1>&2; exit 12
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/noscope/devices" ]; then
    printf 'User: admin@example.com, Cloud Identity API - Devices Service/App not enabled\n' 1>&2; exit 73
  fi
  # buildGAPICIDeviceServiceObject: `if not ci: sys.exit(GM.Globals[GM.SYSEXITRC])`, and handleOAuthTokenError drops a REFRESH_PERM_ERRORS refusal without a word or a code: exit 0, nothing printed.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/devices" ]; then exit 0; fi
  [ $# -ge 3 ] || missing_arg "DeviceUserEntity"
  [ $# -eq 3 ] || not_modelled "$verb deviceuser with $4"
  name=$3
  case "$name" in [Qq][Uu][Ee][Rr][Yy]:*|id|name) not_modelled "$verb deviceuser $name" ;; esac
  printf '%s' "$name" | grep -Eq '^(devices/.+)/(deviceUsers/.+)$' || invalid_arg "Expected <devices/<String>/deviceUsers/<String>>"
  sfile="${GAM_MOCK_STATE:-/nonexistent}/deviceusers/$(printf '%s' "$name" | tr '/' '_')"
  if ! grep -qF "\"name\": \"$name\"" "$GAM_MOCK_FIXTURES/ci_devices.json" || [ "$(cat "$sfile" 2>/dev/null)" = DELETED ]; then
    does_not_exist "Device User" "$name"
  fi
  case "$verb" in block) done_word=Blocked; failed_word="Block Failed" ;; *) done_word=Deleted; failed_word="Delete Failed" ;; esac
  # Google's operation not done yet: entityActionPerformedMessage, Msg.ACTION_IN_PROGRESS, exit 0 (_performCIDeviceUserAction). It isn't done, whatever the word before it says.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/queued/deviceusers" ]; then
    printf 'Device User: %s, %s, Action %s in progress\n  done: False\n' "$name" "$done_word" "$verb"
    exit 0
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/refused/deviceusers" ]; then
    printf 'Device User: %s, %s: Precondition check failed.\n' "$name" "$failed_word" 1>&2; exit 50
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ]; then
    mkdir -p "$GAM_MOCK_STATE/deviceusers"
    case "$verb" in block) echo BLOCKED > "$sfile" ;; *) echo DELETED > "$sfile" ;; esac
  fi
  printf 'Device User: %s, %s\n  done: True\n' "$name" "$done_word"
  exit 0
fi

# `gam print devices query email:<address> fields <DeviceFieldNameList> userfields <DeviceUserFieldNameList> formatjson` ->
# GAM's CSV, `name` and a `JSON` column per device (doPrintCIDevices, gam/__init__.py:32609-32780 at 7.48.30; the compromised-
# account check's computers): the devices in mock_gam/ci_devices.json with a user the address starts, as Google's `email:`
# device search matches a prefix (carol@example.com.au's PC answers carol@example.com), each with its users (GAM's default
# lists them and attaches each to its device); none is the titles alone (exit 0). The service account impersonates the
# admin, and GAM builds that before it reads an argument, checking its own scope list before it asks Google:
# GAM_MOCK_STATE/denied/devices is a service account scope list without the API (getSvcAcctCredentials:
# SvcAcctAPIAccessDeniedExit, API_ACCESS_DENIED_RC 12), which wins over GAM_MOCK_STATE/noscope/devices, the scope not
# delegated (handleOAuthTokenError with softErrors: userServiceNotEnabledWarning for the admin, SERVICE_NOT_APPLICABLE_RC
# 73); GAM_MOCK_STATE/badkey/devices a dead key (an invalid_grant handleOAuthTokenError doesn't know: "Authentication Token
# Error", then APIAccessDeniedExit, 12). Then only that query (_validateDeviceQuery: a field, a colon, a value, no `?`,
# else GAM's usage error) and the grammar's field names (getFieldsList: an invalid choice, GAM's list sorted); the app's
# own fields only, as the fixture holds them (GAM fetches only the fields named). Not modelled: Google's search beyond a
# user's prefix, the views (company, personal), and the other options.
if [ "${1:-}" = "print" ] && [ "${2:-}" = "devices" ]; then
  # The same silent exit as block and delete: the service is built before anything is read or printed, even the header a real none prints.
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/devices" ]; then exit 0; fi
  denied='ERROR: API access Denied\nPlease make sure the Service Account Client ID: 1 is authorized for the appropriate API or scopes: Cloud Identity API - Devices\n\nRun: gam user admin@example.com update serviceaccount\n'
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/denied/devices" ]; then printf "\n$denied" 1>&2; exit 12; fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/badkey/devices" ]; then
    printf "\nERROR: Authentication Token Error - invalid_grant: Invalid JWT Signature\n\n$denied" 1>&2; exit 12
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/noscope/devices" ]; then
    printf 'User: admin@example.com, Cloud Identity API - Devices Service/App not enabled\n' 1>&2; exit 73
  fi
  shift 2; fj=""; owner=""; dwant=" "; uwant=" "
  while [ $# -gt 0 ]; do
    word=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '_')
    case "$word" in
      query) need_value $# "QueryDevice"
        bad="Invalid Device query \"$2\"; it must be if the form \"field:value\" and must not contain a \"?\""
        case "$2" in *\?*|:*|*:) usage_error "$bad" ;; email:?*) owner=${2#email:} ;;
          *:*) not_modelled "print devices query $2" ;; *) usage_error "$bad" ;; esac
        shift 2 ;;
      fields) need_value $# "DeviceFieldNameList"; [ -n "$2" ] || empty_arg "DeviceFieldNameList"
        for field in $(printf '%s' "$2" | tr ',' ' '); do
          case "$field" in
            androidspecificattributes|assettag|basebandversion|bootloaderversion|brand|buildnumber|compromisedstate|createtime|\
            deviceid|devicetype|enableddeveloperoptions|enabledusbdebugging|encryptionstate|endpointverificationspecificattributes|\
            hostname|imei|kernelversion|lastsynctime|managementstate|manufacturer|meid|model|name|networkoperator|osversion|\
            otheraccounts|ownertype|releaseversion|securitypatchtime|serialnumber|unifieddeviceid|wifimacaddresses) dwant="$dwant$field " ;;
            *) invalid_choice "$field" "androidspecificattributes|assettag|basebandversion|bootloaderversion|brand|buildnumber|compromisedstate|createtime|deviceid|devicetype|enableddeveloperoptions|enabledusbdebugging|encryptionstate|endpointverificationspecificattributes|hostname|imei|kernelversion|lastsynctime|managementstate|manufacturer|meid|model|name|networkoperator|osversion|otheraccounts|ownertype|releaseversion|securitypatchtime|serialnumber|unifieddeviceid|wifimacaddresses" ;;
          esac
        done
        shift 2 ;;
      userfields) need_value $# "DeviceUserFieldNameList"; [ -n "$2" ] || empty_arg "DeviceUserFieldNameList"
        for field in $(printf '%s' "$2" | tr ',' ' '); do
          case "$field" in
            compromisedstate|createtime|firstsynctime|languagecode|lastsynctime|managementstate|name|passwordstate|useragent|useremail) uwant="$uwant$field " ;;
            *) invalid_choice "$field" "compromisedstate|createtime|firstsynctime|languagecode|lastsynctime|managementstate|name|passwordstate|useragent|useremail" ;;
          esac
        done
        shift 2 ;;
      formatjson) fj=1; shift ;;
      *) not_modelled "print devices with $1" ;;
    esac
  done
  [ -n "$fj" ] || not_modelled "print devices without formatjson"
  [ -n "$owner" ] || not_modelled "print devices without an email: query"
  for f in devicetype model manufacturer osversion hostname serialnumber ownertype managementstate compromisedstate createtime lastsynctime; do
    case "$dwant" in *" $f "*) ;; *) not_modelled "print devices without field $f (the fixture holds it; GAM fetches only the fields named)" ;; esac
  done
  for f in name useremail createtime firstsynctime lastsynctime managementstate; do
    case "$uwant" in *" $f "*) ;; *) not_modelled "print devices without user field $f (the fixture holds it; GAM fetches only the fields named)" ;; esac
  done
  printf 'Getting all Devices that match query (email:%s), may take some time on a large Google Workspace Account...\n' "$owner" 1>&2
  n=$(grep -c "\"userEmail\": \"$owner" "$GAM_MOCK_FIXTURES/ci_devices.json" || true)
  printf 'Got %s Devices...\n' "$n" 1>&2
  printf 'Getting all Device Users that match query (email:%s), may take some time on a large Google Workspace Account...\n' "$owner" 1>&2
  printf 'Got %s Device Users...\n' "$n" 1>&2
  echo "name,JSON"
  while IFS= read -r record; do
    case "$record" in *"\"userEmail\": \"$owner"*) ;; *) continue ;; esac   # a prefix, as the API's
    # A device user `block deviceuser` blocked shows BLOCKED; one `delete deviceuser` deleted is gone (GAM_MOCK_STATE/deviceusers).
    for user in $(printf '%s' "$record" | grep -o '"name": "devices/[^"]*/deviceUsers/[^"]*"' | sed 's/^"name": "//; s/"$//'); do
      sfile="${GAM_MOCK_STATE:-/nonexistent}/deviceusers/$(printf '%s' "$user" | tr '/' '_')"
      [ -f "$sfile" ] || continue
      case "$(cat "$sfile")" in
        BLOCKED) record=$(printf '%s' "$record" | sed "s#\"managementState\": \"[A-Z_]*\", \"name\": \"$user\"#\"managementState\": \"BLOCKED\", \"name\": \"$user\"#") ;;
        DELETED) case "$record" in *"\"name\": \"$user\", \"userEmail\": \"$owner"*) record="" ;; esac ;;   # the person gone from it
      esac
    done
    [ -n "$record" ] && gam_row "$(json_text name "$record")" "$record"
  done < "$GAM_MOCK_FIXTURES/ci_devices.json"
  exit 0
fi

# `gam calendars <list> transfer ownership <user>` (doCalendarsTransferOwnership, :55992-56014; GamUpdate 7.46.04;
# the grammar's 1690 lacks `ownership`, which getChoice requires: anything else is an invalid choice). Each calendar
# in the comma list in turn, "(i/n)" after each line when there's more than one: validateCalendar gets it with the
# admin's own access first, so one the admin can't see (here: one the fixtures don't hold) fails "Not Found" before
# any transfer; then transferOwnership as the admin: "Calendar: <id>, Ownership Transferred to: <user>" on stdout.
# A failure leaves the rest done, ACTION_FAILED_RC (50) at the end. (The new owner's refusal wording is
# approximate: the API's reason.)
if [ "${1:-}" = "calendars" ] && [ "${3:-}" = "transfer" ]; then
  [ $# -ge 4 ] || missing_arg "ownership"
  [ "$4" = "ownership" ] || invalid_choice "$4" "ownership"
  [ $# -ge 5 ] || missing_arg "EmailAddress"
  [ $# -eq 5 ] || invalid_arg "$6"
  to=$(lower "$5"); failed=""
  set -f; ids=$(printf '%s' "$2" | tr ',' ' '); set +f
  n=$(printf '%s\n' $ids | grep -c . || true); i=0
  for id in $ids; do
    i=$((i + 1)); of=""; [ "$n" -gt 1 ] && of=" ($i/$n)"
    owner=$(calendar_owner "$id")
    # validateCalendar reads a `.calendar.google.com` ID as the admin, so one not shared with them isn't found, whoever owns it.
    grep -qixF "$id" "$GAM_MOCK_FIXTURES/calendars_shared_with_admin.txt" || owner=""
    if [ -z "$owner" ]; then
      printf 'Calendar: %s, Transfer Ownership Failed: Not Found%s\n' "$id" "$of" 1>&2; failed=1; continue
    fi
    if ! known_user "$to"; then
      printf 'Calendar: %s, Transfer Ownership to: %s, Transfer Ownership Failed: Invalid Value%s\n' "$id" "$to" "$of" 1>&2
      failed=1; continue
    fi
    if [ -n "${GAM_MOCK_STATE:-}" ]; then
      mkdir -p "$GAM_MOCK_STATE/calendar_owner"; printf '%s' "$to" > "$GAM_MOCK_STATE/calendar_owner/$(lower "$id")"
    fi
    printf 'Calendar: %s, Ownership Transferred to: %s%s\n' "$id" "$to" "$of"
  done
  [ -z "$failed" ] || exit 50
  exit 0
fi

# `gam user <u> print filters labelidsonly formatjson` (printShowFilters, :77655-77712) -> CSV, each filter's
# flattened columns (in GAM's sort order) then its JSON. `user_filters/<u>.csv` is that output as GAM would print it;
# with GAM_MOCK_STATE, a filter `delete filters` removed is left out (the header stays the fixture's, where GAM keeps
# only the columns of rows written: the app reads the JSON). None: GAM's titles alone, `User,id`. As the person:
# "Getting Filters for <u>" first; Gmail off is userGmailServiceNotEnabledWarning, exit 73, then the titles.
deleted_filter() { [ -n "${GAM_MOCK_STATE:-}" ] && grep -qxF "$2" "$GAM_MOCK_STATE/filters_deleted/$1" 2>/dev/null; }
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "filters" ]; then
  user=$(lower "$2"); shift 4
  [ "$*" = "labelidsonly formatjson" ] || not_modelled "print filters with $*"
  need_user "$user" Print
  printf 'Getting Filters for %s\n' "$user" 1>&2
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; printf 'User,id\n'; exit 73
  fi
  file="$GAM_MOCK_FIXTURES/user_filters/$user.csv"; rows=""
  if [ -f "$file" ]; then
    while IFS= read -r row; do
      id=$(printf '%s' "$row" | cut -d, -f2)
      deleted_filter "$user" "$id" || rows="$rows$row
"
    done <<EOF_ROWS
$(tail -n +2 "$file")
EOF_ROWS
  fi
  if [ -n "$rows" ]; then head -n 1 "$file"; printf '%s' "$rows"; else printf 'User,id\n'; fi
  exit 0
fi

# `gam user <u> delete filters <FilterIDEntity>` (deleteFilters, :77581-77604): "User: <u>, Delete <n> Filter(s)",
# then each in turn, indented, "User: <u>, Filter: <id>, Deleted (j/n)"; one Gmail doesn't have fails "Delete Failed:
# Not Found" (the API's words, approximate) and the rest are still deleted, exit 50 at the end. An empty list is
# NO_ENTITIES_FOUND_RC (60) after the count line; Gmail off, the count line, then the indented warning, exit 73.
# Not modelled, so never answered more kindly than GAM: whitespace (Python's split takes more than sh's, and getChoice
# strips it first) or anything but ASCII letters, digits, `_`, `-` and commas; and a list selector word (file, csv,
# csvfile, csvkmd, csvsubkey, csvdata, ignoring case, `_` and `-`), which GAM reads a file from (getEntityList).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "delete" ] && [ "${4:-}" = "filters" ]; then
  user=$(lower "$2")
  [ $# -ge 5 ] || missing_arg "FilterIDEntity"
  [ $# -eq 5 ] || invalid_arg "$6"
  case "$5" in *[!A-Za-z0-9_,-]*) not_modelled "a filter ID list like $5" ;; esac
  case "$(lower "$5" | tr -d '_-')" in csvkmd|csvsubkey|csv|csvfile|file|csvdata) not_modelled "delete filters from $5" ;; esac
  need_user "$user" Delete
  set -f; ids=$(printf '%s' "$5" | tr ',' ' '); set +f
  n=$(printf '%s\n' $ids | grep -c . || true); i=0; failed=""
  if [ "$n" -eq 1 ]; then noun=Filter; else noun=Filters; fi
  printf 'User: %s, Delete %s %s\n' "$user" "$n" "$noun"
  [ "$n" -gt 0 ] || exit 60
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf '  User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; exit 73
  fi
  for id in $ids; do
    i=$((i + 1)); of=""; [ "$n" -gt 1 ] && of=" ($i/$n)"
    if deleted_filter "$user" "$id" || ! grep -q "^[^,]*,$id," "$GAM_MOCK_FIXTURES/user_filters/$user.csv" 2>/dev/null; then
      printf '  User: %s, Filter: %s, Delete Failed: Not Found%s\n' "$user" "$id" "$of" 1>&2; failed=1; continue
    fi
    if [ -n "${GAM_MOCK_STATE:-}" ]; then mkdir -p "$GAM_MOCK_STATE/filters_deleted"; printf '%s\n' "$id" >> "$GAM_MOCK_STATE/filters_deleted/$user"; fi
    printf '  User: %s, Filter: %s, Deleted%s\n' "$user" "$id" "$of"
  done
  [ -z "$failed" ] || exit 50
  exit 0
fi

# `gam user <u> print vaultholds|holds` (printShowUserVaultHolds, :45612-45690) -> CSV, no formatjson: every
# open matter's holds that name the person or an org unit above them, `User,matterId,matterName,holdId,name,
# orgUnitId,orgUnitPath` (its titles in their given order: `sortall` re-inserts each as given), the header alone
# for none. `vault_holds.csv` holds the rows. GAM acts as the admin throughout: it lists the open matters and their
# holds first, so a Vault refusal fails before anything prints, entityActionFailedWarning "Vault Hold Print Failed:
# <reason>", ACTION_FAILED_RC (50), modelled by `$GAM_MOCK_STATE/novault` (the reason is the API's; a token
# whose file names no Vault scope exits 15 earlier); then it reads each person's org units with the Directory, and
# one who isn't a user ends it: the command echo, "ERROR: User: <u>, Does not exist", ENTITY_DOES_NOT_EXIST_RC
# (getAllParentOrgUnitsForUser -> entityDoesNotExistExit, :1762-1768, :800-805).
if [ "${1:-}" = "user" ] && [ "${3:-}" = "print" ] && { [ "${4:-}" = "vaultholds" ] || [ "${4:-}" = "holds" ]; }; then
  user=$(lower "$2"); shift 4
  if [ $# -gt 0 ]; then
    case "$1" in todrive) not_modelled "print vaultholds todrive" ;; *) invalid_arg "$1" ;; esac
  fi
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/novault" ]; then
    echo "Vault Hold Print Failed: Request had insufficient authentication scopes." 1>&2; exit 50
  fi
  if ! known_user "$user"; then
    printf 'Command: gam %s\n\nERROR: User: %s, Does not exist\n' "$ARGS" "$user" 1>&2; exit 56
  fi
  echo "User,matterId,matterName,holdId,name,orgUnitId,orgUnitPath"
  grep -i "^$user," "$GAM_MOCK_FIXTURES/vault_holds.csv" || true
  exit 0
fi

# `gam user <email> imap|imap4 <Boolean> [noautoexpunge] [expungebehavior archive|deleteforever|trash]
#  [maxfoldersize 0|1000|2000|5000|10000]` (8385) / `pop|pop3 <Boolean> [for allmail|newmail|mailfromnowon|fromnowon]
#  [action keep|leaveininbox|archive|delete|trash|markread]` (8391). GAM's setImap and setPop (7.48.26): the options
# first, then per user a token (not_a_user, "Set Failed") and one Gmail settings call, Gmail off its
# userGmailServiceNotEnabledWarning (exit 73); printed as _showImap and _showPop print the settings Gmail returns.
if [ "${1:-}" = "user" ] && case "${3:-}" in imap|imap4|pop|pop3) true ;; *) false ;; esac; then
  user=$2; setting=$3
  [ $# -ge 4 ] || missing_arg "true|false"
  boolean=$(printf '%s' "$4" | tr '[:upper:]' '[:lower:]')
  case "$boolean" in
    true|on|yes|enabled|1) enabled=True ;;
    false|off|no|disabled|0) enabled=False ;;
    *) invalid_choice "$boolean" "true|false" ;;
  esac
  # _popDefaults: `disabled` when off; `for` overwrites it, so `pop off for allmail` turns POP on, as in GAM.
  expunge=True; behavior=archive; size=0; disposition=leaveInInbox
  if [ "$enabled" = True ]; then window=allMail; else window=disabled; fi
  case "$setting" in imap*) kind=imap ;; *) kind=pop ;; esac
  shift 4
  while [ $# -gt 0 ]; do
    # Exact patterns: a glob here would let `x:noautoexpunge` through.
    case "$kind:$1" in
      imap:noautoexpunge) expunge=False; shift ;;
      imap:expungebehavior)
        [ $# -ge 2 ] || missing_arg "archive|deleteforever|trash"
        case "$2" in archive|trash) behavior=$2 ;; deleteforever) behavior=deleteForever ;;
          *) invalid_choice "$2" "archive|deleteforever|trash" ;; esac
        shift 2 ;;
      imap:maxfoldersize)
        [ $# -ge 2 ] || missing_arg "0|1000|2000|5000|10000"
        case "$2" in 0|1000|2000|5000|10000) size=$2 ;; *) invalid_choice "$2" "0|1000|2000|5000|10000" ;; esac
        shift 2 ;;
      pop:for)
        [ $# -ge 2 ] || missing_arg "allmail|fromnowon|mailfromnowon|newmail"
        case "$2" in allmail) window=allMail ;; fromnowon|mailfromnowon|newmail) window=fromNowOn ;;
          *) invalid_choice "$2" "allmail|fromnowon|mailfromnowon|newmail" ;; esac
        shift 2 ;;
      pop:action)
        [ $# -ge 2 ] || missing_arg "archive|delete|keep|leaveininbox|markread|trash"
        case "$2" in archive) disposition=archive ;; delete|trash) disposition=trash ;; keep|leaveininbox) disposition=leaveInInbox ;;
          markread) disposition=markRead ;; *) invalid_choice "$2" "archive|delete|keep|leaveininbox|markread|trash" ;; esac
        shift 2 ;;
      pop:confirm) shift ;;
      *) invalid_arg "$1" ;;
    esac
  done
  known_user "$user" || not_a_user "$user" Set
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; exit 73
  fi
  case "$kind" in
    imap) echo "User: $user, IMAP Enabled: $enabled, autoExpunge: $expunge, expungeBehavior: $behavior, maxFolderSize: $size" ;;
    *) if [ "$window" != disabled ]; then echo "User: $user, POP Enabled: True, For: $window, Action: $disposition"
       else echo "User: $user, POP Enabled: False"; fi ;;
  esac
  exit 0
fi

# `all users print forward [enabledonly]` and `all users print delegates [shownames]` (printShowForward, printShowDelegates, read
# from the vendored 7.52.03 build): Reports' domain-wide mail review. Every active user (isSuspended=False), one at a time:
#   - a refused token GAM drops without a word (buildGAPIServiceObject, then `if not gmail: continue`): nothing for that user,
#     not even its "Getting" line ($GAM_MOCK_STATE/quiet/<u>);
#   - else "Getting Forward Enabled for <u> (i/N)" or "Getting all Delegates for <u> (i/N)" on stderr (printGetting…ForWhom,
#     the count only past one user), then Gmail off is "User: <u>, Gmail Service/App not enabled (i/N)" after it
#     (userGmailServiceNotEnabledWarning, $GAM_MOCK_STATE/nogmail/<u>), the last code set standing;
#   - the CSV once every user is read: forward's `User,forwardEnabled,forwardTo,disposition` (enabledonly: only those on),
#     delegates' `User,delegateAddress,delegationStatus`, `User,delegateName,…` with shownames (a delegate the Directory
#     can't name keeps its address, _getDelegateName). The header line even with no row.
if [ "${1:-}" = "all" ] && [ "${2:-}" = "users" ] && [ "${3:-}" = "print" ] \
   && { [ "${4:-}" = "forward" ] || [ "${4:-}" = "delegates" ]; }; then
  what=$4; shift 4; enabledonly=""; shownames=""
  while [ $# -gt 0 ]; do
    case "$what:$(lower "$1")" in
      forward:enabledonly) enabledonly=1; shift ;;
      delegates:shownames) shownames=1; shift ;;
      *) not_modelled "all users print $what with $1" ;;
    esac
  done
  users=$(grep -vF '"suspended": true' "$GAM_MOCK_FIXTURES/print_users.json" \
    | sed -n 's/.*"primaryEmail": "\([^"]*\)".*/\1/p' | LC_ALL=C sort)
  count=$(printf '%s\n' "$users" | grep -c . || true)
  printf 'Getting all Users that match query (isSuspended=False isGuest=False), may take some time on a large Google Workspace Account...\n' 1>&2
  got_users "$count"
  rows=""; rc=0; i=0
  for user in $users; do
    i=$((i + 1))
    if [ "$count" -gt 1 ]; then n=" ($i/$count)"; else n=""; fi
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/quiet/$user" ]; then continue; fi
    if [ "$what" = forward ]; then
      printf 'Getting Forward Enabled for %s%s\n' "$user" "$n" 1>&2
    else
      printf 'Getting all Delegates for %s%s\n' "$user" "$n" 1>&2
    fi
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
      printf 'User: %s, Gmail Service/App not enabled%s\n' "$user" "$n" 1>&2
      rc=73; continue
    fi
    if [ "$what" = forward ]; then
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -f "$GAM_MOCK_STATE/forward/$user" ]; then
        row="$user,$(cat "$GAM_MOCK_STATE/forward/$user")"
      else
        case "$user" in
          carol@example.com) row="$user,True,carol.home@example.org,leaveInInbox" ;;
          *) row="$user,False,," ;;
        esac
      fi
      case "$row" in "$user,True,"*) ;; *) [ -n "$enabledonly" ] && continue ;; esac
      rows="$rows$row
"
    else
      for d in $(delegates_of "$user"); do
        if [ -n "$shownames" ]; then
          name=$(sed -n "s/.*\"primaryEmail\": \"$d\", \"name\": {\"givenName\": \"\([^\"]*\)\", \"familyName\": \"\([^\"]*\)\".*/\1 \2/p" \
            "$GAM_MOCK_FIXTURES/print_users.json")
          rows="$rows$user,${name:-$d},$d,accepted
"
        else
          rows="$rows$user,$d,accepted
"
        fi
      done
    fi
  done
  if [ "$what" = forward ]; then
    echo "User,forwardEnabled,forwardTo,disposition"
  elif [ -n "$shownames" ]; then
    echo "User,delegateName,delegateAddress,delegationStatus"
  else
    echo "User,delegateAddress,delegationStatus"
  fi
  printf '%s' "$rows"
  exit "$rc"
fi

# `all users print messages query "rfc822msgid:<id> in:spam" includespamtrash headers message-id showlabels`: the Phishing
# screen's read of the copies Gmail filed to Spam (GamCommands.findSpamCopies, SpamCopies), strict, as GAM 7.48.30's
# printShowMessagesThreads runs it over every active user (isSuspended=False, by address), from mock_gam/messages.csv and
# each message's mock_gam/message_headers/<id>. With GAM_MOCK_STATE, nogmail/<user> is Gmail off, deleted/<id> gone and
# trashed/<id> in Trash with its SPAM label kept beside TRASH (whether Gmail's messages.trash drops SPAM isn't known here,
# so the app has to skip a copy in Trash by that label either way). Labels are the fixture's system labels, never a user
# label whose name holds a space (GAM joins names with one; the reader's own tests carry that case). As GAM does:
#   - every argument read first (getArgument: lowercased, `_` dropped), `query` needing a value; only this one form;
#   - the users listed ("Got <n> Users..."), then each in order, numbered (i/n) past one: showlabels reads the labels
#     first, so Gmail off is userGmailServiceNotEnabledWarning (73) before that user's "Getting all Messages…" line; the
#     list, Spam and Trash included (includeSpamTrash), of that Message-ID in Spam; none sets NO_ENTITIES_FOUND_RC (60);
#   - the CSV once every user is read (CSVPrintFile): User,threadId,id, the Message-ID header under its SMTP_HEADERS_MAP
#     name, LabelsCount,Labels; the header line even with no row; the last code set stands (setSysExitRC).
if [ "${1:-}" = "all" ] && [ "${2:-}" = "users" ] && [ "${3:-}" = "print" ] && [ "${4:-}" = "messages" ]; then
  shift 4
  query=""; queries=0; spamtrash=""; header=""; labels=""
  while [ $# -gt 0 ]; do
    word=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '_')
    case "$word" in
      query)
        [ $# -ge 2 ] || missing_arg "Query"
        [ -n "$2" ] || empty_arg "Query"
        queries=$((queries + 1)); query=$2; shift 2 ;;
      includespamtrash) spamtrash=1; shift ;;
      headers)
        [ $# -ge 2 ] || missing_arg "String"
        [ "$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')" = message-id ] || not_modelled "all users print messages with headers $2"
        header=1; shift 2 ;;
      showlabels) labels=1; shift ;;
      *) not_modelled "all users print messages with $1" ;;
    esac
  done
  { [ "$queries" -eq 1 ] && [ -n "$spamtrash" ] && [ -n "$header" ] && [ -n "$labels" ]; } \
    || not_modelled "all users print messages other than the read of copies in Spam"
  case "$query" in
    "rfc822msgid:"*" in:spam") msgid=${query#rfc822msgid:}; msgid=${msgid% in:spam} ;;
    *) not_modelled "a Gmail query other than rfc822msgid:<id> in:spam" ;;
  esac
  case "$msgid" in ''|*[[:space:]]*) not_modelled "a Gmail query other than rfc822msgid:<id> in:spam" ;; esac
  users=$(grep -vF '"suspended": true' "$GAM_MOCK_FIXTURES/print_users.json" \
    | sed -n 's/.*"primaryEmail": "\([^"]*\)".*/\1/p' | LC_ALL=C sort)
  count=$(printf '%s\n' "$users" | grep -c . || true)
  printf 'Getting all Users that match query (isSuspended=False isGuest=False), may take some time on a large Google Workspace Account...\n' 1>&2
  got_users "$count"
  rows=""; rc=0; i=0
  for user in $users; do
    i=$((i + 1))
    if [ "$count" -gt 1 ]; then n=" ($i/$count)"; else n=""; fi
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
      printf 'User: %s, Gmail Service/App not enabled%s\n' "$user" "$n" 1>&2
      rc=73; continue
    fi
    printf 'Getting all Messages that match query ((%s)) for %s%s\n' "$query" "$user" "$n" 1>&2
    found=0
    while IFS=, read -r owner id message tags; do
      { [ "$owner" = "$user" ] && [ "$message" = "$msgid" ]; } || continue
      case " $tags " in *" SPAM "*) ;; *) continue ;; esac
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/deleted/$id" ]; then continue; fi
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/trashed/$id" ]; then tags="$tags TRASH"; fi
      data="$GAM_MOCK_FIXTURES/message_headers/$id"
      [ -f "$data" ] || not_modelled "message $id's headers"
      set -- $tags
      rows="$rows$(gam_row "$user" "$(sed -n 's/^Gmail-ThreadId: //p' "$data")" "$id" \
        "$(sed -n 's/^Message-ID: //p' "$data" | head -n 1)" "$#" "$tags")
"
      found=$((found + 1))
    done < "$GAM_MOCK_FIXTURES/messages.csv"
    if [ "$found" -eq 1 ]; then noun=Message; else noun=Messages; fi
    printf '\rGot %s %s that matched query ((%s)) for %s...\r\n' "$found" "$noun" "$query" "$user" 1>&2
    [ "$found" -gt 0 ] || rc=60
  done
  gam_row User threadId id Message-ID LabelsCount Labels
  printf '%s' "$rows"
  exit "$rc"
fi

# `<user> trash messages ids <MessageIDEntity>` (8197-8201; _processMessagesThreads with ids: nothing is listed, so Spam is no
# bar; no doit, no count check): the Phishing screen's trash of one mailbox's copies in Spam, by the IDs SpamCopies read. As
# GAM 7.48.30 does: a token for the user; getProfile, so Gmail off is userGmailServiceNotEnabledWarning (73); "User: <u>,
# Trash N Messages"; then Gmail's messages.trash on each ID, a batch request each: "  User: <u>, Message: <id>, Trashed
# (j/N)", or for an ID the mailbox doesn't have (messages.csv, not deleted) "  User: <u>, Message: <id>, Trash Failed: Does
# not exist (j/N)" on stderr (Gmail's notFound by _GMAIL_ERROR_REASON_TO_MESSAGE_MAP; entityActionFailedWarning, exit 50),
# the rest trashed. A copy already in Trash is trashed again without complaint (messages.trash as idempotent: assumed, not
# seen live). With GAM_MOCK_STATE a trashed message is $GAM_MOCK_STATE/trashed/<id>. Only a list of ASCII letters, digits,
# `-`, `_` and commas is modelled: GAM splits on whitespace too, and reads a file for a list selector. A word after the list
# that GAM takes there (doit, a count, csv…) isn't modelled, any other is GAM's invalid argument; and a suspended user's
# mailbox isn't, as for the trash by query: what GAM says for one is unknown.
if [ "${1:-}" = "user" ] && [ "${3:-}" = "trash" ] && [ "${4:-}" = "messages" ] && [ "${5:-}" = "ids" ]; then
  user=$2
  [ $# -ge 6 ] || missing_arg "MessageIDEntity"
  if [ $# -gt 6 ]; then
    case "$(printf '%s' "$7" | tr '[:upper:]' '[:lower:]' | tr -d '_')" in
      doit|quick|notquick|maxtotrash|maxtoprocess|maxmessagesperthread|query|querytime*|matchlabel|or|and|labelids|\
      labelmatchpattern|sendermatchpattern|ids|csv) not_modelled "trash messages ids with $7" ;;
      *) invalid_arg "$7" ;;
    esac
  fi
  case "$6" in *[!A-Za-z0-9_,-]*) not_modelled "a message ID list like $6" ;; esac
  case "$(printf '%s' "$6" | tr '[:upper:]' '[:lower:]' | tr -d '_-')" in csvkmd|csvsubkey|csv|csvfile|file|csvdata) not_modelled "trash messages ids from $6" ;; esac
  known_user "$user" || token_refused "$user" Trash
  ! grep -F "\"primaryEmail\": \"$user\"" "$GAM_MOCK_FIXTURES/print_users.json" | grep -qF '"suspended": true' \
    || not_modelled "trash messages as a suspended user"
  if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
    printf 'User: %s, Gmail Service/App not enabled\n' "$user" 1>&2; exit 73
  fi
  set -f; ids=$(printf '%s' "$6" | tr ',' ' '); set +f
  n=$(printf '%s\n' $ids | grep -c . || true); failed=""
  if [ "$n" -eq 0 ]; then printf 'User: %s, Messages: 0, Not Trashed: No Messages matched\n' "$user" 1>&2; exit 60; fi
  if [ "$n" -eq 1 ]; then noun=Message; else noun=Messages; fi
  printf 'User: %s, Trash %s %s\n' "$user" "$n" "$noun"
  j=0
  for id in $ids; do
    j=$((j + 1)); of=""; [ "$n" -gt 1 ] && of=" ($j/$n)"
    if grep -q "^$user,$id," "$GAM_MOCK_FIXTURES/messages.csv" \
       && ! { [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/deleted/$id" ]; }; then
      if [ -n "${GAM_MOCK_STATE:-}" ]; then mkdir -p "$GAM_MOCK_STATE/trashed"; : > "$GAM_MOCK_STATE/trashed/$id"; fi
      printf '  User: %s, Message: %s, Trashed%s\n' "$user" "$id" "$of"
    else
      printf '  User: %s, Message: %s, Trash Failed: Does not exist%s\n' "$user" "$id" "$of" 1>&2
      failed=1
    fi
  done
  [ -z "$failed" ] || exit 50
  exit 0
fi

# ---- One email out of every mailbox (docs/domains/phishing.md) --------------------------------------------------------
# `<UserTypeEntity> trash messages (query <QueryGmail>)+ [quick|notquick] [doit] [max_to_trash <Number>]` (8197-8201), as
# GAM 7.48.30's _processMessagesThreads runs it, for `all users` (every active user, by address: isSuspended=False) or
# `user <email>`. The mailboxes are mock_gam/messages.csv (`user,id,rfc822msgid,labels`, a message a line, made up); with
# GAM_MOCK_STATE a trashed message is $GAM_MOCK_STATE/trashed/<id>, and $GAM_MOCK_STATE/nogmail/<user> a person with
# Gmail off. Only the query the app sends, `rfc822msgid:<id> -in:sent`, is modelled; any other, and the grammar's other
# options, are refused as not modelled. As GAM does:
#   - every argument is read first, each keyword lowercased with `_` dropped (getArgument): `query` needs a value
#     (getString: missing or empty, Cmd.OB_QUERY), `max_to_trash` an integer x>=0 (getInteger), 0 being no limit; any
#     other word is an invalid argument; no query at all is "Missing argument: Expected <query|matchlabel|ids|labelids>";
#   - then per user: a token (token_refused, "User Trash Failed"); Gmail off, userGmailServiceNotEnabledWarning (73); the list
#     leaves Spam and Trash out (includeSpamTrash is False for trash) and, with `quick` (the default), asks Gmail for at
#     most max_to_trash, so only `notquick` sees more than the cap;
#   - none is "Messages: 0, Not Trashed: No Messages matched" (60); over the cap, "Count N exceeds maximum to Trash M"
#     (51); without doit, 'Use the "doit" argument to perform action' (51), each on stderr with (i/n) past one user;
#   - with doit, "Trash N Messages" and each message's "Trashed" on stdout;
#   - every user sets the exit code and the last one set stands (setSysExitRC): a domain's dry run is never 0;
#   - `all users … doit`, a domain-wide trash the app never sends, is refused as not modelled.
if { { [ "${1:-}" = "all" ] && [ "${2:-}" = "users" ]; } || [ "${1:-}" = "user" ]; } && [ "${3:-}" = "trash" ] \
   && [ "${4:-}" = "messages" ]; then
  entity=$1; target=${2:-}
  shift 4
  query=""; queries=0; quick=1; doit=""; max=1
  while [ $# -gt 0 ]; do
    word=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '_')
    case "$word" in
      query)
        [ $# -ge 2 ] || missing_arg "Query"
        [ -n "$2" ] || empty_arg "Query"
        queries=$((queries + 1)); query=$2; shift 2 ;;
      quick) quick=1; shift ;;
      notquick) quick=""; shift ;;
      doit) doit=1; shift ;;
      maxtotrash|maxtoprocess)
        [ $# -ge 2 ] || missing_arg "integer x>=0"
        value=$(printf '%s' "$2" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
        case "$value" in ''|*[!0-9]*) usage_error "Invalid argument: Expected <integer x>=0>" ;; esac
        value=$(printf '%s' "$value" | sed 's/^0*//')
        if [ -z "$value" ]; then max=0; elif [ ${#value} -gt 9 ]; then max=999999999; else max=$value; fi
        shift 2 ;;
      matchlabel|or|and|labelids|ids|labelmatchpattern|sendermatchpattern|maxmessagesperthread|csv|todrive|querytime*)
        not_modelled "trash messages with $1" ;;
      *) invalid_arg "$1" ;;
    esac
  done
  [ "$queries" -gt 0 ] || missing_arg "query|matchlabel|ids|labelids"
  [ "$queries" -eq 1 ] || not_modelled "trash messages with more than one query"
  case "$query" in
    "rfc822msgid:"*" -in:sent") msgid=${query#rfc822msgid:}; msgid=${msgid% -in:sent} ;;
    *) not_modelled "a Gmail query other than rfc822msgid:<id> -in:sent" ;;
  esac
  case "$msgid" in ''|*[[:space:]]*) not_modelled "a Gmail query other than rfc822msgid:<id> -in:sent" ;; esac
  if [ "$entity" = all ]; then
    [ -z "$doit" ] || not_modelled "all users trash messages with doit (the app trashes one mailbox at a time)"
    users=$(grep -vF '"suspended": true' "$GAM_MOCK_FIXTURES/print_users.json" \
      | sed -n 's/.*"primaryEmail": "\([^"]*\)".*/\1/p' | LC_ALL=C sort)
    count=$(printf '%s\n' "$users" | grep -c . || true)
    printf 'Getting all Users that match query (isSuspended=False isGuest=False), may take some time on a large Google Workspace Account...\n' 1>&2
    # getPageMessage(): "Got <n> Users...", the count the reader checks every user's line against.
    got_users "$count"
  else
    known_user "$target" || token_refused "$target" Trash
    ! grep -F "\"primaryEmail\": \"$target\"" "$GAM_MOCK_FIXTURES/print_users.json" | grep -qF '"suspended": true' \
      || not_modelled "trash messages as a suspended user"
    users=$target; count=1
  fi
  rc=0; i=0
  for user in $users; do
    i=$((i + 1))
    if [ "$count" -gt 1 ]; then n=" ($i/$count)"; else n=""; fi
    # The progress first: GAM prints it before the list call that finds Gmail off.
    printf 'Getting all Messages that match query ((%s)) for %s%s\n' "$query" "$user" "$n" 1>&2
    if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/nogmail/$user" ]; then
      printf 'User: %s, Gmail Service/App not enabled%s\n' "$user" "$n" 1>&2
      rc=73; continue
    fi
    # Theirs, with this Message-ID, in neither Sent (the query), Spam nor Trash, and not trashed here since.
    ids=""; found=0
    while IFS=, read -r owner id message labels; do
      { [ "$owner" = "$user" ] && [ "$message" = "$msgid" ]; } || continue
      case " $labels " in *" SENT "*|*" SPAM "*|*" TRASH "*) continue ;; esac
      if [ -n "${GAM_MOCK_STATE:-}" ] && [ -e "$GAM_MOCK_STATE/trashed/$id" ]; then continue; fi
      if [ -n "$quick" ] && [ "$max" -gt 0 ] && [ "$found" -ge "$max" ]; then break; fi
      found=$((found + 1)); ids="$ids $id"
    done < "$GAM_MOCK_FIXTURES/messages.csv"
    if [ "$found" -eq 1 ]; then noun=Message; else noun=Messages; fi
    printf '\rGot %s %s that matched query ((%s)) for %s...\r\n' "$found" "$noun" "$query" "$user" 1>&2
    if [ "$found" -eq 0 ]; then
      printf 'User: %s, Messages: 0, Not Trashed: No Messages matched%s\n' "$user" "$n" 1>&2
      rc=60; continue
    fi
    if [ "$max" -gt 0 ] && [ "$found" -gt "$max" ]; then
      printf 'User: %s, %s: %s, Not Trashed: Count %s exceeds maximum to Trash %s%s\n' "$user" "$noun" "$found" "$found" "$max" "$n" 1>&2
      rc=51; continue
    fi
    if [ -z "$doit" ]; then
      printf 'User: %s, %s: %s, Not Trashed: Use the "doit" argument to perform action%s\n' "$user" "$noun" "$found" "$n" 1>&2
      rc=51; continue
    fi
    echo "User: $user, Trash $found $noun$n"
    j=0
    for id in $ids; do
      j=$((j + 1))
      if [ "$found" -gt 1 ]; then m=" ($j/$found)"; else m=""; fi
      if [ -n "${GAM_MOCK_STATE:-}" ]; then mkdir -p "$GAM_MOCK_STATE/trashed"; : > "$GAM_MOCK_STATE/trashed/$id"; fi
      echo "  User: $user, Message: $id, Trashed$m"
    done
  done
  exit "$rc"
fi

# Anything else is unhandled. Fail loudly: a catch-all that succeeded is how the mock used to lie — a
# `delete events` without doit, an invalid calendar role and 23 writes with no handler all "passed".
echo "ERROR: mock: unhandled argv: $*" 1>&2
exit 2
