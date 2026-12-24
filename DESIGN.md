---
name: FetchDock
description: shadcn/ui's zinc neutral ramp with a single blue primary, carried on two surfaces — a tkinter desktop downloader and its browser-extension pages.
colors:
  background: "#09090b"
  foreground: "#fafafa"
  card: "#18181b"
  primary: "#2f6df6"
  primary-foreground: "#ffffff"
  secondary: "#27272a"
  secondary-foreground: "#fafafa"
  muted: "#27272a"
  muted-foreground: "#a1a1aa"
  destructive: "#f87171"
  success: "#4ade80"
  ring: "#71717a"
  border: "rgba(255, 255, 255, 0.1)"
  input: "rgba(255, 255, 255, 0.15)"
  background-light: "#fafafa"
  foreground-light: "#09090b"
  card-light: "#ffffff"
  primary-light: "#2563eb"
  secondary-light: "#f4f4f5"
  secondary-foreground-light: "#18181b"
  muted-light: "#f4f4f5"
  muted-foreground-light: "#71717a"
  destructive-light: "#dc2626"
  success-light: "#15803d"
  ring-light: "#a1a1aa"
  border-light: "#e4e4e7"
  input-light: "#e4e4e7"
typography:
  display:
    fontFamily: "Segoe UI, \"Microsoft YaHei UI\", system-ui, sans-serif"
    fontSize: "20pt"
    fontWeight: 700
  headline:
    fontFamily: "\"Microsoft YaHei UI\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "13pt"
    fontWeight: 700
  title:
    fontFamily: "\"Microsoft YaHei UI\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "12pt"
    fontWeight: 700
  body:
    fontFamily: "\"Microsoft YaHei UI\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "10pt"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "\"Microsoft YaHei UI\", \"Segoe UI\", system-ui, sans-serif"
    fontSize: "9pt"
    fontWeight: 400
  mono:
    fontFamily: "Consolas, \"Cascadia Mono\", monospace"
    fontSize: "9pt"
    fontWeight: 400
rounded:
  md: "8px"
  lg: "10px"
  xl: "14px"
  checkbox: "4px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    rounded: "{rounded.lg}"
    padding: "0 10px"
    height: "32px"
  button-secondary:
    backgroundColor: "{colors.secondary}"
    textColor: "{colors.secondary-foreground}"
    rounded: "{rounded.lg}"
    padding: "0 10px"
    height: "32px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
    padding: "0 10px"
    height: "32px"
  card:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.xl}"
    padding: "16px"
  tabs-list:
    backgroundColor: "{colors.muted}"
    rounded: "{rounded.lg}"
    padding: "3px"
    height: "32px"
  tab-trigger:
    backgroundColor: "transparent"
    textColor: "{colors.muted-foreground}"
    rounded: "{rounded.md}"
    padding: "4px 6px"
    height: "26px"
  nav-item:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "32px"
  switch-on:
    backgroundColor: "{colors.primary}"
    rounded: "{rounded.pill}"
    size: "32px 18px"
  progress-bar:
    backgroundColor: "{colors.primary}"
    rounded: "{rounded.pill}"
    height: "8px"
---

# Design System: FetchDock

## Overview

**Creative North Star: "The Zinc Workbench"**

FetchDock is a local multi-threaded downloader and the browser extension that feeds it. Both speak one design language: shadcn/ui's zinc neutral ramp with a single blue primary, ported into tkinter as theme tokens and 9-slice image plates, and into the extension as plain CSS custom properties with no build step and no external resources. The world is a workbench, not a dashboard. The queue is the stage, every control is a shape the user already knows, and nothing decorative competes with task state.

Density is desktop-dense because the user is reading state, progress and failure reasons rather than browsing: 32px controls, 36px table rows, a 264px inset sidebar, body type at 10pt. Depth is carried by hairlines — 1px at 10% of the foreground — and by the tonal step between page, card and muted surfaces; the desktop has no shadow at all. Status is expressed by a badge with a dot and by the fill colour of an inline progress bar, so one glance down the state column answers "what needs me".

The two surfaces share tokens, radii and control heights but not units: Tk sizes type in points, the extension in px. The window uses the system caption themed through DWM attributes rather than a self-drawn title bar, because DWM washes out client content in light mode. Type is the platform sans and no font file is bundled — recorded here as the build's adaptation for a Simplified-Chinese Operate interface, not as a licence for a future surface to skip the type decision.

**Key Characteristics:**
- A zinc grey ramp plus one blue primary; green and red exist only as state signals.
- Two container radii (10px controls, 14px cards), pills for status and progress.
- An 8px rhythm, 32px/28px control heights, 36px table rows, a 40px table head.
- Hairline borders at 10% foreground; focus is a ring, never a colour swap.
- Icons are 16px pixel-grid line drawings at a one-pixel stroke.
- One token set, two renderers: tkinter image plates and CSS custom properties.

## Colors

A zinc grey scale carries the whole interface; blue is the only accent; green and red exist only to report state.

### Primary

- **Dock Blue** (`{colors.primary}` #2f6df6 dark / `{colors.primary-light}` #2563eb light): the single accent. It fills the sidebar's 新建下载 button and the 添加任务 button, the checked checkbox and the on-state switch, the progress indicator of a live task, the selected text in an input, and the dot of a "进行中" badge. The light value is a deeper blue so it holds contrast on white.
- **On-Primary White** (`{colors.primary-foreground}` #ffffff): the label on a primary fill and the tick inside a checked box. It is the same in both modes.

### Status Signals (semantic, never decorative)

- **Signal Green** (`{colors.success}` #4ade80 dark / `{colors.success-light}` #15803d light): 已完成 — the done badge, the done row's progress fill, the connection dot in the sidebar status row and in the extension's bridge pill.
- **Signal Red** (`{colors.destructive}` #f87171 dark / `{colors.destructive-light}` #dc2626 light): 失败 and 源已过期 — the destructive badge, the error row's progress fill, the destructive button's label, the alert card's title, and the dashed border of an errored task row in the extension.
- **Quiet Grey** (`{colors.muted-foreground}`): 排队中 / 已暂停 / 已取消 / 空闲 — the neutral dot and the muted progress fill, so "nothing is happening" reads as grey rather than as a missing colour.

### Neutral

- **Page** (`{colors.background}` #09090b dark / `{colors.background-light}` #fafafa light): the window canvas, the page host behind the cards, and the extension's body.
- **Card** (`{colors.card}` #18181b dark / `{colors.card-light}` #ffffff light): every card, table, dialog and popover surface. Dialogs use the same value as cards; in dark the sidebar panel is the same value too, and in light the sidebar takes the page value.
- **Muted** (`{colors.muted}` #27272a dark / `{colors.muted-light}` #f4f4f5 light): the tab-list track, the progress track, the selected table row, the secondary button, and the sidebar's active and hover plate.
- **Ink** (`{colors.foreground}` #fafafa dark / `{colors.foreground-light}` #09090b light): all primary text, icons at rest, and the inverted tooltip surface.
- **Muted Ink** (`{colors.muted-foreground}` #a1a1aa dark / `{colors.muted-foreground-light}` #71717a light): labels, descriptions, helper text, table placeholders such as "-", and inactive nav icons.
- **Hairline** (`{colors.border}` rgba(255,255,255,0.1) dark / `{colors.border-light}` #e4e4e7 light): the 1px edge on every card, table, list item and outline button. The desktop derives the same role by blending 10% of the foreground into the surface it sits on.
- **Input Edge** (`{colors.input}` rgba(255,255,255,0.15) dark / `{colors.input-light}` #e4e4e7 light): the border of a text field, select and outline button; in the light theme it is the same value as the hairline.
- **Ring** (`{colors.ring}` #71717a dark / `{colors.ring-light}` #a1a1aa light): the focus colour, always drawn at 50% over the surface it sits on.

### Named Rules

**The One Accent Rule.** Blue is the only accent in the system. Green and red report state and nothing else: they appear on a status dot, a status badge, a progress fill, a destructive action or an alert edge — never as a background, a heading, or decoration.

**The Tint-Not-Second-Colour Rule.** Every hover, selected, disabled and status background is the role colour mixed into the surface it sits on — 12–20% for status tints, 5–8% for hovers, 50% for disabled — never a second hue. When a state needs a colour, it is the same colour at a different strength.

## Typography

**Display Font:** Segoe UI (the desktop's figures and brand), falling back to the platform sans.
**Body Font:** Microsoft YaHei UI, with Segoe UI and system-ui behind it.
**Label/Mono Font:** Consolas, with Cascadia Mono behind it.

**Character:** One neutral interface face carries everything; size and weight do the hierarchy. The interface is Simplified Chinese, so the CJK face is the body, and the Latin face appears only where a number or the product name is set.

### Hierarchy

- **Display** (700, 20pt): the four stat-card figures and the selected task's percentage. There is no hero; these numbers are the largest type in the system.
- **Headline** (700, 13pt): a settings page title. The extension's page title is the same role at 20px/600.
- **Title** (700, 12pt): a card title — 新建下载, 任务详情, 下载历史 — and a section heading. The extension's card title is the same role at 16px/500.
- **Brand** (700, 11pt Segoe UI): the FetchDock wordmark in the sidebar, and nothing else.
- **Body** (400, 10pt, line-height 1.5 in CSS): control labels, table cells and descriptions. The extension declares 14px for the same role.
- **Label** (400, 9pt): badges, helper text, table footnotes, the nav group label, and the muted caption under a figure. The extension declares 12–13px.
- **Mono** (400, 9pt Consolas): the run log; the extension uses 13px Consolas for read-only command fields.

### Named Rules

**The One Ramp, Two Units Rule.** There is one type ramp and two renderers. Tk declares it in points (20 / 13 / 12 / 11 / 10 / 9, plus 9pt Consolas); the extension declares the same roles in px (20 / 16 / 14 / 13 / 12, with 14px body at 1.5). A new surface picks one unit and keeps the order; it does not invent a size between them.

## Layout

The desktop window is a page canvas with an 8px inset on every side. Inside it a 264px sidebar panel (12/14/12/12 padding) and the main inset plate sit side by side with an 8px gutter — the shadcn `dashboard-01` inset sidebar. The main plate stacks a site header (breadcrumb on the left, theme toggle on the right, 24px side padding, a 1px separator beneath) and a page host (24px side padding, 16px vertical). The queue page is four rows: four equal stat cards with 12px gaps, the 新建下载 and 任务详情 pair at a 3:2 column ratio with a 12px gap, the tabbed queue table, and a collapsible log row. Every settings page is a single 608px column: a title and description, then one card padded to 24px.

The extension's options page is one centred column, `min(100% − 32px, 720px)`, with 16px gaps. The resources page is a full-height grid (header, tasks panel, scrolling list, footer) with side padding that runs from 16px to 36px and a 1060px maximum list measure. Below 600px the settings rows wrap and the resource toolbar stacks.

The rhythm is 8px, with observed steps at 2, 4, 6, 8, 10, 12, 16, 20 and 24. Controls are 32px tall (28px small), table rows 36px, the table head 40px. The window opens at 1320×900 and never shrinks below 1180×760.

### Named Rules

**The Queue-Is-The-Stage Rule.** Only the queue table grows with the window; every other row is content-height. A row added to this page must not take the table's flex, or the queue stops being readable at the minimum window size.

## Elevation & Depth

There are no shadows on the desktop. Tk's rounded plates are flat: depth is a 1px hairline at 10% of the foreground plus the tonal step between page, card and muted surfaces. The extension adds exactly one shadow — the card's `0 0 0 1px` ring with a `0 1px 3px` ambient at 6% — and one state shadow, the active tab trigger's `0 1px 2px` at 12%. Focus is the only other depth device: a 3px ring at 50% of the ring colour in CSS, and on the desktop a 2px ring band drawn inside the widget's own box so it cannot be clipped by the widget bounds.

### Named Rules

**The Hairline-Not-Shadow Rule.** Depth is a border, not a drop shadow. The desktop has no shadow at all; the web has only the card's ring and ambient. A surface that needs separation reaches for a hairline or a tonal step first.

## Shapes

Two radii carry the containers: 10px for controls, inputs, tabs, tables, the alert panel and the sidebar panel; 14px for cards and the main inset plate. Small controls — 28px buttons, tab triggers, nav rows — take 8px. Status badges and progress bars are pills; checkboxes are 4px. On the desktop every rounded shape is a 9-slice image plate that keeps a 2px band outside its border, so a focus ring can be drawn inside the box Tk gives the widget; in CSS the same shapes are `border-radius`.

### Named Rules

**The Two-Radius Rule.** 10px for controls, 14px for cards, 8px for small controls, pills for status and progress, 4px for checkboxes. A new shape picks one of those five values.

## Components

### Buttons

Tactile and standard: a plate with a centred label, never a shaped or decorated control.

- **Shape:** 10px radius (8px small), 32px tall (28px small), 10px horizontal padding.
- **Primary:** Dock Blue fill, white label, no border. Hover is the same blue at 80% over the surface; disabled is the blue at 50% with a half-strength label.
- **Outline (the default button):** surface fill with a 1px input edge; hover fills with the input tint. On the desktop the bare `TButton` is this variant, because most secondary actions are.
- **Secondary:** muted fill, no border; hover mixes 5% of the foreground in.
- **Ghost:** no fill, no border; hover fills with the row-hover tint. Used for the log row and for icon buttons.
- **Destructive:** red label on a 12–20% red tint; hover raises the tint by 10 points.
- **Link:** blue text with no plate — 更换地址.
- **Focus:** a ring band at 50% of the ring colour, drawn inside the widget box.
- **Icon buttons:** square ghost buttons (32px or 28px) carrying one 16px line icon; the row-action variants paint themselves in the background of the table row they sit on.

### Inputs / Fields

- **Style:** surface fill, 1px input edge, 10px radius, 32px tall, 10px padding. Read-only fields switch to Consolas at 13px.
- **Focus:** the border becomes the ring colour and a 50% ring appears.
- **Disabled:** half strength, default cursor.
- **Select:** in the extension the native arrow is removed and replaced by a CSS-drawn chevron.

### Selection Controls

- **Checkbox:** a 16px box at 4px radius with a hairline edge; checked is a Dock Blue fill with a white tick drawn as a polyline, not a font glyph.
- **Switch:** a 32×18px track with a 16px round thumb; off is the input edge, on is Dock Blue with a white thumb, and the thumb travels in 150ms.

### Status Badges

A pill, 20px tall, 8px horizontal padding, a 12px label and a 6px dot before the text. The desktop paints a tint of the state colour (12–20%) with the state colour as the label; the extension uses an outline pill with a coloured dot. Queued, paused and cancelled take the neutral tone in both.

### Cards / Containers

- **Corner Style:** 14px.
- **Background:** the card surface, with a 1px hairline; the settings cards are padded to 24px, the queue cards to 16px, and the stat cards to 16px/12px.
- **Shadow Strategy:** none on the desktop; the ring plus ambient shadow in CSS.
- **Footer:** separated by a hairline and filled with a half-strength muted tint.

### Tabs

A muted track at 10px radius with 3px padding, holding 26px triggers at 8px radius. The active trigger takes the page background, the ink colour and a 1px/2px shadow; inactive triggers are muted ink with no fill.

### Navigation

The sidebar is a 264px panel: brand and version, the primary 新建下载 button, the queue / history / batch rows, a muted 设置 group label, the settings rows, and a bottom status row carrying a connection dot. A nav row is a 32px plate at 8px radius with a 16px icon at x=10 and the label at x=34; the active row takes the muted plate and a bold label, hover takes the same plate without the bold.

### Queue Row (signature)

A 1px-hairline table frame at 10px radius; a 40px head with 8px padding; 36px rows separated by hairlines; hover is a half-strength muted tint and the selected row is the muted surface. The row is the signature of the product: file name, a status badge with a dot, size, speed, an inline 4px stadium progress bar with the percentage right-aligned, and icon actions that belong to the selected row. Because ttk cannot draw badges or progress, the rows are painted by a canvas overlay that forwards mouse events back to the Treeview, so selection, drag-reorder and keyboard behaviour stay native.

### Dialogs

A popover surface with a 20px inset, a wrapped description, and a footer separated by a hairline. Actions sit right-aligned with the primary action on the right, cancel to its left, and an optional ghost action on the left. Enter confirms and Escape cancels.

### Tooltips

Inverted: the ink colour as the surface and the page colour as the text, at a 12px label. In CSS it is 8px-rounded with 6px/12px padding; the desktop tooltip is a plain Tk label with 8px/4px padding.

## Do's and Don'ts

### Do:

- **Do** build from the zinc ramp and the single blue primary; reach for a tint of an existing colour before adding a hue.
- **Do** keep controls at 32px (28px small), rows at 36px, the head at 40px, and the 8px spacing rhythm.
- **Do** express state with a badge and a dot and with the progress fill colour, not with a coloured row.
- **Do** give every interactive element a focus ring — 3px at 50% of the ring colour in CSS, the 2px in-box band on the desktop.
- **Do** draw icons as 16px one-pixel-stroke line shapes; the set is one stroke weight everywhere.
- **Do** give a settings page a title and a description above a single 608px card.

### Don't:

- **Don't** add a second accent colour, or use green or red for anything that is not a state signal.
- **Don't** add a drop shadow on the desktop; it has none, and the web has only the card's ring and ambient.
- **Don't** draw a custom window caption — the system caption is themed through DWM, because a self-drawn caption is washed out in light mode.
- **Don't** use a radius outside 4px, 8px, 10px, 14px and pills.
- **Don't** let a new row take the queue table's flex.
- **Don't** use emoji or unicode glyphs as icons.
