# Startup shim for a branch shell: your real startup files, then the steward hooks.
[[ -f $EH_BR_REAL_ZDOTDIR/.zshenv ]] && source $EH_BR_REAL_ZDOTDIR/.zshenv
