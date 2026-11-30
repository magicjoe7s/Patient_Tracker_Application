"""Device-local workflow toggles stored in ``AppConfig.user_preferences``.

Every toggle defaults to the application's previous behaviour, so existing users see
no change until they opt out in Settings.
"""

from __future__ import annotations

from collections.abc import Mapping

AUTO_POPUP_WHEN_SMALL = "auto_popup_when_small"
MINIMIZE_FOR_CAPTURE = "minimize_for_result_capture"
SHOW_SHORTCUT_HINTS = "show_shortcut_hints"

DEFAULTS: dict[str, bool] = {
    AUTO_POPUP_WHEN_SMALL: True,
    MINIMIZE_FOR_CAPTURE: True,
    SHOW_SHORTCUT_HINTS: True,
}

SHORTCUT_HINTS = (
    "Ctrl+G go to patient · F8 next with work · Ctrl+1..7 tabs · Ctrl+Alt+D dispo · "
    "Ctrl+K commands · F1 help · F10 menu"
)


def workflow_preference(preferences: Mapping[str, object], key: str) -> bool:
    value = preferences.get(key)
    return value if isinstance(value, bool) else DEFAULTS[key]
