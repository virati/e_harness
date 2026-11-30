# Terminal branches (zsh): the parent side.
#
#   Ctrl-]            from a half-typed command: open a branch shell.
#   Ctrl-] (inside)   come back. Your line is exactly as you left it, and what
#                     the branch printed is shown above it.
#
# A branch is a real zsh on e_harness's private tmux server, so whatever runs in
# it keeps running after you leave. A tool-less steward pings you when it ends.

# No branches inside branches.
[[ -n $EH_BR_DIR ]] && return 0
(( $+commands[tmux] )) || { print -u2 "e_harness: terminal branches need tmux"; return 0 }

autoload -Uz add-zsh-hook

typeset -g _EH_BR_SHELL_DIR=${${(%):-%x}:A:h}
typeset -g _EH_BR_FD=
: ${EH_BRANCH_KEY:='^]'}        # a ctrl chord, written ^X
: ${EH_BRANCH_SOCKET:=eh-branch}
: ${EH_PEEK_LINES:=20}

_eh_br_t() { command tmux -L $EH_BRANCH_SOCKET -f $_EH_BR_SHELL_DIR/branch.tmux.conf "$@" }
_eh_br_name() { print -r -- "eh-${EH_TERM_ID//[^A-Za-z0-9_-]/_}-$1" }
_eh_br_alive() { _eh_br_t has-session -t "=$(_eh_br_name $1)" 2>/dev/null }

# Private per-terminal runtime directory: it holds branch output and, briefly,
# your environment.
_eh_br_root() {
  local base=${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}/e_harness-$UID}
  local d
  for d in $base $base/e_harness-branches $base/e_harness-branches/$EH_TERM_ID; do
    [[ -d $d ]] || command mkdir -m 700 -- $d || return 1
    [[ -O $d && ! -L $d ]] || { print -u2 "e_harness: $d is not yours"; return 1 }
  done
  print -r -- $d
}

# A steward writes one line here per ping. zle reads it whenever you are at a
# prompt, so a ping never lands in the middle of another program's output.
_eh_br_listen() {
  [[ -n $_EH_BR_FD ]] && return 0
  [[ -o zle ]] || return 0
  local root; root=$(_eh_br_root) || return 1
  [[ -p $root/ping ]] || command mkfifo -m 600 $root/ping || return 1
  exec {_EH_BR_FD}<>$root/ping
  zle -F $_EH_BR_FD _eh_br_ping
}

_eh_br_ping() {
  emulate -L zsh
  local file
  read -r -u $1 file || return
  [[ -r $file ]] || return
  local text=$(<$file)
  command rm -f -- $file
  zle -I
  print -r -- $text
}

_eh_br_list() {   # this terminal's live branch numbers
  emulate -L zsh
  local root; root=$(_eh_br_root) || return
  local d
  for d in $root/<->(N/n); do
    _eh_br_alive ${d:t} && print ${d:t}
  done
}

# Which branch a bare keypress means: one with news, else an idle one, else new.
_eh_br_pick() {
  local root; root=$(_eh_br_root) || return
  local -a live=( $(_eh_br_list) )
  local n
  for n in $live; do [[ -e $root/$n/unseen ]] && { print $n; return }; done
  for n in $live; do [[ -e $root/$n/busy ]] || { print $n; return }; done
  _eh_br_free
}

_eh_br_free() {
  local n=1
  while _eh_br_alive $n; do (( n++ )); done
  print $n
}

# Remove one finished branch's runtime directory.
_eh_br_forget() {   # n
  [[ $1 == <-> ]] || return 1
  local root; root=$(_eh_br_root) || return 1
  [[ -d $root/$1 ]] || return 0
  command rm -rf -- "${root:?}/${1:?}"
}

_eh_br_create() {   # n
  emulate -L zsh
  local root; root=$(_eh_br_root) || return 1
  local d=$root/$1 name=$(_eh_br_name $1)
  _eh_br_forget $1
  command mkdir -m 700 -- $d || return 1
  # Hand the branch your CURRENT exports; the tmux server's own are stale.
  local k
  ( umask 077
    for k in ${(k)parameters[(R)*export*]}; do
      [[ $k == (TMUX|TMUX_PANE|TERM|TERMCAP|ZDOTDIR|SHLVL|PWD|OLDPWD|LINES|COLUMNS|_|EH_BR_*|EH_TERM_ID) ]] && continue
      print -r -- "export $k=${(qq)${(P)k}}"
    done >| $d/env )
  print -r -- $PWD >| $d/parentcwd
  _eh_br_t new-session -d -s $name -c $PWD -x ${COLUMNS:-80} -y $(( ${LINES:-24} - 1 )) \
    -e ZDOTDIR=$_EH_BR_SHELL_DIR/branch-zdotdir \
    -e EH_BR_REAL_ZDOTDIR=${ZDOTDIR:-$HOME} \
    -e EH_BR_DIR=$d \
    -e EH_BR_N=$1 \
    -e EH_BR_HOOKS=$_EH_BR_SHELL_DIR/branch-child.zsh \
    -e EH_BR_STEWARD=${_EH_BR_SHELL_DIR:h}/src/steward.mjs \
    -e EH_BR_PARENT=$EH_TERM_ID \
    -e EH_BR_PING=$root/ping \
    -e EH_NODE=${EH_NODE:-node} \
    ${commands[zsh]} -i 2>/dev/null
  _eh_br_alive $1
}

_eh_br_wait_ready() {
  local i
  for i in {1..100}; do [[ -e $1/ready ]] && return 0; command sleep 0.05; done
}

# Print what happened in branch directory $1 after command number $2.
_eh_br_peek() {
  emulate -L zsh
  setopt extendedglob
  local d=$1 since=$2 n=${1:t}
  local last=0 i code secs
  [[ -r $d/seq ]] && last=$(<$d/seq)
  local first=$(( since + 1 ))
  (( last - first > 2 )) && first=$(( last - 2 ))
  for (( i = first; i <= last; i++ )); do
    [[ -r $d/$i.cmd ]] || continue
    if [[ -r $d/$i.status ]]; then
      read -r code secs < $d/$i.status
      print -r -- $'\e[36m'"── branch $n \$ $(<$d/$i.cmd)  (exit $code)"$'\e[0m'
      local text=${"$(<$d/$i.out)"%%[[:space:]]#}
      [[ -n $text ]] || continue
      local -a out=( "${(@f)text}" )
      if (( ${#out} > EH_PEEK_LINES )); then
        print -r -- $'\e[2m'"   … $(( ${#out} - EH_PEEK_LINES )) earlier lines (ehb $n to see all)"$'\e[0m'
        out=( "${(@)out[-EH_PEEK_LINES,-1]}" )
      fi
      print -rl -- "${(@)out}"
    else
      print -r -- $'\e[33m'"── branch $n still running: $(<$d/$i.cmd)  (you'll be pinged)"$'\e[0m'
    fi
  done
}

# Attach to branch $1 until the key is pressed again or the shell exits.
_eh_br_enter() {   # n parked-line
  local n=$1 parked=$2
  local root; root=$(_eh_br_root) || return 1
  local d=$root/$n name=$(_eh_br_name $n)
  _eh_br_listen
  if ! _eh_br_alive $n; then
    _eh_br_create $n || { print -u2 "e_harness: could not start a branch"; return 1 }
    _eh_br_wait_ready $d
  elif [[ ! -e $d/busy && $PWD != $(<$d/parentcwd) ]]; then
    # You moved since the last visit; an idle branch follows you.
    : >| $d/skip
    _eh_br_t send-keys -t "=$name:" C-c
    _eh_br_t send-keys -t "=$name:" -l " cd -q -- ${(qq)PWD}"
    _eh_br_t send-keys -t "=$name:" Enter
    print -r -- $PWD >| $d/parentcwd
  fi
  _eh_br_t bind-key -n "C-${EH_BRANCH_KEY[2]:l}" detach-client
  _eh_br_t set-option -t "=$name:" @n $n
  _eh_br_t set-option -t "=$name:" @key "Ctrl-${EH_BRANCH_KEY[2]:u}"
  _eh_br_t set-option -t "=$name:" @parked "${${parked//$'\n'/ }:-(nothing typed)}"

  # Show everything not yet shown, including what finished while you were away.
  local since=0
  [[ -r $d/shown ]] && since=$(<$d/shown)
  command rm -f -- $d/unseen

  if [[ -n $TMUX ]]; then
    # Inside your own tmux a popup keeps the half-typed line visible behind it.
    command tmux display-popup -E -w 90% -h 80% \
      "env -u TMUX tmux -L ${(q)EH_BRANCH_SOCKET} attach-session -t ${(q)name}"
  else
    # tmux refuses /dev/tty, so use the terminal's real path. It also DRAWS
    # through stdin, so that must be open read-write or the branch is blank.
    env -u TMUX tmux -L $EH_BRANCH_SOCKET attach-session -t "=$name" <>$TTY >&0 &&
      print -n $'\e[1A\e[2K\r' >$TTY     # drop tmux's "[detached ...]" line
  fi

  _eh_br_peek $d $since
  if _eh_br_alive $n; then
    # A still-running command stays unshown, so its output appears next visit.
    local shown=0
    [[ -r $d/seq ]] && shown=$(<$d/seq)
    [[ -e $d/busy ]] && (( shown-- ))
    print -r -- $shown >| $d/shown
  else
    _eh_br_forget $n
  fi
}

_eh_br_widget() {
  emulate -L zsh
  local n=$(_eh_br_pick)
  [[ -n $n ]] || return
  zle -I
  # After `zle -I`, zle redraws your line below what was printed. Calling
  # reset-prompt here would overwrite the last line of that output.
  _eh_br_enter $n "$BUFFER"
}
zle -N eh-branch _eh_br_widget
() {
  local m
  for m in emacs viins vicmd; do bindkey -M $m $EH_BRANCH_KEY eh-branch; done
}

ehb() {
  emulate -L zsh
  local root; root=$(_eh_br_root) || return 1
  case $1 in
    '')  _eh_br_enter $(_eh_br_pick) "" ;;
    <->) _eh_br_enter $1 "" ;;
    ls)
      local n state i
      local -a live=( $(_eh_br_list) )
      (( ${#live} )) || { print "no branches in this terminal"; return }
      for n in $live; do
        if [[ -e $root/$n/busy ]]; then state="running  $(<$root/$n/busy)"
        elif [[ -r $root/$n/seq ]]; then i=$(<$root/$n/seq); state="idle     last: $(<$root/$n/$i.cmd)"
        else state="idle"; fi
        [[ -e $root/$n/unseen ]] && state+="  (new)"
        print -r -- "$n  $state"
      done ;;
    run)
      shift
      (( $# )) || { print -u2 "usage: ehb run '<command>'"; return 2 }
      _eh_br_listen
      local n=$(_eh_br_free)
      _eh_br_create $n || return 1
      _eh_br_wait_ready $root/$n
      _eh_br_t send-keys -t "=$(_eh_br_name $n):" -l "$*"
      _eh_br_t send-keys -t "=$(_eh_br_name $n):" Enter
      print -r -- "branch $n started: $*" ;;
    kill)
      [[ $2 == <-> ]] || { print -u2 "usage: ehb kill <n>"; return 2 }
      _eh_br_alive $2 || { print -u2 "e_harness: no branch $2"; return 1 }
      _eh_br_t kill-session -t "=$(_eh_br_name $2)" && _eh_br_forget $2 ;;
    *)
      print "ehb              open a branch (same as Ctrl-${EH_BRANCH_KEY[2]:u} at the prompt)
ehb <n>          open branch n
ehb run '<cmd>'  run cmd in a new branch without opening it; ping when done
ehb ls           list this terminal's branches
ehb kill <n>     end branch n and whatever it is running" ;;
  esac
}

# Closing the terminal ends idle branches. Busy ones keep running.
_eh_br_exit() {
  (( ZSH_SUBSHELL )) && return
  [[ -n $_EH_BR_FD ]] || return
  emulate -L zsh
  local root; root=$(_eh_br_root) || return
  local n
  for n in $(_eh_br_list); do
    [[ -e $root/$n/busy ]] || _eh_br_t kill-session -t "=$(_eh_br_name $n)" 2>/dev/null
  done
}
add-zsh-hook zshexit _eh_br_exit
