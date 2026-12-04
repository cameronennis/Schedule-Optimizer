"""The app window (NiceGUI). Pages: Now, Tasks, Events, Preferences, plus first-run setup.

NiceGUI runs a small local web server (FastAPI) and draws these pages with Vue;
pywebview shows them in a native window. Each button handler is a Python function
that reads or writes the database through `store`, then refreshes the affected list.
Slow work (solving, Google calls) runs in a worker thread with `run.io_bound` so
the window stays responsive.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

from nicegui import run, ui

from . import (changes, claude_api, claude_tools, clipboard, db, desktop_setup, fmt, google_auth,
               optimizer_cal, store, theme)
from .calendar_sync import CalendarsNotChosen, busy_events, busy_events_if_connected, connect
from .domain import SKIP_FOR_CHOICES, EventInput, Plan, TimeOfDay, skip_for_short
from .gcal import list_calendars
from .tables import EffortMode, Task, TaskStatus

# Single-user desktop app: small in-memory UI state. The plan itself lives in the database
# (PlanBlock and LastSolve), so solves from the Claude Desktop helper show up here too.
STATE: dict = {"plan": None, "events": [], "error": None, "solved_at": None}
CHAT = claude_api.Chat()  # API-key mode conversation, kept until "New chat"

PRIORITY_LABELS = {1: "1 · top", 2: "2", 3: "3 · normal", 4: "4", 5: "5 · low"}
SKIP_FOR_HELP = ("Choose which task priority makes skipping worth it. With “priority 1–2,” the planner skips "
                 "only when that's the only way to fit priority 1 or 2 work.")
EVENT_RULES_HELP = ("Name events that are skippable instead of being hard blocks in your schedule. For example, "
                    "give “Lecture” the rule “priority 1–2.” When a priority 1 or 2 task can't fit before its "
                    "deadline any other way, the planner may place the task during the lecture. The planner won't "
                    "skip it for priority 3–5 tasks. You can also set the rule per-entry in Upcoming Events.")
WHEN_LABELS = {t.value: t.value.capitalize() for t in TimeOfDay}


def tz():
    with db.session() as s:
        return store.local_tz(store.get_prefs(s))


def fmt_minutes(m: int) -> str:
    h, mm = divmod(int(m), 60)
    if not h:
        return f"{mm} min"
    return f"{h} h {mm} min" if mm else f"{h} h"


def notify_error(e: Exception) -> None:
    msg = e.args[0] if isinstance(e, KeyError) and e.args else str(e)
    ui.notify(msg, type="negative", multi_line=True)


# ---- small reusable inputs -------------------------------------------------------------


def _time_menu(field) -> None:
    """A scrollable list of times (every 15 minutes) under a time field, instead of a clock face."""
    with field, ui.menu().props("no-parent-event max-height=260px fit") as menu:  # anchored to the field
        for label in fmt.time_options():
            ui.item(label, on_click=lambda v=label: (field.set_value(v), menu.close())).props("dense")
    with field.add_slot("append"):
        ui.icon("schedule").on("click", menu.open).classes("cursor-pointer")


class DateTimeInput:
    """A date field (MM-DD-YYYY, with a calendar) and a time field (9:30 AM, with a list).

    With no time entered, a deadline means the end of that day and a start means its beginning.
    """

    def __init__(self, label: str, value: datetime | None, zone, end_of_day: bool, marker: str):
        self.zone, self.end_of_day = zone, end_of_day
        local = value.astimezone(zone) if value else None
        with ui.row().classes("items-center gap-2 no-wrap"):
            with ui.input(f"{label} date", value=fmt.date_text(local) if local else "",
                          placeholder="MM-DD-YYYY").props("stack-label").classes("w-40") \
                    .mark(f"{marker}-date") as self.date:
                with ui.menu().props("no-parent-event") as menu:
                    ui.date(mask="MM-DD-YYYY").bind_value(self.date)
                with self.date.add_slot("append"):
                    ui.icon("edit_calendar").on("click", menu.open).classes("cursor-pointer")
            self.time = ui.input("Time", value=fmt.clock(local) if local else "",
                                 placeholder="end of day" if end_of_day else "start of day") \
                .props("stack-label").classes("w-32").mark(f"{marker}-time")
            _time_menu(self.time)
            ui.button(icon="close", on_click=lambda: (self.date.set_value(""), self.time.set_value(""))) \
                .props("flat dense round").tooltip("Clear")

    def get(self) -> datetime | None:
        d = (self.date.value or "").strip()
        if not d:
            return None
        the_day = fmt.parse_date(d)
        t = (self.time.value or "").strip()
        clock = fmt.parse_clock(t) if t else time(0)
        if not t and self.end_of_day:
            the_day += timedelta(days=1)  # midnight at the end of that day
        return datetime.combine(the_day, clock, tzinfo=self.zone)


def time_input(label: str, value: time, marker: str):
    inp = ui.input(label, value=fmt.clock(value)).classes("w-44").mark(marker)
    _time_menu(inp)
    return inp


def parse_clock(text: str) -> time:
    return fmt.parse_clock(text)


# ---- preferences form (used by setup and the Preferences tab) --------------------------


class PrefsForm:
    def __init__(self, advanced: bool = True):
        with db.session() as s:
            p = store.get_prefs(s)
        with ui.row().classes("gap-4 items-end"):
            self.awake_start = time_input("Wake up", p.awake_start, "pref-awake-start")
            self.awake_end = time_input("Stop working by", p.awake_end, "pref-awake-end")
        with ui.row().classes("gap-4 items-end"):
            self.focus = ui.number("Max focus per day", value=p.max_focus_minutes_per_day / 60, min=0.5, max=16,
                                   step=0.5, suffix="h").classes("w-44").mark("pref-focus")
            self.buffer = ui.number("Buffer between blocks", value=p.buffer_minutes, min=0, max=60, step=5,
                                    suffix="min").classes("w-44").mark("pref-buffer")
            self.horizon = ui.number("Plan ahead", value=p.horizon_days, min=1, max=28, step=1,
                                     suffix="days").classes("w-36").mark("pref-horizon")
        self.weights = None
        if advanced:
            with ui.expansion("Advanced: Scoring Weights (Points)").classes("w-full"):
                ui.label("Task value in points per hour: priority 1 = 10, 2 = 8, 3 = 6, 4 = 4, 5 = 2.") \
                    .classes("text-sm text-gray-500")
                with ui.row().classes("gap-4"):
                    self.weights = {
                        "chunk_cost": ui.number("Cost per block", value=p.chunk_cost, step=0.5, min=0),
                        "ideal_deviation_per_hour": ui.number("Per hour off ideal length",
                                                              value=p.ideal_deviation_per_hour, step=0.5, min=0),
                        "time_of_day_bonus_per_hour": ui.number("Preferred time bonus per hour",
                                                                value=p.time_of_day_bonus_per_hour, step=0.5, min=0),
                        "stability_per_hour": ui.number("Re-plan: per hour a block stays put",
                                                        value=p.stability_per_hour, step=0.5, min=0),
                    }

    def save(self) -> bool:
        try:
            changes = dict(
                awake_start=parse_clock(self.awake_start.value),
                awake_end=parse_clock(self.awake_end.value),
                max_focus_minutes_per_day=round(float(self.focus.value or 0) * 60),
                buffer_minutes=int(self.buffer.value or 0),
                horizon_days=int(self.horizon.value or 7),
            )
            if self.weights:
                changes |= {k: float(v.value or 0) for k, v in self.weights.items()}
            with db.session() as s:
                store.update_prefs(s, **changes)
        except ValueError as e:
            notify_error(e)
            return False
        return True


# ---- Google sign-in and calendar choice -----------------------------------------------


async def sign_in(after=None) -> None:
    n = ui.notification("Finish signing in with Google in your browser…", spinner=True, timeout=None)
    try:
        await run.io_bound(google_auth.get_credentials, True)
        n.message, n.type, n.spinner, n.timeout = "Signed in with Google.", "positive", False, 3
    except Exception as e:  # noqa: BLE001  (show any sign-in failure to the user)
        n.dismiss()
        notify_error(e)
        return
    if after:
        after()


async def load_calendars():
    service = await run.io_bound(connect, False)
    return await run.io_bound(list_calendars, service)


def load_later(build) -> None:
    """Run an async builder right after the page renders, so slow calls don't block it."""
    container = ui.column().classes("w-full gap-1")

    async def fill() -> None:
        with container:
            await build()

    ui.timer(0, fill, once=True)


@ui.refreshable
def calendar_picker() -> None:
    load_later(_calendar_picker)


async def _calendar_picker() -> None:
    """Checkboxes for which calendars block time. Saves on every change."""
    if not google_auth.is_signed_in():
        ui.label("Sign in with Google to choose calendars.").classes("text-gray-500")
        ui.button("Sign in with Google", icon="login",
                  on_click=lambda: sign_in(calendar_picker.refresh)).mark("sign-in")
        return
    spinner = ui.spinner()
    try:
        calendars = await load_calendars()
    except Exception as e:  # noqa: BLE001
        spinner.delete()
        ui.label(f"Couldn't load calendars: {e}").classes("text-negative")
        return
    spinner.delete()
    with db.session() as s:
        prefs = store.get_prefs(s)
        chosen = set(prefs.busy_calendars)
    calendars = [c for c in calendars if c.id != prefs.optimizer_calendar_id]
    if not chosen:  # suggest calendars you own or can edit
        chosen = {c.id for c in calendars if c.access_role in ("owner", "writer")}
        with db.session() as s:
            store.update_prefs(s, busy_calendars=sorted(chosen))

    def toggle(cal_id: str, on: bool) -> None:
        with db.session() as s:
            current = set(store.get_prefs(s).busy_calendars)
            current = current | {cal_id} if on else current - {cal_id}
            store.update_prefs(s, busy_calendars=sorted(current))

    ui.label("Events on checked calendars block time; others are ignored.").classes("text-sm text-gray-500")
    for c in calendars:
        label = c.name + (" (primary)" if c.primary else "")
        ui.checkbox(label, value=c.id in chosen, on_change=lambda e, cid=c.id: toggle(cid, e.value))


# ---- Now -------------------------------------------------------------------------------


def _use_google() -> bool:
    if not google_auth.is_signed_in():
        return False
    with db.session() as s:
        return bool(store.get_prefs(s).busy_calendars)


def _solve(use_google: bool, seconds: float | None = None) -> tuple[Plan, list[EventInput]]:
    with db.session() as s:
        now = datetime.now(store.local_tz(store.get_prefs(s)))
        events = busy_events(s, now) if use_google else []
        events = store.apply_event_settings(s, events)
        return store.plan_now(s, events, now, seconds=seconds), events


async def replan(seconds: float | None = None) -> None:
    STATE["error"] = None
    n = ui.notification(f"Planning for up to {seconds:g} s…" if seconds else "Planning…", spinner=True, timeout=None)
    try:
        plan, events = await run.io_bound(_solve, _use_google(), seconds)
        STATE.update(plan=plan, events=events, solved_at=datetime.now())
        n.dismiss()
        if plan.status not in ("OPTIMAL", "FEASIBLE"):
            ui.notify(f"No plan found ({plan.status}).", type="warning")
    except CalendarsNotChosen:
        n.dismiss()
        STATE["error"] = "Choose which calendars block time in Preferences, or sign out to plan offline."
    except Exception as e:  # noqa: BLE001
        n.dismiss()
        STATE["error"] = f"Planning failed: {e}"
    now_view.refresh()


def _approve(write_to_google: bool):
    with db.session() as s:
        service = connect(interactive=False) if write_to_google else None
        return optimizer_cal.approve_and_sync(s, service)


async def approve() -> None:
    to_google = google_auth.is_signed_in()
    n = ui.notification("Approving…" + (" and writing to your Optimizer calendar" if to_google else ""),
                        spinner=True, timeout=None)
    try:
        count, result = await run.io_bound(_approve, to_google)
    except Exception as e:  # noqa: BLE001
        n.dismiss()
        notify_error(e)
        now_view.refresh()
        return
    n.dismiss()
    if not count and result:
        ui.notify(f"Optimizer calendar updated: {result.inserted} added, {result.deleted} removed, "
                  f"{result.kept} unchanged.", type="positive")
    elif not count:
        ui.notify("Nothing to approve.")
    elif result:
        ui.notify(f"Approved {count} blocks. Optimizer calendar: {result.inserted} added, "
                  f"{result.deleted} removed, {result.kept} unchanged.", type="positive")
    else:
        ui.notify(f"Approved {count} blocks (offline, so nothing was written to Google).", type="positive")
    now_view.refresh()


def open_log_dialog(task_id: int | None = None) -> None:
    with db.session() as s:
        tasks = store.list_tasks(s)
    if not tasks:
        ui.notify("Add a task first.")
        return
    with ui.dialog() as dialog, ui.card().classes("w-96"):
        ui.label("Log Progress").classes("text-lg font-medium")
        task = ui.select({t.id: t.title for t in tasks}, label="Task",
                         value=task_id or tasks[0].id).classes("w-full").mark("log-task")
        minutes = ui.number("Minutes worked", value=30, min=5, step=5).classes("w-full").mark("log-minutes")
        note = ui.input("Note (optional)").classes("w-full")

        def save() -> None:
            try:
                with db.session() as s:
                    zone = store.local_tz(store.get_prefs(s))
                    m = int(minutes.value or 0)
                    store.log_progress(s, int(task.value), m, datetime.now(zone) - timedelta(minutes=m), note.value)
            except (ValueError, KeyError) as e:
                notify_error(e)
                return
            dialog.close()
            ui.notify(f"Logged {m} min.", type="positive")
            tasks_view.refresh()
            now_view.refresh()

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dialog.close).props("flat")
            ui.button("Log", on_click=save).mark("log-save")
    dialog.open()


@ui.refreshable
def now_view() -> None:
    zone = tz()
    now = datetime.now(zone)
    with db.session() as s:
        blocks = store.upcoming_blocks(s, now)
        has_proposed = bool(store.proposed_blocks(s))
        can_approve = has_proposed or store.has_unapproved_solve(s)
        titles = {t.id: t.title for t in store.list_tasks(s, include_done=True)}
        holds = store.list_holds(s, now)

    # The actions sit in an even grid: one row of equal-width buttons, or two rows of two when
    # the window is narrow (see .now-actions in theme.py). Labels never wrap inside a button.
    show_chat = desktop_setup.is_configured()
    with ui.element("div").classes("now-actions-box"):
        with ui.element("div").classes("now-actions").style(f"--n: {4 if show_chat else 3}"):
            with ui.dropdown_button("Re-plan", icon="auto_awesome", split=True, auto_close=True,
                                    on_click=lambda: replan()).mark("replan"):
                ui.item(f"Re-plan, run longer ({store.LONG_SOLVE_SECONDS:g} s)",
                        on_click=lambda: replan(store.LONG_SOLVE_SECONDS)).mark("replan-long")
            ui.button("Approve plan", icon="check", on_click=approve).mark("approve") \
                .props("" if can_approve or holds else "disable") \
                .tooltip("Saves this plan and writes it, with any breaks, to your Optimizer calendar")
            ui.button("Log progress", icon="timer", on_click=lambda: open_log_dialog()).props("outline") \
                .mark("log")
            if show_chat:
                ui.button("Claude chat", icon="chat", on_click=start_claude_chat).props("outline") \
                    .tooltip("Start a Claude chat: copies the message to paste into Claude Desktop")
    if not _use_google():
        with ui.row().classes("items-center gap-2 no-wrap").mark("calendar-offline"):
            ui.icon("warning", color="warning")
            ui.label("Not connected to Google Calendar, so plans don't include your events.") \
                .classes("text-warning text-sm")

    if STATE["error"]:
        ui.label(STATE["error"]).classes("text-negative")

    current = next((b for b in blocks if b.start <= now < b.end), None)
    upcoming = next((b for b in blocks if b.start > now), None)
    with ui.card().classes("w-full next-card"):
        if current:
            ui.label("Right now").classes("eyebrow")
            ui.label(titles.get(current.task_id, "?")).classes("text-xl font-medium")
            ui.label(f"until {fmt.clock(current.end.astimezone(zone))}").classes("text-gray-600")
        elif upcoming:
            ui.label("Next up").classes("eyebrow")
            ui.label(titles.get(upcoming.task_id, "?")).classes("text-xl font-medium")
            ui.label(f"{fmt.day(upcoming.start.astimezone(zone))}, "
                     f"{fmt.span(upcoming.start.astimezone(zone), upcoming.end.astimezone(zone))}") \
                .classes("text-gray-600")
        else:
            ui.label("Nothing planned yet. Add tasks, then press Re-plan.").classes("text-gray-500")

    row = None
    with db.session() as s:
        row = store.last_solve(s)
        pending = changes.pending(s)
    for p in pending:
        proposal_card(p)

    if row:
        with ui.row().classes("gap-4 text-sm text-gray-600 items-center"):
            by = {"claude-desktop": " by Claude Desktop", "api": " by Claude"}.get(row.source, "")
            ui.label(f"{row.objective_points:.1f} points · solved {fmt.when(row.solved_at.astimezone(zone))}{by}")
            if row.status == "OPTIMAL":
                ui.badge("optimal", color=None).classes("pill pill-positive") \
                    .tooltip("The solver proved no better plan exists")
            elif row.status == "FEASIBLE":
                with ui.row().classes("items-center gap-1").mark("not-optimal"):
                    ui.badge("not fully optimized", color=None).classes("pill pill-warning") \
                        .tooltip(f"The solver stopped at its time limit ({row.wall_seconds:.0f} s) before "
                                 "proving this is the best plan")
                    ui.button(f"Keep optimizing ({store.LONG_SOLVE_SECONDS:g} s)",
                              on_click=lambda: replan(store.LONG_SOLVE_SECONDS)).props("flat dense") \
                        .mark("optimize-longer")
            else:
                ui.badge(row.status.lower(), color=None).classes("pill pill-negative")
            for e in row.events:
                if e["skippable"] and not e["attend"]:
                    ui.label(f"Skips “{e['title']}” ({fmt.when(datetime.fromisoformat(e['start']).astimezone(zone))}, "
                             f"for {skip_for_short(e.get('skip_for') or 5)} work)").classes("text-warning")
        conflicts = {c["task_id"]: c for c in row.conflicts}
        for task_id, mins in row.unmet.items():
            name = titles.get(int(task_id.split("@")[0]), task_id)
            with ui.row().classes("items-center gap-2"):
                ui.label(f"Unmet: {name} · {fmt_minutes(mins)}").classes("text-negative text-sm")
                if task_id in conflicts:
                    with ui.expansion("Why?").props("dense").classes("text-sm").mark(f"why-{task_id}"):
                        ui.label(claude_tools.conflict_text(conflicts[task_id])).classes("text-sm max-w-2xl")

    # Holds come from the database, so a new break shows up before the next solve.
    events = [e for e in store.solve_events(row) if e.end > now and not e.id.startswith("hold:")]
    events += [EventInput(f"hold:{h.id}", h.title, h.start, h.end) for h in holds]
    items = [("block", b.start, b.end, b) for b in blocks]
    items += [("event", e.start, e.end, e) for e in events]
    items.sort(key=lambda x: x[1])
    status = "Proposed Plan" if has_proposed else ("Approved Plan" if blocks else ("Holds" if holds else ""))
    if status:
        ui.label(status).classes("text-lg font-medium mt-2")
    day = None
    group = None
    plan_list = ui.column().classes("w-full gap-0")
    skipped = {e["id"] for e in (row.events if row else []) if e["skippable"] and not e["attend"]}
    for kind, start, end, obj in items:
        s_local, e_local = start.astimezone(zone), end.astimezone(zone)
        if s_local.date() != day:  # each day is one outlined list, like the Events tab
            day = s_local.date()
            with plan_list:
                ui.label(f"{s_local:%A, %B} {s_local.day}").classes("day-label")
                group = ui.column().classes("events-day w-full gap-0")
        with group, ui.row().classes(f"event-row plan-{kind if kind == 'block' else 'event'} w-full items-center "
                                     "gap-3 no-wrap"):
            ui.label(fmt.span(s_local, e_local)).classes("w-36 shrink-0 font-mono text-sm text-gray-600")
            if kind == "block":
                ui.label(titles.get(obj.task_id, "?")).classes("font-medium truncate")
                pts = sum(obj.score.values()) if obj.score else 0
                ui.label(f"{fmt_minutes((end - start).seconds // 60)} · {pts:+.1f} pts") \
                    .classes("text-sm text-gray-500 ml-auto shrink-0")
            elif obj.id.startswith("hold:"):
                ui.icon("coffee", size="18px").classes("text-gray-500")
                ui.label(obj.title).classes("text-gray-600 truncate")
                ui.badge("hold", color=None).classes("pill")
                ui.button(color=None, icon="close", on_click=lambda hid=int(obj.id[5:]): remove_hold(hid)) \
                    .props("flat round dense").classes("icon-action ml-auto").tooltip("Remove this hold")
            else:
                ui.label(obj.title).classes("text-gray-600 truncate" + (" line-through" if obj.id in skipped else ""))
                if obj.skippable:
                    label = "skipped" if obj.id in skipped else f"skippable · {skip_for_short(obj.skip_for or 5)}"
                    ui.badge(label, color=None) \
                        .classes("pill ml-auto shrink-0" + (" pill-warning" if obj.id in skipped else ""))


def remove_hold(hold_id: int) -> None:
    with db.session() as s:
        try:
            store.delete_hold(s, hold_id)
        except KeyError:
            pass
    ui.notify("Hold removed. Re-plan to use the time, then Approve plan to update your calendar.")
    now_view.refresh()


# ---- Claude proposals ------------------------------------------------------------------


def _minutes_text(unmet: dict) -> str:
    return ", ".join(f"{k} {fmt_minutes(v)}" for k, v in unmet.items()) or "none"


def proposal_card(p) -> None:
    prev = p.preview or {}
    with ui.card().classes("w-full border-l-4 border-primary").mark(f"proposal-{p.id}"):
        ui.label("Claude suggests").classes("eyebrow")
        ui.label(p.summary).classes("font-medium")
        for d in prev.get("changes", []):
            ui.label(f"• {d}").classes("text-sm")
        before, after = prev.get("before", {}), prev.get("after", {})
        if before.get("unmet") != after.get("unmet"):
            ui.label(f"Unmet: {_minutes_text(before.get('unmet', {}))} → {_minutes_text(after.get('unmet', {}))}") \
                .classes("text-sm text-gray-600")
        if before.get("skipped_events") != after.get("skipped_events"):
            ui.label(f"Skipped events: {', '.join(before.get('skipped_events', [])) or 'none'} → "
                     f"{', '.join(after.get('skipped_events', [])) or 'none'}").classes("text-sm text-gray-600")
        if prev.get("blocks_changed"):
            ui.label(f"{prev['blocks_changed']} blocks move").classes("text-sm text-gray-600")
        with ui.row():
            ui.button("Apply", icon="check", on_click=lambda pid=p.id: apply_proposal(pid)).mark(f"apply-{p.id}")
            ui.button("Dismiss", on_click=lambda pid=p.id: dismiss_proposal(pid)).props("flat") \
                .mark(f"dismiss-{p.id}")


def _apply(proposal_id: int):
    with db.session() as s:
        now = datetime.now(store.local_tz(store.get_prefs(s)))
        events, _note = busy_events_if_connected(s, now)
        return changes.apply_proposal(s, proposal_id, events, now)


async def apply_proposal(proposal_id: int) -> None:
    n = ui.notification("Applying and re-planning…", spinner=True, timeout=None)
    try:
        done, plan = await run.io_bound(_apply, proposal_id)
    except Exception as e:  # noqa: BLE001
        n.dismiss()
        notify_error(e)
        return
    n.dismiss()
    ui.notify("Applied. Review the new plan, then Approve plan.", type="positive")
    refresh_all()


def dismiss_proposal(proposal_id: int) -> None:
    with db.session() as s:
        try:
            changes.dismiss_proposal(s, proposal_id)
        except (KeyError, ValueError) as e:
            notify_error(e)
    refresh_all()


def refresh_all() -> None:
    now_view.refresh()
    tasks_view.refresh()
    chat_view.refresh()


# ---- Claude tab ------------------------------------------------------------------------


def _send_chat(text: str) -> None:
    def now_fn():
        with db.session() as s:
            return datetime.now(store.local_tz(store.get_prefs(s)))

    claude_api.send(CHAT, text, db.session, now_fn)


@ui.refreshable
def chat_view() -> None:
    has_key = claude_api.has_key()
    with ui.row().classes("w-full items-center justify-between"):
        ui.label("Chat with Claude").classes("text-lg font-medium")
        new_chat_slot = ui.row()  # "New chat" goes here once we know a key is set
    note = ui.label("").classes("text-sm text-gray-500").mark("chat-note")
    if not has_key:
        note.text = ("Add an API key in Preferences › Natural Language Input to chat here. "
                     "Everything else works without it.")
    # The conversation sits in an outlined, rounded panel like the rest of the app.
    with ui.column().classes("chat-thread w-full"):
        if not CHAT.log:
            ui.label("Ask Claude to change your plan, for example to lighten an afternoon or fit in a "
                     "break. It proposes changes, and you apply them.").classes("text-sm text-gray-500 chat-empty")
        for role, text in CHAT.log:
            if role == "user":
                ui.chat_message(text, sent=True).classes("chat-you")
            elif role == "claude":
                with ui.chat_message().classes("chat-claude"):
                    ui.markdown(text)
            elif role == "tool":
                with ui.row().classes("items-center gap-1 chat-tool"):
                    ui.icon("build", size="14px")
                    ui.label(text)
            else:
                with ui.row().classes("items-center gap-1 no-wrap text-negative text-sm"):
                    ui.icon("error_outline", size="16px")
                    ui.label(text)
        with db.session() as s:
            mine = [p for p in changes.pending(s) if p.id in CHAT.proposals]
        for p in mine:
            proposal_card(p)
    box = ui.textarea(placeholder="e.g. “I'm exhausted, lighten my afternoon”") \
        .props("outlined autogrow dense").classes("w-full chat-box").mark("chat-input")

    async def send() -> None:
        text = (box.value or "").strip()
        if not text:
            return
        if not await run.io_bound(claude_api.reachable):
            note.text = "You're offline, so Claude can't answer right now. Everything else still works."
            return
        box.value = ""
        n = ui.notification("Claude is thinking…", spinner=True, timeout=None)
        try:
            await run.io_bound(_send_chat, text)
        except (claude_api.CapReached, claude_api.NoKey) as e:
            CHAT.log.append(("error", str(e)))
        except Exception as e:  # noqa: BLE001 (network, bad key, …)
            CHAT.log.append(("error", f"Couldn't reach Claude: {e}"))
        n.dismiss()
        refresh_all()

    with box.add_slot("append"):
        send_btn = ui.button(icon="arrow_upward", on_click=send).props("round dense unelevated") \
            .classes("chat-send").mark("chat-send")
    if not has_key:
        box.disable()
        send_btn.disable()
    else:
        async def check_online() -> None:
            if not await run.io_bound(claude_api.reachable):
                note.text = "You're offline, so Claude can't answer right now. Everything else still works."
                box.disable()
                send_btn.disable()

        ui.timer(0, check_online, once=True)

        def new_chat() -> None:
            CHAT.messages.clear()
            CHAT.log.clear()
            CHAT.proposals.clear()
            chat_view.refresh()

        with new_chat_slot:
            ui.button("New chat", icon="add", on_click=new_chat).props("flat dense")

    with ui.expansion("Claude Desktop Chat Input").classes("w-full text-sm text-gray-600 mt-4") \
            .mark("claude-desktop-section"):
        if desktop_setup.is_configured():
            ui.label("Start a chat in Claude Desktop that can use Schedule Optimizer.").classes("text-sm text-gray-500")
            ui.button("Start a Claude chat", icon="chat", on_click=start_claude_chat).mark("chat-tab-start")
        else:
            ui.label("Set up Claude Desktop in Preferences › Natural Language Input to use it with your Claude "
                     "plan.").classes("text-sm text-gray-500")


# ---- Tasks -----------------------------------------------------------------------------


def open_task_dialog(task: Task | None = None) -> None:
    zone = tz()
    t = task or Task(title="", total_minutes=60)
    with ui.dialog() as dialog, ui.card().classes("w-[36rem]"):
        ui.label("Edit Task" if task else "New Task").classes("text-lg font-medium")
        title = ui.input("Title", value=t.title).classes("w-full").mark("task-title")
        mode = ui.toggle({"total": "Total amount", "weekly": "Per week"}, value=t.effort_mode.value) \
            .mark("task-mode")
        # Editing shows the full amount, not what's left.
        minutes = (t.weekly_minutes if t.effort_mode == EffortMode.WEEKLY else t.total_minutes) or 60
        hours = ui.number("Hours", value=round(minutes / 60, 2), min=0.25, step=0.25, suffix="h") \
            .classes("w-40").mark("task-hours")
        priority = ui.select(PRIORITY_LABELS, label="Priority", value=t.priority).classes("w-40").mark("task-priority")
        with ui.column().classes("gap-0").bind_visibility_from(mode, "value", value="total"):
            deadline = DateTimeInput("Deadline", t.deadline, zone, True, "task-deadline")
        when = ui.select(WHEN_LABELS, label="Preferred time of day", value=t.time_of_day.value).classes("w-56")
        with ui.expansion("More Options").classes("w-full"):
            start = DateTimeInput("Can't start before", t.earliest_start, zone, False, "task-start")
            with ui.row():
                min_b = ui.number("Shortest block", value=t.min_block, min=5, step=5, suffix="min").classes("w-36")
                ideal_b = ui.number("Ideal block", value=t.ideal_block, min=5, step=5, suffix="min").classes("w-36")
                max_b = ui.number("Longest block", value=t.max_block, min=5, step=5, suffix="min").classes("w-36")
            notes = ui.textarea("Notes", value=t.notes).classes("w-full")

        def save() -> None:
            try:
                start_dt = start.get()
                weekly = mode.value == "weekly"
                fields = dict(
                    title=(title.value or "").strip(),
                    effort_mode=EffortMode(mode.value),
                    total_minutes=None if weekly else round(float(hours.value or 0) * 60),
                    weekly_minutes=round(float(hours.value or 0) * 60) if weekly else None,
                    priority=int(priority.value),
                    deadline=None if weekly else deadline.get(),
                    earliest_start=start_dt,
                    time_of_day=TimeOfDay(when.value),
                    min_block=int(min_b.value or 30), ideal_block=int(ideal_b.value or 90),
                    max_block=int(max_b.value or 120), notes=notes.value or "",
                )
                with db.session() as s:
                    if task:
                        store.update_task(s, task.id, **fields)
                    else:
                        store.add_task(s, **fields)
            except (ValueError, KeyError) as e:
                notify_error(e)
                return
            dialog.close()
            ui.notify("Task saved. Press Re-plan on the Now tab to update the plan.", type="positive")
            tasks_view.refresh()

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dialog.close).props("flat")
            ui.button("Save", on_click=save).mark("task-save")
    dialog.open()


def _task_action(task_id: int, action: str) -> None:
    with db.session() as s:
        if action == "done":
            store.update_task(s, task_id, status=TaskStatus.DONE)
        elif action == "pause":
            store.update_task(s, task_id, status=TaskStatus.PAUSED)
        elif action == "resume":
            store.update_task(s, task_id, status=TaskStatus.ACTIVE)
        elif action == "delete":
            store.delete_task(s, task_id)
    tasks_view.refresh()


UNDO_SECONDS = 10
DONE_FLASH_SECONDS = 0.4  # matches the .done-flash animation in theme.py
COLLAPSE_SECONDS = 0.25  # the card folding up afterward (theme.FOLD_JS)


async def fold_away(card) -> None:
    """Fold a card up smoothly; returns once it's flat, so removing it doesn't snap."""
    ui.run_javascript(theme.FOLD_JS.format(id=card.id, ms=int(COLLAPSE_SECONDS * 1000)))
    await asyncio.sleep(COLLAPSE_SECONDS + 0.03)
TOAST_AREAS: dict[str, object] = {}  # client id → the page's popup area (outside any refreshable)


def show_undo_toast(message: str, undo) -> None:
    """A popup at the bottom with an Undo button, gone after UNDO_SECONDS (or a newer popup)."""
    area = TOAST_AREAS.get(ui.context.client.id)
    if area is None:
        return
    area.clear()
    with area:
        with ui.row().classes("undo-toast items-center gap-4 no-wrap").mark("undo-toast") as toast:
            ui.label(message).mark("undo-message")

            def do_undo() -> None:
                area.clear()
                undo()

            ui.button("Undo", on_click=do_undo).props("flat dense").mark("undo-action")

        def expire() -> None:
            if not toast.is_deleted:
                area.clear()

        ui.timer(UNDO_SECONDS, expire, once=True)


async def mark_done(task_id: int, card) -> None:
    """A green glow and fade (0.4 s), then the task is marked done, with Undo."""
    card.classes(add="done-flash")  # glow and fade
    await asyncio.sleep(DONE_FLASH_SECONDS)
    await fold_away(card)
    with db.session() as s:
        task = s.get(Task, task_id)
        if task is None:
            return
        before, title = task.status, task.title
    _task_action(task_id, "done")
    now_view.refresh()

    def undo() -> None:
        with db.session() as s:
            store.update_task(s, task_id, status=before)
        tasks_view.refresh()
        now_view.refresh()

    show_undo_toast(f"Marked “{title}” done", undo)


async def delete_task(task_id: int, card=None) -> None:
    """Fold the card away, delete, and offer Undo in the popup."""
    if card is not None:
        await fold_away(card)
    with db.session() as s:
        try:
            snap = store.delete_task_with_undo(s, task_id)
        except KeyError:
            return
    tasks_view.refresh()
    now_view.refresh()

    def undo() -> None:
        with db.session() as s:
            store.restore_task(s, snap)
        tasks_view.refresh()
        now_view.refresh()

    show_undo_toast(f"Deleted “{snap['task']['title']}”", undo)


@ui.refreshable
def tasks_view() -> None:
    zone = tz()
    now = datetime.now(zone)
    with ui.row().classes("items-center gap-2"):
        ui.button("Add task", icon="add", on_click=lambda: open_task_dialog()).mark("add-task")
        show_done = ui.switch("Show done", value=STATE.get("show_done", False),
                              on_change=lambda e: (STATE.update(show_done=e.value), tasks_view.refresh()))
    with db.session() as s:
        tasks = store.list_tasks(s, include_done=show_done.value)
        left = {t.id: store.remaining_minutes(s, t, now, zone) for t in tasks}
    if not tasks:
        ui.label("No tasks yet. Add one to get started.").classes("text-gray-500 mt-4")
        return
    for t in tasks:
        with ui.card().classes("w-full").mark(f"task-{t.id}") as card:
            # Details on the left, actions on the right; on a phone-width window the actions move below
            # (the .task-row rule in theme.py).
            with ui.element("div").classes("task-row w-full"):
                with ui.column().classes("gap-0 min-w-0").mark(f"details-{t.id}"):
                    ui.label(t.title).classes("text-base font-medium" + (" line-through" if t.status == TaskStatus.DONE else ""))
                    ui.badge(f"Priority {t.priority}", color=None).classes(f"pill pill-p{t.priority} self-start my-1")
                    lines = []
                    if t.effort_mode == EffortMode.WEEKLY:
                        lines.append(f"{fmt_minutes(left[t.id])} left this week")
                    else:
                        lines.append(f"{fmt_minutes(left[t.id])} left")
                    if t.deadline:
                        lines.append(f"Due {fmt.deadline(t.deadline.astimezone(zone))}")
                    if t.time_of_day != TimeOfDay.ANY:
                        lines.append(f"Prefers {t.time_of_day.value}s")  # mornings, afternoons, evenings
                    if t.status != TaskStatus.ACTIVE:
                        lines.append(t.status.value.capitalize())
                    for line in lines:
                        ui.label(line).classes("text-sm text-gray-500 leading-snug")
                with ui.row().classes("task-actions gap-0 no-wrap").mark(f"actions-{t.id}"):
                    ui.button(color=None, icon="timer", on_click=lambda tid=t.id: open_log_dialog(tid)) \
                        .props("flat round").classes("icon-action") \
                        .tooltip("Log progress")
                    ui.button(color=None, icon="edit", on_click=lambda task=t: open_task_dialog(task)) \
                        .props("flat round").classes("icon-action") \
                        .tooltip("Edit").mark(f"edit-{t.id}")
                    if t.status == TaskStatus.ACTIVE:
                        ui.button(color=None, icon="pause", on_click=lambda tid=t.id: _task_action(tid, "pause")) \
                            .props("flat round").classes("icon-action").tooltip("Pause")
                    else:
                        ui.button(color=None, icon="play_arrow", on_click=lambda tid=t.id: _task_action(tid, "resume")) \
                            .props("flat round").classes("icon-action").tooltip("Make active again")
                    if t.status != TaskStatus.DONE:  # paused tasks can be finished too
                        ui.button(color=None, icon="check", on_click=lambda tid=t.id, c=card: mark_done(tid, c)) \
                            .props("flat round").classes("icon-action").tooltip("Mark done").mark(f"done-{t.id}")
                    ui.button(color=None, icon="delete", on_click=lambda tid=t.id, c=card: delete_task(tid, c)) \
                        .props("flat round").classes("icon-action icon-danger").tooltip("Delete").mark(f"delete-{t.id}")


# ---- Events ----------------------------------------------------------------------------


@ui.refreshable
def rules_view() -> None:
    with db.session() as s:
        rules = store.list_title_rules(s)
    ui.label(EVENT_RULES_HELP).classes("text-sm text-gray-600 font-normal")
    for r in rules:
        with ui.row().classes("items-center gap-3"):
            ui.label(f"“{r.pattern}”").classes("font-medium")
            ui.label(f"skippable for {skip_for_short(r.skip_for)}" if r.skippable else "fixed") \
                .classes("text-gray-600 font-normal")

            def remove(rid=r.id):
                with db.session() as s:
                    store.delete_title_rule(s, rid)
                rules_view.refresh()
                events_view.refresh()

            ui.button(icon="delete", on_click=remove).props("flat round dense").mark(f"rule-delete-{r.id}")
    with ui.row().classes("items-end gap-3"):
        pattern = ui.input("Title contains", placeholder="Lecture").classes("w-48").mark("rule-pattern")
        skippable = ui.switch("Skippable", value=True).classes("font-normal")
        skip_for = ui.select(SKIP_FOR_CHOICES, label="Skip for", value=2).classes("w-48 font-normal") \
            .mark("rule-skip-for").bind_visibility_from(skippable, "value")

        def add() -> None:
            try:
                with db.session() as s:
                    store.add_title_rule(s, pattern.value or "", skippable=skippable.value,
                                         skip_for=int(skip_for.value or 2))
            except ValueError as e:
                notify_error(e)
                return
            rules_view.refresh()
            events_view.refresh()

        ui.button("Add rule", icon="add", on_click=add).mark("rule-add")


def _fetch_events() -> list[EventInput]:
    with db.session() as s:
        now = datetime.now(store.local_tz(store.get_prefs(s)))
        return store.apply_event_settings(s, busy_events(s, now))


@ui.refreshable
def events_view() -> None:
    load_later(_events_view)


async def _events_view() -> None:
    if not google_auth.is_signed_in():
        ui.label("Sign in with Google to see your events.").classes("text-gray-500")
        ui.button("Sign in with Google", icon="login", on_click=lambda: sign_in(events_view.refresh))
        return
    spinner = ui.spinner()
    try:
        events = await run.io_bound(_fetch_events)
    except CalendarsNotChosen:
        spinner.delete()
        ui.label("Choose which calendars block time in Preferences first.").classes("text-gray-500")
        return
    except Exception as e:  # noqa: BLE001
        spinner.delete()
        ui.label(f"Couldn't load events: {e}").classes("text-negative")
        return
    spinner.delete()
    if not events:
        ui.label("No events in your busy calendars for the planning window.").classes("text-gray-500 mt-2")
        return
    with db.session() as s:
        metas = store.event_metas(s)
    zone = tz()
    day = None
    group = None
    for e in events:
        st, en = e.start.astimezone(zone), e.end.astimezone(zone)
        if st.date() != day:  # each day is one outlined list
            day = st.date()
            ui.label(f"{st:%A, %B} {st.day}").classes("day-label")
            group = ui.column().classes("events-day w-full gap-0")
        with group, ui.row().classes("event-row w-full items-center gap-3 no-wrap"):
            ui.label(fmt.span(st, en)).classes("w-36 shrink-0 font-mono text-sm text-gray-600")
            ui.label(e.title).classes("grow truncate")

            # No fixed width: the title gives way instead, and the switch stays at the far right.
            controls = ui.row().classes("event-controls shrink-0 items-center justify-end gap-2 no-wrap")
            with controls:
                def save(ev_id=e.id, sw=None, sel=None):
                    with db.session() as s:
                        store.set_event_meta(s, ev_id, skippable=sw.value, skip_for=int(sel.value or 2))
                    ui.notify("Saved for this event.", type="positive")

                sw = ui.switch("Skippable", value=e.skippable).classes("order-last")  # always at the far right
                sel = ui.select({k: v.removesuffix(" work") for k, v in SKIP_FOR_CHOICES.items()},
                                label="Skip for", value=e.skip_for or 2).props("dense").classes("w-36 shrink-0").bind_visibility_from(sw, "value").mark(f"skip-for-{e.id}")
                ui.icon("info_outline", size="18px", color="grey-6").classes("cursor-help") \
                    .bind_visibility_from(sw, "value").tooltip(SKIP_FOR_HELP).mark(f"skip-info-{e.id}")
                sw.on_value_change(lambda _, f=save, a=sw, b=sel: f(sw=a, sel=b))
                sel.on_value_change(lambda _, f=save, a=sw, b=sel: f(sw=a, sel=b))
                if e.id in metas:
                    def reset(ev_id=e.id):
                        with db.session() as s:
                            store.clear_event_meta(s, ev_id)
                        events_view.refresh()

                    ui.button("Use rule", on_click=reset).props("flat dense no-wrap").classes("whitespace-nowrap") \
                        .tooltip("Forget settings for this event")


# ---- Preferences -----------------------------------------------------------------------


def account_view() -> None:
    @ui.refreshable
    def body() -> None:
        if google_auth.is_signed_in():
            ui.label("Signed in with Google. The app reads your calendars and writes only to its own "
                     "“Optimizer” calendar.").classes("text-sm")

            def sign_out() -> None:
                google_auth.sign_out()
                ui.notify("Signed out.")
                body.refresh()
                calendar_picker.refresh()

            ui.button("Sign out", icon="logout", on_click=sign_out).props("outline")
        else:
            ui.label("Not signed in. Plans ignore your calendar until you sign in.").classes("text-sm")
            ui.button("Sign in with Google", icon="login",
                      on_click=lambda: sign_in(lambda: (body.refresh(), calendar_picker.refresh())))

    body()


def _section(title: str, marker: str, open_: bool = False):
    return ui.expansion(title, value=open_).classes("w-full section-exp").mark(marker)


def prefs_view() -> None:
    with _section("Your Day", "prefs-day", open_=True), ui.column().classes("w-full text-base font-normal"):
        form = PrefsForm()

        def save() -> None:
            if form.save():
                ui.notify("Preferences saved. Re-plan to apply them.", type="positive")

        ui.button("Save preferences", icon="save", on_click=save).mark("prefs-save")
    with _section("Google Calendar", "prefs-google"), ui.column().classes("w-full text-base font-normal"):
        account_view()
        ui.label("Calendars That Block Time").classes("font-medium mt-2")
        calendar_picker()
    with _section("Natural Language Input", "prefs-nl"), ui.column().classes("w-full text-base font-normal"):
        ui.label("Optional: plan by chatting with Claude. Without an API key or Claude Desktop, Schedule Optimizer "
                 "is 100% functional, offline too.").classes("text-sm text-gray-500")
        nl_input_view()


def start_claude_chat() -> None:
    """Make a chat code and copy the activation message for pasting into Claude Desktop."""
    with db.session() as s:
        row = store.new_chat_code(s)
    message = store.activation_message(row.code)

    def copy_message() -> bool:
        if clipboard.copy(message):
            return True
        ui.clipboard.write(message)  # no system clipboard tool: try the browser's (works in a browser tab)
        return False

    copied = copy_message()
    with ui.dialog() as dialog, ui.card().classes("w-[34rem]"):
        ui.label("Paste this as the first message of a new Claude Desktop chat").classes("text-lg font-medium")
        ui.code(message, language="text").classes("w-full").mark("activation-message")
        ui.label(("It's on your clipboard. " if copied else "Copy it (select the text if Copy doesn't work). ")
                 + "Then ask, for example, “Plan my afternoon.” Only a chat with this code can use Schedule "
                 "Optimizer, until you end it in Preferences › Natural Language Input.") \
            .classes("text-sm text-gray-500")
        with ui.row().classes("w-full justify-end"):
            def copy_again() -> None:
                if copy_message():
                    ui.notify("Copied.", type="positive")
                else:
                    ui.notify("Couldn't copy automatically; select the text and copy it.", type="warning")

            ui.button("Copy again", icon="content_copy", on_click=copy_again).props("flat").mark("copy-activation")
            ui.button("Done", on_click=dialog.close)
    dialog.open()
    nl_input_view.refresh()


def desktop_config() -> dict:
    """The Claude Desktop config entry for running the helper from this checkout (development)."""
    return {"mcpServers": {desktop_setup.SERVER_NAME: desktop_setup.server_entry()}}


def _quit_hint() -> str:
    return "press ⌘Q in Claude Desktop" if sys.platform == "darwin" else "quit it from its menu or tray icon"


@ui.refreshable
def nl_input_view() -> None:
    with db.session() as s:
        prefs = store.get_prefs(s)
        spent = claude_api.month_usage(s).cost_usd
        codes = store.active_chat_codes(s)
    zone = store.local_tz(prefs)

    def redraw() -> None:
        nl_input_view.refresh()
        chat_view.refresh()

    # -- API key --
    ui.label("Claude API Key").classes("font-medium mt-2")
    ui.label("Chat in the Claude tab, billed per use to your Claude Console account.").classes("text-sm text-gray-500")
    if claude_api.has_key():
        with ui.row().classes("items-center gap-3"):
            ui.label("Key saved in your system keychain.").classes("text-sm")

            def forget() -> None:
                claude_api.forget_key()
                ui.notify("Key removed.")
                redraw()

            ui.button("Remove key", icon="delete_outline", on_click=forget).props("flat").mark("api-key-remove")
    else:
        ui.label("Create a key at platform.claude.com, then paste it here. It's stored in your system keychain, "
                 "not in the app's files.").classes("text-sm")
        with ui.row().classes("items-end gap-2"):
            key = ui.input("API key", password=True, password_toggle_button=True).classes("w-96").mark("api-key")

            async def save_key() -> None:
                n = ui.notification("Checking the key…", spinner=True, timeout=None)
                try:
                    await run.io_bound(claude_api.save_key, key.value or "")
                except Exception as e:  # noqa: BLE001
                    n.dismiss()
                    notify_error(ValueError(f"That key didn't work: {e}"))
                    return
                n.dismiss()
                ui.notify("Key saved. Chat in the Claude tab.", type="positive")
                redraw()

            ui.button("Save key", icon="key", on_click=save_key).mark("api-key-save")
    with ui.row().classes("items-center gap-3"):
        cap = ui.number("Monthly spending cap", value=prefs.claude_monthly_cap_usd, min=0, step=1,
                        prefix="$").classes("w-44").mark("api-cap")

        def save_cap() -> None:
            try:
                with db.session() as s:
                    store.update_prefs(s, claude_monthly_cap_usd=float(cap.value or 0))
            except ValueError as e:
                notify_error(e)
                return
            ui.notify("Cap saved.", type="positive")

        ui.button("Save cap", on_click=save_cap).props("flat")
        ui.label(f"Spent this month: about ${spent:.2f}").classes("text-sm text-gray-500")

    # -- Claude Desktop --
    ui.label("Claude Desktop").classes("font-medium mt-6")
    ui.label("Use your Claude plan from Claude Desktop. It only works in chats you activate, and Claude asks "
             "before each change.").classes("text-sm text-gray-500")
    configured = desktop_setup.is_configured()
    seen = prefs.desktop_helper_seen_at

    ui.label("1. Connect Claude Desktop").classes("text-sm font-medium mt-2")
    with ui.row().classes("items-center gap-3"):
        if configured and seen:
            ui.icon("check_circle", color="positive")
            ui.label(f"Connected (Claude Desktop last started it {fmt.when(seen.astimezone(zone))}).") \
                .classes("text-sm").mark("desktop-connected")
        elif configured:
            ui.icon("schedule", color="warning")
            ui.label(f"Added. To finish, fully quit Claude Desktop ({_quit_hint()}) and reopen it.") \
                .classes("text-sm").mark("desktop-added")
        else:
            async def add_for_me() -> None:
                try:
                    path = await run.io_bound(desktop_setup.add_entry)
                except (desktop_setup.ConfigError, OSError) as e:
                    notify_error(ValueError(str(e)))
                    return
                ui.notify(f"Added to {path.name} (a copy of the original was saved, so you can undo).",
                          type="positive")
                redraw()

            ui.button("Add it for me", icon="link", on_click=add_for_me).mark("desktop-add")
            ui.label("Adds Schedule Optimizer to Claude Desktop's config. Your other settings are kept, and a "
                     "copy of the original is saved first.").classes("text-sm text-gray-500")
        if desktop_setup.has_backup():
            def undo() -> None:
                try:
                    desktop_setup.undo()
                except (desktop_setup.ConfigError, OSError) as e:
                    notify_error(ValueError(str(e)))
                    return
                ui.notify("Claude Desktop's config is back to how it was. Restart Claude Desktop to apply.")
                redraw()

            ui.button("Undo", icon="undo", on_click=undo).props("flat dense").mark("desktop-undo") \
                .tooltip("Restore Claude Desktop's config file from the saved copy")

    with ui.expansion("Set It Up Manually Instead").classes("w-full text-sm").mark("desktop-manual"):
        path = desktop_setup.config_path()
        ui.label("1. Open Claude Desktop's config file (or in Claude Desktop: Settings › Developer › Edit Config):") \
            .classes("text-sm")
        with ui.row().classes("items-center gap-2"):
            ui.code(str(path)).classes("text-xs")
            ui.button("Open folder", icon="folder_open", on_click=desktop_setup.open_folder).props("flat dense")
        ui.label("2. If the file is empty or missing, paste this as the whole file:").classes("text-sm mt-2")
        ui.code(desktop_setup.snippet(), language="json").classes("w-full")
        ui.label("If it already has an \"mcpServers\" section, paste just this inside its braces (add a comma "
                 "after the entry before it):").classes("text-sm mt-2")
        ui.code(desktop_setup.entry_snippet(), language="json").classes("w-full")
        ui.label(f"3. Save the file, then fully quit Claude Desktop ({_quit_hint()}) and reopen it.") \
            .classes("text-sm mt-2")

    ui.label("2. Start a Chat").classes("text-sm font-medium mt-4")
    ui.label(f"Click below, then paste the copied message (“{store.ACTIVATION_PHRASE} (code …)”) as the first "
             "message of a new Claude Desktop chat. Only a chat with that code can use Schedule Optimizer, until "
             "you end it below.").classes("text-sm text-gray-500")
    ui.button("Start a Claude chat", icon="chat", on_click=start_claude_chat).mark("start-claude-chat")

    if codes:
        ui.label("Active Chats").classes("text-sm font-medium mt-4")
        ui.label("Each code works in any chat you pasted it into. End one to cut those chats off.") \
            .classes("text-sm text-gray-500")

        def end_one(code: str) -> None:
            with db.session() as s:
                try:
                    store.end_chat_code(s, code)
                except KeyError:
                    pass
            ui.notify(f"Ended chat {code}.")
            nl_input_view.refresh()

        def end_all() -> None:
            with db.session() as s:
                n = store.revoke_chat_codes(s)
            ui.notify(f"Ended {n} chat{'s' if n != 1 else ''}.")
            nl_input_view.refresh()

        for c in codes:
            started = c.created_at.astimezone(zone)
            with ui.row().classes("items-center gap-3 pl-2").mark(f"chat-{c.code}"):
                ui.label(c.code).classes("font-mono text-sm w-20")
                ui.label(f"started {fmt.when(started)}") \
                    .classes("text-sm text-gray-600")
                ui.button("End", on_click=lambda code=c.code: end_one(code)).props("flat dense") \
                    .mark(f"end-{c.code}")
        if len(codes) > 1:
            ui.button("End all", on_click=end_all).props("flat dense").mark("end-claude-chats")


# ---- First-run setup -------------------------------------------------------------------


def setup_view() -> None:
    with ui.card().classes("w-full max-w-3xl mx-auto"):
        ui.label("Welcome to Schedule Optimizer").classes("text-2xl font-medium")
        ui.label("Three quick steps. You can change everything later in Preferences.").classes("text-gray-500")
        with ui.stepper().props("vertical flat").classes("w-full") as stepper:
            with ui.step("Your Day"):
                form = PrefsForm(advanced=False)
                with ui.stepper_navigation():
                    ui.button("Next", on_click=lambda: form.save() and stepper.next()).mark("setup-next-1")
            with ui.step("Google Calendar"):
                ui.label("Sign in so plans work around your events. The app only reads your calendars, "
                         "and writes to a separate “Optimizer” calendar it creates.").classes("text-sm")
                account_view()
                with ui.stepper_navigation():
                    ui.button("Next", on_click=stepper.next).mark("setup-next-2")
                    ui.button("Back", on_click=stepper.previous).props("flat")
            with ui.step("Busy Calendars"):
                calendar_picker()
                with ui.stepper_navigation():
                    def finish() -> None:
                        with db.session() as s:
                            store.update_prefs(s, setup_complete=True)
                        root_view.refresh()

                    ui.button("Finish", icon="check", on_click=finish).mark("setup-finish")
                    ui.button("Back", on_click=stepper.previous).props("flat")


# ---- Root --------------------------------------------------------------------------------


@ui.refreshable
def root_view() -> None:
    with db.session() as s:
        store.import_legacy_settings(s)
        store.purge_done_tasks(s)
        done = store.get_prefs(s).setup_complete
    if not done:
        setup_view()
        return
    # Redraws (e.g. after changing the Claude mode) keep you on the tab you were on.
    names = ["Now", "Claude", "Tasks", "Events", "Preferences"]
    current = STATE.get("tab") if STATE.get("tab") in names else "Now"
    with ui.tabs(value=current, on_change=lambda e: STATE.update(tab=e.value)).classes("w-full") as tabs:
        now_tab = ui.tab("Now", icon="today")
        chat_tab = ui.tab("Claude", icon="chat")
        tasks_tab = ui.tab("Tasks", icon="checklist")
        events_tab = ui.tab("Events", icon="event")
        prefs_tab = ui.tab("Preferences", icon="tune")
    with ui.tab_panels(tabs, value=current).classes("w-full"):
        with ui.tab_panel(now_tab):
            now_view()
        with ui.tab_panel(chat_tab):
            chat_view()
        with ui.tab_panel(tasks_tab):
            tasks_view()
        with ui.tab_panel(events_tab):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Upcoming Events").classes("text-lg font-medium")
                ui.button("Reload", icon="refresh", on_click=events_view.refresh).props("flat dense")
            with ui.expansion("Add Event Rules").classes("w-full section-exp").mark("rules-section"):
                rules_view()
            events_view()
        with ui.tab_panel(prefs_tab):
            prefs_view()


def root() -> None:
    """Builds the page for each window (NiceGUI calls this per client)."""
    ui.page_title("Schedule Optimizer")
    theme.apply()
    with ui.header().classes("items-center"):
        ui.icon("event_available", color="primary").classes("text-2xl")
        ui.label("Schedule Optimizer").classes("text-lg font-medium")
    with ui.column().classes("w-full max-w-3xl mx-auto p-4"):
        root_view()
    client_id = ui.context.client.id
    TOAST_AREAS[client_id] = ui.element("div")  # undo popups live here, outside the redraws
    ui.context.client.on_disconnect(lambda: TOAST_AREAS.pop(client_id, None))
    watch_for_outside_changes()


def _stamp() -> tuple:
    """Changes worth redrawing for: a new solve, proposals, tasks, holds."""
    with db.session() as s:
        row = store.last_solve(s)
        return (row.solved_at if row else None, tuple(p.id for p in changes.pending(s)),
                len(store.list_tasks(s, include_done=True)), len(store.list_holds(s)))


def watch_for_outside_changes() -> None:
    """The Claude Desktop helper writes to the same database; redraw when it does."""
    last = {"stamp": _stamp()}

    def check() -> None:
        stamp = _stamp()
        if stamp != last["stamp"]:
            last["stamp"] = stamp
            now_view.refresh()
            tasks_view.refresh()

    ui.timer(3.0, check)
