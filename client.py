from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from access import check_role
from db import get_db
from services import (
    DATE_FORMAT,
    DATETIME_FORMAT,
    WEEKDAYS,
    effective_status,
    find_chargeable_membership,
    membership_summary,
    parse_date,
    today_str,
    week_start_from,
)

bp = Blueprint("my", __name__, url_prefix="/my")


@bp.before_request
def guard():
    return check_role("client")


def now_str():
    return datetime.now().strftime(DATETIME_FORMAT)


def back_to_schedule(class_day=None):
    start = week_start_from(class_day or today_str()).strftime(DATE_FORMAT)
    return redirect(url_for("my.schedule", start=start))


def membership_progress(membership):
    start = parse_date(membership["start_date"])
    end = parse_date(membership["end_date"])
    today = date.today()
    total = max((end - start).days, 1)
    days_left = max((end - today).days, 0)
    elapsed = min(max((today - start).days, 0), total)
    return {"days_left": days_left, "total_days": total, "percent": round(elapsed * 100 / total)}


def next_booking(conn):
    return conn.execute(
        """
        SELECT b.id, c.title, c.hall, c.trainer, c.datetime
        FROM bookings b JOIN classes c ON c.id = b.class_id
        WHERE b.user_id = ? AND b.status = 'booked' AND c.datetime >= ?
        ORDER BY c.datetime
        LIMIT 1
        """,
        (current_user.id, now_str()),
    ).fetchone()


def summary_context(conn, memberships):
    summary = membership_summary(memberships)
    progress = membership_progress(summary["membership"]) if summary else None
    return {"summary": summary, "progress": progress, "next_booking": next_booking(conn)}


def class_state(item, now, has_membership):
    if item["datetime"] < now:
        return "past"
    if item["my_status"] is not None:
        return "mine"
    if item["booked"] >= item["capacity"]:
        return "full"
    if not has_membership:
        return "no_membership"
    return "open"


@bp.route("/schedule")
def schedule():
    now = now_str()
    current_week = week_start_from(today_str())
    week_start = max(week_start_from(request.args.get("start", "")), current_week)
    week_end = week_start + timedelta(days=7)
    conn = get_db()
    rows = conn.execute(
        """
        SELECT c.*,
            (SELECT COUNT(*) FROM bookings b WHERE b.class_id = c.id AND b.status != 'cancelled') AS booked,
            (SELECT b.id FROM bookings b WHERE b.class_id = c.id AND b.user_id = ? AND b.status != 'cancelled') AS my_booking_id,
            (SELECT b.status FROM bookings b WHERE b.class_id = c.id AND b.user_id = ? AND b.status != 'cancelled') AS my_status
        FROM classes c
        WHERE c.datetime >= ? AND c.datetime < ?
        ORDER BY c.datetime
        """,
        (
            current_user.id,
            current_user.id,
            week_start.strftime(DATE_FORMAT) + " 00:00",
            week_end.strftime(DATE_FORMAT) + " 00:00",
        ),
    ).fetchall()
    memberships = conn.execute("SELECT * FROM memberships WHERE user_id = ?", (current_user.id,)).fetchall()
    items = []
    for row in rows:
        has_membership = find_chargeable_membership(conn, current_user.id, row["datetime"][:10]) is not None
        items.append({"row": row, "state": class_state(row, now, has_membership)})
    summary_ctx = summary_context(conn, memberships)
    conn.close()
    summary = summary_ctx["summary"]
    days = []
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        key = day.strftime(DATE_FORMAT)
        days.append(
            {
                "label": WEEKDAYS[offset],
                "date": day,
                "entries": [item for item in items if item["row"]["datetime"][:10] == key],
            }
        )
    return render_template(
        "my/schedule.html",
        days=days,
        week_start=week_start,
        week_end=week_end - timedelta(days=1),
        prev_start=(week_start - timedelta(days=7)).strftime(DATE_FORMAT),
        next_start=week_end.strftime(DATE_FORMAT),
        can_go_back=week_start > current_week,
        no_active_membership=summary is None or summary["key"] != "active",
        **summary_ctx,
    )


@bp.route("/book/<int:class_id>", methods=["POST"])
def book(class_id):
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    item = conn.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if item is None:
        conn.rollback()
        conn.close()
        abort(404)
    class_day = item["datetime"][:10]
    existing = conn.execute(
        "SELECT id, status FROM bookings WHERE class_id = ? AND user_id = ?", (class_id, current_user.id)
    ).fetchone()
    booked = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE class_id = ? AND status != 'cancelled'", (class_id,)
    ).fetchone()[0]

    error = None
    if item["datetime"] < now_str():
        error = "Занятие уже прошло."
    elif existing is not None and existing["status"] != "cancelled":
        error = "Вы уже записаны на это занятие."
    elif find_chargeable_membership(conn, current_user.id, class_day) is None:
        error = "Для записи нужен активный абонемент с остатком занятий."
    elif booked >= item["capacity"]:
        error = "Свободных мест нет."

    if error:
        conn.rollback()
        conn.close()
        flash(error, "danger")
        return back_to_schedule(class_day)

    if existing is None:
        conn.execute(
            "INSERT INTO bookings (class_id, user_id, status) VALUES (?, ?, 'booked')",
            (class_id, current_user.id),
        )
    else:
        conn.execute(
            "UPDATE bookings SET status = 'booked', charged_membership_id = NULL WHERE id = ?", (existing["id"],)
        )
    conn.commit()
    conn.close()
    flash("Вы записаны на занятие.", "success")
    return back_to_schedule(class_day)


@bp.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
def cancel(booking_id):
    conn = get_db()
    booking = conn.execute(
        """
        SELECT b.id, b.status, c.datetime
        FROM bookings b JOIN classes c ON c.id = b.class_id
        WHERE b.id = ? AND b.user_id = ?
        """,
        (booking_id, current_user.id),
    ).fetchone()
    if booking is None:
        conn.close()
        abort(404)
    if booking["status"] != "booked":
        flash("Отменить можно только действующую запись.", "warning")
    elif booking["datetime"] < now_str():
        flash("Занятие уже прошло.", "warning")
    else:
        conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
        conn.commit()
        flash("Запись отменена.", "success")
    conn.close()
    if request.form.get("next") == "schedule":
        return back_to_schedule(booking["datetime"][:10])
    return redirect(url_for("my.bookings"))


@bp.route("/bookings")
def bookings():
    now = now_str()
    conn = get_db()
    rows = conn.execute(
        """
        SELECT b.id, b.status, c.title, c.hall, c.trainer, c.datetime
        FROM bookings b JOIN classes c ON c.id = b.class_id
        WHERE b.user_id = ?
        ORDER BY c.datetime
        """,
        (current_user.id,),
    ).fetchall()
    memberships = conn.execute("SELECT * FROM memberships WHERE user_id = ?", (current_user.id,)).fetchall()
    summary_ctx = summary_context(conn, memberships)
    conn.close()
    upcoming = [r for r in rows if r["status"] == "booked" and r["datetime"] >= now]
    past = [r for r in reversed(rows) if r not in upcoming]
    return render_template("my/bookings.html", upcoming=upcoming, past=past, **summary_ctx)


@bp.route("/membership")
def membership():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM memberships WHERE user_id = ? ORDER BY end_date DESC, id DESC", (current_user.id,)
    ).fetchall()
    conn.close()
    summary = membership_summary(rows)
    return render_template(
        "my/membership.html",
        summary=summary,
        progress=membership_progress(summary["membership"]) if summary else None,
        memberships=[{"row": m, "status": effective_status(m)} for m in rows],
    )


@bp.route("/profile", methods=["GET", "POST"])
def profile():
    form = {"full_name": current_user.full_name, "phone": current_user.phone or ""}
    if request.method == "POST":
        form = {
            "full_name": request.form.get("full_name", "").strip(),
            "phone": request.form.get("phone", "").strip(),
        }
        if not form["full_name"] or not form["phone"]:
            flash("Заполните ФИО и телефон.", "danger")
        else:
            conn = get_db()
            conn.execute(
                "UPDATE users SET full_name = ?, phone = ? WHERE id = ?",
                (form["full_name"], form["phone"], current_user.id),
            )
            conn.commit()
            conn.close()
            flash("Профиль сохранён.", "success")
            return redirect(url_for("my.profile"))
    return render_template("my/profile.html", form=form)
