"""Theme tokens, colors and font constants for FetchDock."""
import os

TOKENS = {
    "light": {
        "background": "#fafafa",
        "foreground": "#09090b",
        "card": "#ffffff",
        "card_foreground": "#09090b",
        "popover": "#ffffff",
        "popover_foreground": "#09090b",
        "primary": "#2563eb",
        "primary_foreground": "#ffffff",
        "secondary": "#f4f4f5",
        "secondary_foreground": "#18181b",
        "muted": "#f4f4f5",
        "muted_foreground": "#71717a",
        "accent": "#f4f4f5",
        "accent_foreground": "#18181b",
        "destructive": "#dc2626",
        "ring": "#a1a1aa",
        "success": "#15803d",
    },
    "dark": {
        "background": "#09090b",
        "foreground": "#fafafa",
        "card": "#18181b",
        "card_foreground": "#fafafa",
        "popover": "#18181b",
        "popover_foreground": "#fafafa",
        "primary": "#2f6df6",
        "primary_foreground": "#ffffff",
        "secondary": "#27272a",
        "secondary_foreground": "#fafafa",
        "muted": "#27272a",
        "muted_foreground": "#a1a1aa",
        "accent": "#27272a",
        "accent_foreground": "#fafafa",
        "destructive": "#f87171",
        "ring": "#71717a",
        "success": "#4ade80",
    },
}
THEME_LABELS = {"dark": "深色", "light": "浅色"}
# Windows' caption close-button hover. Not a theme token: the window controls
# follow the platform, in both modes.
CAPTION_CLOSE = "#e81123"

FONTS = {
    "body": ("Microsoft YaHei UI", 10),
    "small": ("Microsoft YaHei UI", 9),
    "brand": ("Segoe UI", 11, "bold"),
    "heading": ("Microsoft YaHei UI", 13, "bold"),
    "section": ("Microsoft YaHei UI", 12, "bold"),
    "figure": ("Segoe UI", 20, "bold"),
    "mono": ("Consolas", 9),
}

CONTROL_RADIUS = 10     # rounded-lg
CARD_RADIUS = 14        # rounded-xl
CONTROL_HEIGHT = 32     # h-8
SMALL_HEIGHT = 28       # h-7
ROW_HEIGHT = 36         # table row: 8px padding around a 14px line
HEADING_HEIGHT = 40     # table head: h-10

PALETTES = {mode: (TOKENS[mode]["background"], TOKENS[mode]["foreground"]) for mode in TOKENS}


def _rgb(color):
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def mix(foreground, background, amount):
    """Blend two #RRGGBB colors. amount 1.0 keeps the foreground."""
    front, back = _rgb(foreground), _rgb(background)
    return "#%02x%02x%02x" % tuple(
        round(front[index] * amount + back[index] * (1 - amount)) for index in range(3))


class Theme:
    """One mode's opaque tokens, including the states shadcn expresses with opacity."""

    def __init__(self, mode):
        self.mode = mode
        self.dark = mode == "dark"
        for key, value in TOKENS[mode].items():
            setattr(self, key, value)
        white, soft = "#ffffff", (0.20 if self.dark else 0.12)
        self.border = mix(self.foreground, self.card, 0.10)          # ring-foreground/10
        self.page_border = mix(self.foreground, self.background, 0.10)
        self.popover_border = mix(self.foreground, self.popover, 0.10)
        self.input = mix(white, self.card, 0.15) if self.dark else self.border
        self.input_fill = mix(white, self.card, 0.05) if self.dark else self.card
        self.input_hover = mix(white, self.card, 0.08) if self.dark else self.muted
        self.ring_soft = mix(self.ring, self.card, 0.5)
        self.primary_hover = mix(self.primary, self.card, 0.8)
        self.primary_soft = mix(self.primary, self.card, soft)
        self.primary_disabled = mix(self.primary, self.card, 0.5)
        self.secondary_hover = mix(self.foreground, self.secondary, 0.05)
        self.row_hover = mix(self.muted, self.card, 0.5)
        self.destructive_soft = mix(self.destructive, self.card, soft)
        self.destructive_soft_hover = mix(self.destructive, self.card, soft + 0.10)
        self.success_soft = mix(self.success, self.card, soft)
        self.disabled_text = mix(self.foreground, self.card, 0.5)
        self.disabled_border = mix(self.input, self.card, 0.5)
        self.scrollbar = mix(self.foreground, self.card, 0.22)
        self.footer = mix(self.muted, self.popover, 0.5)
        self.sidebar = "#18181b" if self.dark else "#fafafa"
        self.sidebar_accent = "#27272a" if self.dark else "#f4f4f5"
        self.sidebar_border = mix(self.foreground, self.sidebar, 0.10)

    @property
    def palette(self):
        return self.background, self.foreground


def theme(mode):
    return Theme(mode)
