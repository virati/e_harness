# Runs INSIDE a branch shell. Records each command and its output, and wakes the
# steward when something finishes (or sits at a question) while you are away.
# Detection is plain shell hooks; no model decides whether a command is done.

zmodload zsh/datetime
autoload -Uz add-zsh-hook

typeset -g _EH_BR_SEQ=0 _EH_BR_RUNNING=0 _EH_BR_START=0 _EH_BR_MARK=0

_eh_br_tmux() { command tmux display-message -p -t $TMUX_PANE "$1" 2>/dev/null }

# tmux may not have drawn a command's last output when the hook runs. Terminal
# input is handled in order, so once a title written now shows up, so has
# everything before it. Without this, the end of the output gets cut off.
_eh_br_sync() {
  local token=eh-sync-$EPOCHREALTIME i
  print -rn -- $'\e]2;'$token$'\a'
  for i in {1..100}; do
    [[ $(_eh_br_tmux '#{pane_title}') == $token ]] && return
    command sleep 0.01
  done
}

_eh_br_steward() {   # kind seq
  "${EH_NODE:-node}" "$EH_BR_STEWARD" "$1" "$EH_BR_DIR" "$2" </dev/null >>| $EH_BR_DIR/steward.log 2>&1 &!
}

# A command stuck at "Password:" or "[y/N]" never finishes, so completion alone
# would never ping you. Watch for an unchanged question while you are away.
_eh_br_watch_input() {   # seq
  emulate -L zsh
  setopt extendedglob
  local last= line since=$EPOCHSECONDS
  while [[ -r $EH_BR_DIR/busy && $(<$EH_BR_DIR/busy.seq) == $1 ]]; do
    command sleep ${EH_STALL_POLL:-3}
    line=${"$(command tmux capture-pane -p -t $TMUX_PANE 2>/dev/null)"%%[[:space:]]#}
    line=${line##*$'\n'}
    if [[ $line != $last ]]; then last=$line since=$EPOCHSECONDS; continue; fi
    (( EPOCHSECONDS - since >= ${EH_STALL_SECS:-20} )) || continue
    [[ ${line:l} == *(password|passphrase|'[y/n]'|'(y/n)'|'(yes/no'|continue\?|proceed\?|overwrite)* && ${line%%[[:space:]]#} == *(:|\?|\]|\)) ]] || continue
    [[ $(_eh_br_tmux '#{session_attached}') == 0 ]] || continue
    [[ -r $EH_BR_DIR/busy ]] || return
    print -r -- $line >| $EH_BR_DIR/$1.out
    : >| $EH_BR_DIR/unseen
    _eh_br_steward waiting $1
    return
  done
}

_eh_br_preexec() {
  emulate -L zsh
  # The parent's own `cd` to follow your directory is not something to report.
  if [[ -e $EH_BR_DIR/skip ]]; then command rm -f -- $EH_BR_DIR/skip; return; fi
  (( _EH_BR_SEQ++ ))
  _EH_BR_RUNNING=1
  _EH_BR_START=$EPOCHSECONDS
  _eh_br_sync
  local -a pos=( ${=$(_eh_br_tmux '#{history_size} #{cursor_y}')} )
  _EH_BR_MARK=$(( pos[1] + pos[2] ))
  print -r -- $_EH_BR_SEQ >| $EH_BR_DIR/seq
  print -r -- $_EH_BR_SEQ >| $EH_BR_DIR/busy.seq
  print -r -- "$1" >| $EH_BR_DIR/$_EH_BR_SEQ.cmd
  print -r -- "$1" >| $EH_BR_DIR/busy
  _eh_br_watch_input $_EH_BR_SEQ </dev/null >/dev/null 2>&1 &!
}

_eh_br_precmd() {
  local code=$?
  emulate -L zsh
  (( _EH_BR_RUNNING )) || return 0
  _EH_BR_RUNNING=0
  local seq=$_EH_BR_SEQ
  _eh_br_sync
  local -a pos=( ${=$(_eh_br_tmux '#{history_size} #{cursor_y}')} )
  # tmux numbers visible rows from 0 and scrollback rows negatively. It swaps
  # a reversed range, so an empty one has to be caught here.
  local from=$(( _EH_BR_MARK - pos[1] )) to=$(( pos[2] - 1 ))
  : >| $EH_BR_DIR/$seq.out
  (( from <= to )) && command tmux capture-pane -p -J -t $TMUX_PANE -S $from -E $to >| $EH_BR_DIR/$seq.out 2>/dev/null
  # `setopt printexitvalue` adds its own line; the status is recorded already.
  local -a lines=( "${(@f)$(<$EH_BR_DIR/$seq.out)}" )
  [[ $lines[-1] == 'zsh: exit '<->* ]] && print -rl -- "${(@)lines[1,-2]}" >| $EH_BR_DIR/$seq.out
  print -r -- "$code $(( EPOCHSECONDS - _EH_BR_START ))" >| $EH_BR_DIR/$seq.status
  command rm -f -- $EH_BR_DIR/busy
  if [[ $(_eh_br_tmux '#{session_attached}') == 0 ]]; then
    : >| $EH_BR_DIR/unseen
    _eh_br_steward done $seq
  fi
}

# `exit` never reaches another prompt, so record its output on the way out. Only
# while you are watching: `ehb kill` must not ping about what it just killed.
_eh_br_zshexit() {
  local code=$?
  (( ZSH_SUBSHELL )) && return
  [[ $(_eh_br_tmux '#{session_attached}') == 1 ]] || return 0
  (exit $code)
  _eh_br_precmd
}
add-zsh-hook zshexit _eh_br_zshexit

# First in line, so $? is still the command's own exit status.
add-zsh-hook preexec _eh_br_preexec
precmd_functions=( _eh_br_precmd ${precmd_functions:#_eh_br_precmd} )
: >| $EH_BR_DIR/ready
