import re
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from access import check_role
from db import get_db, hash_password
from services import (
    DATE_FORMAT,
    DATETIME_FORMAT,
    MEMBERSHIP_STATUSES,
    WEEKDAYS,
    effective_status,
    is_valid_email,
    membership_summary,
    parse_date,
    parse_datetime,
    parse_int,
    refund_charge,
    set_booking_status,
    today_str,
    week_start_from,
)

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def guard():
    return check_role("admin")


def fetch_client(conn, client_id):
    row = conn.execute("SELECT * FROM users WHERE id = ? AND role = 'client'", (client_id,)).fetchone()
    if row is None:
        conn.close()
        abort(404)
    return row


def read_contact_form():
    return {
        "full_name": request.form.get("full_name", "").strip(),
        "phone": request.form.get("phone", "").strip(),
        "email": request.form.get("email", "").strip().lower(),
    }


def contact_error(conn, form, exclude_id=None):
    if not form["full_name"] or not form["phone"] or not form["email"]:
        return "Заполните ФИО, телефон и email."
    if not is_valid_email(form["email"]):
        return "Введите корректный email."
    duplicate = conn.execute(
        "SELECT id FROM users WHERE email = ? AND id IS NOT ?", (form["email"], exclude_id)
    ).fetchone()
    if duplicate:
        return "Пользователь с таким email уже существует."
    return None


def digits(value):
    return re.sub(r"\D", "", value or "")


@bp.route("/clients")
def clients():
    query = request.args.get("q", "").strip()
    show_archived = request.args.get("archived") == "1"
    conn = get_db()
    users = conn.execute("SELECT * FROM users WHERE role = 'client' ORDER BY full_name").fetchall()
    memberships = conn.execute("SELECT * FROM memberships").fetchall()
    conn.close()
    by_user = {}
    for membership in memberships:
        by_user.setdefault(membership["user_id"], []).append(membership)
    needle = query.casefold()
    needle_digits = digits(query)
    items = []
    for user in users:
        if user["archived"] and not show_archived:
            continue
        if needle:
            by_name = needle in user["full_name"].casefold()
            by_phone = bool(needle_digits) and needle_digits in digits(user["phone"])
            if not by_name and not by_phone:
                continue
        items.append({"user": user, "summary": membership_summary(by_user.get(user["id"], []))})
    return render_template("admin/clients.html", items=items, q=query, show_archived=show_archived)


@bp.route("/clients/new", methods=["GET", "POST"])
def client_new():
    form = {"full_name": "", "phone": "", "email": ""}
    if request.method == "POST":
        form = read_contact_form()
        password = request.form.get("password", "")
        conn = get_db()
        error = contact_error(conn, form)
        if not error and len(password) < 6:
            error = "Пароль должен быть не короче 6 символов."
        if error:
            conn.close()
            flash(error, "danger")
        else:
            cursor = conn.execute(
                "INSERT INTO users (full_name, phone, email, password_hash, role) VALUES (?, ?, ?, ?, 'client')",
                (form["full_name"], form["phone"], form["email"], hash_password(password)),
            )
            conn.commit()
            client_id = cursor.lastrowid
            conn.close()
            flash("Клиент создан.", "success")
            return redirect(url_for("admin.client_detail", client_id=client_id))
    return render_template("admin/client_form.html", form=form, client=None)


@bp.route("/clients/<int:client_id>")
def client_detail(client_id):
    conn = get_db()
    client = fetch_client(conn, client_id)
    memberships = conn.execute(
        "SELECT * FROM memberships WHERE user_id = ? ORDER BY end_date DESC, id DESC", (client_id,)
    ).fetchall()
    history = conn.execute(
        """
        SELECT b.id, b.status, c.id AS class_id, c.title, c.hall, c.trainer, c.datetime
        FROM bookings b JOIN classes c ON c.id = b.class_id
        WHERE b.user_id = ?
        ORDER BY c.datetime DESC
        """,
        (client_id,),
    ).fetchall()
    conn.close()
    return render_template(
        "admin/client_detail.html",
        client=client,
        memberships=[{"row": m, "status": effective_status(m)} for m in memberships],
        summary=membership_summary(memberships),
        history=history,
    )


@bp.route("/clients/<int:client_id>/edit", methods=["GET", "POST"])
def client_edit(client_id):
    conn = get_db()
    client = fetch_client(conn, client_id)
    form = {"full_name": client["full_name"], "phone": client["phone"], "email": client["email"]}
    if request.method == "POST":
        form = read_contact_form()
        password = request.form.get("password", "")
        error = contact_error(conn, form, exclude_id=client_id)
        if not error and password and len(password) < 6:
            error = "Пароль должен быть не короче 6 символов."
        if error:
            flash(error, "danger")
        else:
            conn.execute(
                "UPDATE users SET full_name = ?, phone = ?, email = ? WHERE id = ?",
                (form["full_name"], form["phone"], form["email"], client_id),
            )
            if password:
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), client_id)
                )
            conn.commit()
            conn.close()
            flash("Данные клиента сохранены.", "success")
            return redirect(url_for("admin.client_detail", client_id=client_id))
    conn.close()
    return render_template("admin/client_form.html", form=form, client=client)


@bp.route("/clients/<int:client_id>/archive", methods=["POST"])
def client_archive(client_id):
    conn = get_db()
    client = fetch_client(conn, client_id)
    archived = 0 if client["archived"] else 1
    conn.execute("UPDATE users SET archived = ? WHERE id = ?", (archived, client_id))
    conn.commit()
    conn.close()
    flash("Клиент в архиве." if archived else "Клиент возвращён из архива.", "success")
    return redirect(url_for("admin.client_detail", client_id=client_id))


@bp.route("/memberships/new", methods=["GET", "POST"])
def membership_new():
    client_id = request.args.get("user", type=int)
    if client_id is None:
        abort(404)
    conn = get_db()
    client = fetch_client(conn, client_id)
    types = conn.execute("SELECT * FROM membership_types ORDER BY price").fetchall()
    if not types:
        conn.close()
        abort(404)
    form = {"type_id": str(types[0]["id"]), "start_date": today_str(), "price": str(types[0]["price"])}
    if request.method == "POST":
        form = {
            "type_id": request.form.get("type_id", ""),
            "start_date": request.form.get("start_date", ""),
            "price": request.form.get("price", "").strip(),
        }
        membership_type = next((t for t in types if str(t["id"]) == form["type_id"]), None)
        start = parse_date(form["start_date"])
        price = parse_int(form["price"], 0)
        error = None
        if membership_type is None:
            error = "Выберите тип абонемента."
        elif start is None:
            error = "Укажите корректную дату начала."
        elif price is None:
            error = "Стоимость должна быть целым числом не меньше 0."
        if error:
            flash(error, "danger")
        else:
            end = start + timedelta(days=membership_type["duration_days"])
            conn.execute(
                """
                INSERT INTO memberships (user_id, type, lessons_left, start_date, end_date, price, status)
                VALUES (?, ?, ?, ?, ?, ?, 'active')
                """,
                (
                    client_id,
                    membership_type["name"],
                    membership_type["lessons_count"],
                    start.strftime(DATE_FORMAT),
                    end.strftime(DATE_FORMAT),
                    price,
                ),
            )
            conn.commit()
            conn.close()
            flash("Абонемент продан.", "success")
            return redirect(url_for("admin.client_detail", client_id=client_id))
    conn.close()
    return render_template("admin/membership_form.html", client=client, types=types, form=form, membership=None)


@bp.route("/memberships/<int:membership_id>/edit", methods=["GET", "POST"])
def membership_edit(membership_id):
    conn = get_db()
    membership = conn.execute("SELECT * FROM memberships WHERE id = ?", (membership_id,)).fetchone()
    if membership is None:
        conn.close()
        abort(404)
    client = fetch_client(conn, membership["user_id"])
    form = {
        "start_date": membership["start_date"],
        "end_date": membership["end_date"],
        "lessons_left": "" if membership["lessons_left"] is None else str(membership["lessons_left"]),
        "status": membership["status"],
        "price": str(membership["price"]),
    }
    if request.method == "POST":
        form = {
            "start_date": request.form.get("start_date", ""),
            "end_date": request.form.get("end_date", ""),
            "lessons_left": request.form.get("lessons_left", "").strip(),
            "status": request.form.get("status", ""),
            "price": request.form.get("price", "").strip(),
        }
        start = parse_date(form["start_date"])
        end = parse_date(form["end_date"])
        lessons_left = parse_int(form["lessons_left"], 0) if form["lessons_left"] else None
        price = parse_int(form["price"], 0)
        error = None
        if start is None or end is None:
            error = "Укажите корректные даты."
        elif end < start:
            error = "Дата окончания раньше даты начала."
        elif form["lessons_left"] and lessons_left is None:
            error = "Остаток занятий должен быть целым числом не меньше 0 (пусто = безлимит)."
        elif form["status"] not in MEMBERSHIP_STATUSES:
            error = "Выберите статус."
        elif price is None:
            error = "Стоимость должна быть целым числом не меньше 0."
        if error:
            flash(error, "danger")
        else:
            conn.execute(
                """
                UPDATE memberships
                SET start_date = ?, end_date = ?, lessons_left = ?, status = ?, price = ?
                WHERE id = ?
                """,
                (
                    start.strftime(DATE_FORMAT),
                    end.strftime(DATE_FORMAT),
                    lessons_left,
                    form["status"],
                    price,
                    membership_id,
                ),
            )
            conn.commit()
            conn.close()
            flash("Абонемент сохранён.", "success")
            return redirect(url_for("admin.client_detail", client_id=client["id"]))
    conn.close()
    return render_template(
        "admin/membership_form.html",
        client=client,
        types=[],
        form=form,
        membership=membership,
        statuses=MEMBERSHIP_STATUSES,
    )


def read_class_form():
    return {
        "title": request.form.get("title", "").strip(),
        "hall": request.form.get("hall", "").strip(),
        "trainer": request.form.get("trainer", "").strip(),
        "date": request.form.get("date", ""),
        "time": request.form.get("time", ""),
        "capacity": request.form.get("capacity", "").strip(),
    }


def class_error(form):
    if not form["title"] or not form["hall"] or not form["trainer"]:
        return "Заполните название, зал и тренера.", None, None
    moment = parse_datetime(form["date"], form["time"])
    if moment is None:
        return "Укажите корректные дату и время.", None, None
    capacity = parse_int(form["capacity"], 1)
    if capacity is None:
        return "Вместимость должна быть целым числом не меньше 1.", None, None
    return None, moment, capacity


def render_classes(week_start, form):
    week_end = week_start + timedelta(days=7)
    conn = get_db()
    rows = conn.execute(
        """
        SELECT c.*, (
            SELECT COUNT(*) FROM bookings b WHERE b.class_id = c.id AND b.status != 'cancelled'
        ) AS booked
        FROM classes c
        WHERE c.datetime >= ? AND c.datetime < ?
        ORDER BY c.datetime
        """,
        (week_start.strftime(DATE_FORMAT) + " 00:00", week_end.strftime(DATE_FORMAT) + " 00:00"),
    ).fetchall()
    conn.close()
    days = []
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        key = day.strftime(DATE_FORMAT)
        days.append(
            {
                "label": WEEKDAYS[offset],
                "date": day,
                "classes": [row for row in rows if row["datetime"][:10] == key],
            }
        )
    return render_template(
        "admin/classes.html",
        days=days,
        week_start=week_start,
        week_end=week_end - timedelta(days=1),
        prev_start=(week_start - timedelta(days=7)).strftime(DATE_FORMAT),
        next_start=week_end.strftime(DATE_FORMAT),
        form=form,
    )


@bp.route("/classes", methods=["GET", "POST"])
def classes():
    form = {"title": "", "hall": "", "trainer": "", "date": today_str(), "time": "18:00", "capacity": "10"}
    if request.method == "POST":
        form = read_class_form()
        error, moment, capacity = class_error(form)
        if error:
            flash(error, "danger")
            return render_classes(week_start_from(form["date"]), form)
        conn = get_db()
        conn.execute(
            "INSERT INTO classes (title, hall, trainer, datetime, capacity) VALUES (?, ?, ?, ?, ?)",
            (form["title"], form["hall"], form["trainer"], moment.strftime(DATETIME_FORMAT), capacity),
        )
        conn.commit()
        conn.close()
        flash("Занятие создано.", "success")
        return redirect(url_for("admin.classes", start=week_start_from(moment.strftime(DATE_FORMAT)).strftime(DATE_FORMAT)))
    return render_classes(week_start_from(request.args.get("start", "")), form)


def fetch_class(conn, class_id):
    row = conn.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if row is None:
        conn.close()
        abort(404)
    return row


@bp.route("/classes/<int:class_id>/edit", methods=["GET", "POST"])
def class_edit(class_id):
    conn = get_db()
    item = fetch_class(conn, class_id)
    day, time = item["datetime"].split(" ")
    form = {
        "title": item["title"],
        "hall": item["hall"],
        "trainer": item["trainer"],
        "date": day,
        "time": time,
        "capacity": str(item["capacity"]),
    }
    if request.method == "POST":
        form = read_class_form()
        error, moment, capacity = class_error(form)
        if not error:
            booked = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE class_id = ? AND status != 'cancelled'", (class_id,)
            ).fetchone()[0]
            if capacity < booked:
                error = f"Записано {booked}, вместимость не может быть меньше."
        if error:
            flash(error, "danger")
        else:
            conn.execute(
                "UPDATE classes SET title = ?, hall = ?, trainer = ?, datetime = ?, capacity = ? WHERE id = ?",
                (form["title"], form["hall"], form["trainer"], moment.strftime(DATETIME_FORMAT), capacity, class_id),
            )
            conn.commit()
            conn.close()
            flash("Занятие сохранено.", "success")
            return redirect(
                url_for("admin.classes", start=week_start_from(moment.strftime(DATE_FORMAT)).strftime(DATE_FORMAT))
            )
    conn.close()
    return render_template("admin/class_form.html", form=form, item=item)


@bp.route("/classes/<int:class_id>/delete", methods=["POST"])
def class_delete(class_id):
    conn = get_db()
    item = fetch_class(conn, class_id)
    for booking in conn.execute("SELECT * FROM bookings WHERE class_id = ?", (class_id,)).fetchall():
        refund_charge(conn, booking)
    conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    conn.commit()
    conn.close()
    flash("Занятие удалено.", "success")
    return redirect(url_for("admin.classes", start=week_start_from(item["datetime"][:10]).strftime(DATE_FORMAT)))


@bp.route("/classes/<int:class_id>")
def class_journal(class_id):
    conn = get_db()
    item = fetch_class(conn, class_id)
    bookings = conn.execute(
        """
        SELECT b.id, b.status, u.id AS user_id, u.full_name, u.phone
        FROM bookings b JOIN users u ON u.id = b.user_id
        WHERE b.class_id = ?
        ORDER BY b.id
        """,
        (class_id,),
    ).fetchall()
    conn.close()
    booked = sum(1 for b in bookings if b["status"] != "cancelled")
    return render_template("admin/class_journal.html", item=item, bookings=bookings, booked=booked)


@bp.route("/bookings/<int:booking_id>/status", methods=["POST"])
def booking_status(booking_id):
    conn = get_db()
    booking = conn.execute("SELECT class_id FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if booking is None:
        conn.close()
        abort(404)
    result = set_booking_status(conn, booking_id, request.form.get("status", ""))
    conn.commit()
    conn.close()
    if result is None:
        abort(400)
    flash(result[1], result[0])
    return redirect(url_for("admin.class_journal", class_id=booking["class_id"]))
