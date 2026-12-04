"""The minimal look: one typeface, a quiet neutral palette, one accent color.

Typeface: the system UI font (SF Pro on macOS, Segoe UI on Windows). It's what the
operating system itself uses, so it looks native, needs no download, and works
offline. Times use tabular figures so columns of times line up.

Palette ("paper and ink"): warm off-white canvas, white surfaces, near-black text,
one muted blue accent, and softened status colors. Borders replace shadows.
"""

from __future__ import annotations

from nicegui import ui

INK = "#1D1D1F"  # body text
MUTED = "#6E6E73"  # secondary text
LINE = "#E5E5E7"  # borders and dividers
CANVAS = "#F6F6F4"  # page background
SURFACE = "#FFFFFF"  # cards, header
ACCENT = "#3A6EA5"  # buttons, links, active tab
POSITIVE = "#2F7D4F"
WARNING = "#B7791F"
NEGATIVE = "#B83A3A"

FONT_STACK = ('-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", system-ui, Roboto, '
              '"Helvetica Neue", Arial, sans-serif')

CSS = f"""
:root {{ --ink: {INK}; --muted: {MUTED}; --line: {LINE}; --canvas: {CANVAS}; --surface: {SURFACE}; }}
body, .q-field__native, .q-btn, .q-item, .q-tab {{ font-family: {FONT_STACK}; }}
body {{ background: var(--canvas); color: var(--ink); -webkit-font-smoothing: antialiased; }}

/* Times and numbers: same font, but every digit the same width so columns line up. */
.font-mono {{ font-family: inherit; font-variant-numeric: tabular-nums; letter-spacing: 0; }}

/* Header: white bar with a hairline instead of a colored, shadowed block. */
.q-header {{ background: var(--surface) !important; color: var(--ink); box-shadow: none;
             border-bottom: 1px solid var(--line); }}

/* Cards: flat, hairline border, softer corners. */
.q-card {{ box-shadow: none; border: 1px solid var(--line); border-radius: 12px; transition: border-color .15s; }}
.q-dialog .q-card {{ border: none; border-radius: 14px; padding: 8px; box-shadow: 0 18px 50px rgba(0, 0, 0, .18); }}
.q-tooltip {{ background: #2B2B2D; border-radius: 6px; font-size: 12px; padding: 6px 9px; max-width: 320px; }}
.q-notification {{ border-radius: 8px; box-shadow: 0 6px 24px rgba(0, 0, 0, .18); }}

/* The white panel holding each tab's page: same corners and hairline as cards, roomier inside. */
.q-tab-panels {{ border-radius: 12px; border: 1px solid var(--line); overflow: hidden; }}
.q-tab-panel {{ padding: 28px 32px !important; }}

/* Collapsible sections: a thin outline like the task cards, and a quiet header row. */
.q-expansion-item {{ border: 1px solid var(--line); border-radius: 12px; }}
.q-expansion-item__container > .q-item {{ padding-left: 14px; padding-right: 14px; border-radius: 11px; }}
/* Padding goes on the inner box: the open/close animation shrinks .q-expansion-item__content's
   height to 0, and padding on that box would stay as a leftover slice, then vanish at once. */
.q-expansion-item__content {{ padding: 0 !important; }}
/* Top-level sections (Preferences, Add Event Rules): a larger header; their contents keep body size. */
.section-exp > .q-expansion-item__container > .q-item {{ font-size: 16px; font-weight: 500; }}
.q-expansion-item__content > .nicegui-expansion-content {{ padding: 4px 14px 14px; }}

/* Text fields, numbers and selects: outlined, rounded, hairline border; accent ring on focus. */
.q-field--outlined .q-field__control {{ border-radius: 8px; background: var(--surface); }}
.q-field--outlined .q-field__control:before {{ border-color: var(--line); transition: border-color .15s; }}
.q-field--outlined:hover .q-field__control:before {{ border-color: #C9C9CC; }}
.q-field--outlined.q-field--disabled .q-field__control {{ background: #FAFAF9; }}
.q-checkbox__label, .q-toggle__label {{ font-size: 14px; }}

/* Segmented toggles (Total amount / Per week): an outlined pill group, not raised buttons. */
.q-btn-toggle {{ border: 1px solid var(--line); border-radius: 8px; box-shadow: none; overflow: hidden; }}

/* Floating menus and lists (time picker, Re-plan ▾, selects): thin outline, soft shadow. */
.q-menu {{ border: 1px solid var(--line); border-radius: 8px; box-shadow: 0 6px 20px rgba(0, 0, 0, .06) !important; }}

/* Events: each day is one outlined list with hairlines between events. */
.events-day {{ border: 1px solid var(--line); border-radius: 12px; overflow: hidden; }}
.event-row {{ padding: 8px 14px; min-height: 48px; border-top: 1px solid var(--line); }}
.event-row:first-child {{ border-top: none; }}
.day-label {{ font-size: 13px; font-weight: 600; color: var(--muted); margin: 14px 0 6px 2px; }}
.plan-block {{ position: relative; }}
.plan-block::before {{ content: ""; position: absolute; left: 0; top: 8px; bottom: 8px; width: 3px;
                       border-radius: 0 3px 3px 0; background: {ACCENT}; }}

/* Phone widths: each event or plan row puts its time on its own small line, so the title gets the
   full width; the panel and tabs get tighter so every tab fits on screen. */
@media (max-width: 560px) {{
  .event-row {{ flex-wrap: wrap !important; row-gap: 0; column-gap: 8px !important; padding-top: 8px; padding-bottom: 8px; }}
  .event-row > :first-child {{ width: 100% !important; font-size: 12px; }}
  .event-row > :nth-child(2) {{ flex: 1 1 0; min-width: 0; }}
  .event-row .truncate {{ white-space: normal; }}
  /* An event's skip controls drop to their own line when the select is showing. */
  .event-row:has(.q-select:not(.hidden)) .event-controls {{ width: 100%; flex-wrap: wrap !important; row-gap: 4px; }}
  .q-tab-panel {{ padding: 20px 16px !important; }}
  .q-tab {{ padding: 0 8px; min-width: 0; }}
  .q-tabs__arrow {{ display: none; }}
}}

/* Small uppercase label above a card's main line ("Next up", "Claude suggests"). */
.eyebrow {{ font-size: 11px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }}
.next-card {{ gap: 2px; }}

/* Pills (badges): quiet gray by default; priorities and warnings get soft tints of the palette. */
.q-badge.pill {{ background: #EFEFED !important; color: var(--ink) !important; border-radius: 6px; padding: 3px 7px;
                 font-size: 11px; font-weight: 600; letter-spacing: .01em; }}
.q-badge.pill-p1 {{ background: #E3ECF6 !important; color: #24507F !important; }}
.q-badge.pill-p2 {{ background: #EAF0F7 !important; color: #34608F !important; }}
.q-badge.pill-warning {{ background: #F8EEDC !important; color: #8A5A12 !important; }}
.q-badge.pill-positive {{ background: #E3F1E8 !important; color: #23603C !important; }}
.q-badge.pill-negative {{ background: #F7E3E3 !important; color: #8E2B2B !important; }}
.q-badge {{ border-radius: 6px; }}

/* "Mark done": a quick green glow, then the task fades away (0.4 s). */
@keyframes done-glow {{
  0%   {{ box-shadow: 0 0 0 0 rgba(47, 125, 79, 0); background: var(--surface); opacity: 1; }}
  35%  {{ box-shadow: 0 0 0 4px rgba(47, 125, 79, .35); background: #EAF5EE; opacity: 1; }}
  100% {{ box-shadow: 0 0 0 6px rgba(47, 125, 79, 0); background: #EAF5EE; opacity: 0; }}
}}
.done-flash {{ animation: done-glow .4s ease-out forwards; border-color: {POSITIVE} !important; }}

/* Task cards: details on the left, action buttons on the right. On a phone-width window the
   buttons move below the details, left-aligned. (A plain media query: NiceGUI's Tailwind
   doesn't apply responsive prefixes such as sm: reliably.) */
.q-card:has(.task-row):hover {{ border-color: #D6D6D9; }}
.task-row {{ display: flex; flex-direction: row; align-items: center; gap: 8px; }}
.task-row > :first-child {{ flex: 1 1 auto; }}
.task-actions {{ margin-left: auto; flex-shrink: 0; }}
@media (max-width: 560px) {{
  .task-row {{ flex-direction: column; align-items: stretch; gap: 4px; }}
  .task-actions {{ margin-left: -8px; }}
}}

/* Now tab actions: equal-width buttons, centered, in one row; two rows of two when the panel
   is too narrow for one (a container query, so it follows the panel, not the window). */
.now-actions-box {{ container-type: inline-size; width: 100%; }}
.now-actions {{ display: grid; grid-template-columns: repeat(var(--n, 4), minmax(0, 1fr)); gap: 10px; }}
@container (max-width: 620px) {{ .now-actions {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
@container (max-width: 300px) {{ .now-actions {{ grid-template-columns: 1fr; }} }}
.now-actions > * {{ width: 100%; min-width: 0; }}
.now-actions > .q-btn-group > .q-btn:first-child {{ flex: 1 1 auto; }}
.now-actions .q-btn:not(.q-btn-dropdown__arrow-container) {{ padding-left: 12px; padding-right: 12px; }}

/* Claude chat: an outlined, rounded thread; Claude's messages on soft gray, yours in the accent
   color; no speech-bubble tails. Quasar paints a bubble with currentColor, so color sets the fill. */
.chat-thread {{ border: 1px solid var(--line); border-radius: 12px; padding: 14px; gap: 10px; min-height: 120px; }}
.chat-empty {{ margin: auto 0; text-align: center; padding: 24px 12px; }}
.chat-thread .q-message {{ max-width: 85%; }}
.chat-thread .q-message-sent {{ align-self: flex-end; }}
.chat-thread .q-message-received {{ align-self: flex-start; }}
.q-message-text {{ border-radius: 14px; padding: 8px 12px; min-height: 0; }}
.q-message-text:last-child:before {{ display: none; }}
.q-message-text--received {{ color: #F1F1EF; border-bottom-left-radius: 4px; }}
.q-message-text-content--received {{ color: var(--ink); }}
.q-message-text--sent {{ color: {ACCENT}; border-bottom-right-radius: 4px; }}
.q-message-text-content--sent {{ color: #FFFFFF; }}
.q-message-text-content p {{ margin: 0; }}
.q-message-text-content p + p, .q-message-text-content ul, .q-message-text-content ol {{ margin-top: .5em; }}
.chat-tool {{ color: var(--muted); font-size: 12px; padding-left: 4px; }}
/* The message box: a full rounded outline (not just an underline), with the send button inside. */
.chat-box .q-field__control {{ border-radius: 12px; background: var(--surface); }}
.chat-box .q-field__control:before {{ border-color: var(--line); }}
/* The send button stays inside the outline: 30px in the 40px bottom row, so 5px clear on each side,
   and it sits on the last line as the box grows. */
.chat-box .q-field__append {{ align-self: flex-end; height: 40px; padding-left: 8px; }}
.chat-send {{ background: {ACCENT}; color: #FFFFFF; width: 30px; height: 30px; min-width: 30px; min-height: 30px; }}
.chat-send .q-icon {{ font-size: 18px; }}

/* Undo popup at the bottom center, like Google Calendar's "Event deleted · Undo". */
.undo-toast {{ position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); z-index: 6000;
              background: #2B2B2D; color: #FFFFFF; border-radius: 8px; padding: 6px 8px 6px 16px;
              box-shadow: 0 6px 24px rgba(0, 0, 0, .18); font-size: 14px; animation: toast-in .18s ease-out; }}
.undo-toast .q-btn {{ color: #9CC3F0 !important; font-weight: 600; }}
@keyframes toast-in {{ from {{ opacity: 0; transform: translate(-50%, 8px); }} to {{ opacity: 1; transform: translate(-50%, 0); }} }}

/* Buttons and tabs: sentence case, no raised shadow. */
.q-btn, .q-tab__label {{ text-transform: none; letter-spacing: 0; font-weight: 500; }}
/* A button's icon and label always stay on one line. */
.q-btn {{ white-space: nowrap; }}
.q-btn__content {{ flex-wrap: nowrap; }}
.q-btn--standard, .q-btn:before {{ box-shadow: none !important; }}
.q-btn {{ transition: background-color .15s, color .15s, opacity .15s; }}
/* Icon-only actions (task cards, holds): muted until hovered. */
.q-btn.icon-action {{ color: var(--muted) !important; }}
.q-btn.icon-action:hover {{ color: {ACCENT} !important; }}
.q-btn.icon-danger:hover {{ color: {NEGATIVE} !important; }}
.q-btn--rectangle {{ border-radius: 8px; }}
/* Split buttons (Re-plan ▾): the group wraps both halves. Give it the same corners and no
   shadow, and square the halves inside it, so nothing peeks out behind them. */
.q-btn-group {{ box-shadow: none; border-radius: 8px; overflow: hidden; }}
.q-btn-group > .q-btn-item {{ border-radius: 0; }}
.q-btn-dropdown--split > .q-btn-dropdown__arrow-container {{ border-left: 1px solid rgba(255, 255, 255, .35); }}
.q-tab {{ color: var(--muted); }}
.q-tab--active {{ color: var(--ink); }}

/* Secondary text and dividers use the palette's grays. */
.text-gray-500, .text-gray-600 {{ color: var(--muted) !important; }}
.q-separator {{ background: var(--line); }}
"""


def apply() -> None:
    """Call once per page, before building it."""
    ui.colors(primary=ACCENT, secondary=MUTED, accent=ACCENT, dark=INK,
              positive=POSITIVE, negative=NEGATIVE, warning=WARNING, info=ACCENT)
    ui.add_css(CSS)
    # Every text field gets the same outlined look (the chat box and dialogs included).
    for element in (ui.input, ui.number, ui.select, ui.textarea):
        element.default_props("outlined")


# Folds a card up from its real height, so the panel around it shrinks smoothly instead of
# snapping when the card is removed. The negative margin takes back the 16px gap it leaves.
FOLD_JS = """
(() => {{
  const el = getHtmlElement({id});
  if (!el) return;
  el.style.overflow = 'hidden';
  el.animate([
    {{ height: el.offsetHeight + 'px', opacity: getComputedStyle(el).opacity }},
    {{ height: '0px', paddingTop: '0px', paddingBottom: '0px', marginTop: '-16px', borderWidth: '0px', opacity: 0 }}
  ], {{ duration: {ms}, easing: 'cubic-bezier(.4, 0, .2, 1)', fill: 'forwards' }});
}})();
"""
