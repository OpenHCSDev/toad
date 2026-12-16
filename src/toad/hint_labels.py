"""Saved hint-label choices compose Textual's native presentation."""
from agent_comms.nominal.declared_choice import DeclaredChoice, TitledChoice
from formbridge.hint_keys import FullKeyHints, HintLabelStyle, NextLetterHints


class HintLabels(TitledChoice, DeclaredChoice, HintLabelStyle, affix="HintLabels"):
    """The native caption behavior is also the saved settings choice."""


class NextLetterHintLabels(NextLetterHints, HintLabels):
    title = "Next letter"


class FullKeyHintLabels(FullKeyHints, HintLabels):
    title = "Full key"
