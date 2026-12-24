ZDOTDIR=$EH_BR_REAL_ZDOTDIR
[[ -f $ZDOTDIR/.zshrc ]] && source $ZDOTDIR/.zshrc
# After your rc, so the parent's live environment (venv, PATH) wins over it.
if [[ -r $EH_BR_DIR/env ]]; then
  source $EH_BR_DIR/env
  command rm -f -- $EH_BR_DIR/env
fi
source $EH_BR_HOOKS
