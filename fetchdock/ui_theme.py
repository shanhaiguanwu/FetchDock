"""FetchDock's shadcn/ui theme for Tk (compatibility facade).

The implementation lives in fetchdock.ui.theme_tokens, shapes, widgets and dialogs;
this module re-exports the historic top-level names so existing imports keep working.
"""

from .ui.theme_tokens import (CAPTION_CLOSE, CARD_RADIUS, CONTROL_HEIGHT, CONTROL_RADIUS, FONTS,
                              HEADING_HEIGHT, PALETTES, ROW_HEIGHT, SMALL_HEIGHT, THEME_LABELS,
                              TOKENS, Theme, _rgb, mix, theme)
from .ui.shapes import (CLOSING_PUNCTUATION, _TOKEN, draw_pill, draw_progress, image_from_rows,
                        progress_rows, rounded_rows, wrap_text)
from .ui.widgets import Scrollbar, _configure, apply_theme, style_tree
from .ui.dialogs import (AlertDialog, TextPrompt, _titlebar, ask_yes_no, show_message, sync_titlebar)
