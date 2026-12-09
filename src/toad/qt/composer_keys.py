from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent

_QT_MODIFIER_KEYS = frozenset({
    Qt.Key.Key_Shift,
    Qt.Key.Key_Control,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
    Qt.Key.Key_CapsLock,
    Qt.Key.Key_NumLock,
    Qt.Key.Key_ScrollLock,
})


_QT_SPECIAL_KEYS: dict[int, str] = {
    Qt.Key.Key_Escape: "escape",
    Qt.Key.Key_Return: "enter",
    Qt.Key.Key_Enter: "enter",
    Qt.Key.Key_Backspace: "backspace",
    Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Tab: "tab",
    Qt.Key.Key_Backtab: "shift+tab",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Down: "down",
    Qt.Key.Key_Home: "home",
    Qt.Key.Key_End: "end",
    Qt.Key.Key_PageUp: "pageup",
    Qt.Key.Key_PageDown: "pagedown",
    Qt.Key.Key_Insert: "insert",
    Qt.Key.Key_Space: "space",
    **{getattr(Qt.Key, f"Key_F{n}"): f"f{n}" for n in range(1, 13)},
}


def _qt_key_to_input(event: QKeyEvent) -> tuple[str, str] | None:
    """Translate one Qt `QKeyEvent` into `(key_name, character)` for `NeovimEditing.input_code`."""
    key = event.key()
    if key in _QT_MODIFIER_KEYS:
        return None
    mods = event.modifiers()
    ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
    alt = bool(mods & Qt.KeyboardModifier.AltModifier)
    meta = bool(mods & Qt.KeyboardModifier.MetaModifier)
    shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
    text = event.text()

    if key in _QT_SPECIAL_KEYS:
        base = _QT_SPECIAL_KEYS[key]
        parts: list[str] = []
        if ctrl:
            parts.append("ctrl")
        if alt:
            parts.append("alt")
        if meta:
            parts.append("meta")
        if shift and not base.startswith("shift+") and base != "space":
            parts.append("shift")
        parts.append(base)
        if not (ctrl or alt or meta) and base == "space":
            return ("space", " ")
        return ("+".join(parts), "")

    if not (ctrl or alt or meta) and text and text.isprintable():
        return (text, text)

    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        char = chr(ord("a") + (key - Qt.Key.Key_A))
        parts = []
        if ctrl:
            parts.append("ctrl")
        if alt:
            parts.append("alt")
        if meta:
            parts.append("meta")
        if shift:
            parts.append("shift")
        parts.append(char)
        return ("+".join(parts), char.upper() if shift and not (ctrl or alt or meta) else char)

    if 0x20 <= key <= 0x7E:
        char = chr(key)
        parts = []
        if ctrl:
            parts.append("ctrl")
        if alt:
            parts.append("alt")
        if meta:
            parts.append("meta")
        parts.append(char)
        return ("+".join(parts), char)

    return None
