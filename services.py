from datetime import date, datetime, timedelta

DATE_FORMAT = "%Y-%m-%d"
DATETIME_FORMAT = "%Y-%m-%d %H:%M"
WEEKDAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]

MEMBERSHIP_STATUSES = {"active": "Активен", "expired": "Истёк", "frozen": "Заморожен"}
BOOKING_STATUSES = {
    "booked": "Записан",
    "attended": "Пришёл",
    "no_show": "Не пришёл",
    "cancelled": "Отменена",
}


def today_str():
    return date.today().strftime(DATE_FORMAT)


def parse_date(value):
    try:
        return datetime.strptime(value, DATE_FORMAT).date()
    except (ValueError, TypeError):
        return None


def week_start_from(value):
    parsed = parse_date(value) or parse_date(today_str())
    return parsed - timedelta(days=parsed.weekday())


def parse_datetime(day, time):
    try:
        return datetime.strptime(f"{day} {time}", DATETIME_FORMAT)
    except (ValueError, TypeError):
        return None


def parse_int(value, minimum=None):
    try:
        number = int(value)
    except (ValueError, TypeError):
        return None
    if minimum is not None and number < minimum:
        return None
    return number


def is_valid_email(value):
    return "@" in value and "." in value.split("@")[-1] and " " not in value


def fmt_date(value):
    parsed = parse_date(value)
    return parsed.strftime("%d.%m.%Y") if parsed else (value or "")


def fmt_datetime(value):
    try:
        return datetime.strptime(value, DATETIME_FORMAT).strftime("%d.%m.%Y %H:%M")
    except (ValueError, TypeError):
        return value or ""


def membership_status_label(key):
    return MEMBERSHIP_STATUSES.get(key, key)


def booking_status_label(key):
    return BOOKING_STATUSES.get(key, key)


def effective_status(membership, today=None):
    today = today or today_str()
    if membership["status"] == "frozen":
        return "frozen"
    if membership["status"] == "expired" or membership["end_date"] < today:
        return "expired"
    if membership["lessons_left"] is not None and membership["lessons_left"] <= 0:
        return "expired"
    return "active"


def membership_summary(memberships):
    if not memberships:
        return None
    rows = [(effective_status(m), m) for m in memberships]
    active = [row for row in rows if row[0] == "active"]
    if active:
        key, membership = min(active, key=lambda row: (row[1]["end_date"], row[1]["id"]))
    else:
        key, membership = max(rows, key=lambda row: (row[1]["end_date"], row[1]["id"]))
    return {"key": key, "membership": membership}


def find_chargeable_membership(conn, user_id, class_day):
    return conn.execute(
        """
        SELECT * FROM memberships
        WHERE user_id = ? AND status = 'active'
          AND start_date <= ? AND end_date >= ?
          AND (lessons_left IS NULL OR lessons_left > 0)
        ORDER BY end_date, id
        LIMIT 1
        """,
        (user_id, class_day, class_day),
    ).fetchone()


def refund_charge(conn, booking):
    if booking["status"] != "attended" or booking["charged_membership_id"] is None:
        return
    conn.execute(
        "UPDATE memberships SET lessons_left = lessons_left + 1 WHERE id = ? AND lessons_left IS NOT NULL",
        (booking["charged_membership_id"],),
    )


def set_booking_status(conn, booking_id, new_status):
    booking = conn.execute(
        """
        SELECT b.*, c.datetime AS class_datetime
        FROM bookings b JOIN classes c ON c.id = b.class_id
        WHERE b.id = ?
        """,
        (booking_id,),
    ).fetchone()
    if booking is None or new_status not in BOOKING_STATUSES:
        return None
    if booking["status"] == new_status:
        return ("info", "Статус не изменился.")

    message = ("success", "Статус обновлён.")
    charged_id = None
    if booking["status"] == "attended":
        refund_charge(conn, booking)
    if new_status == "attended":
        membership = find_chargeable_membership(conn, booking["user_id"], booking["class_datetime"][:10])
        if membership is None:
            message = ("warning", "Отмечено, но подходящего абонемента нет: занятие не списано.")
        else:
            charged_id = membership["id"]
            if membership["lessons_left"] is not None:
                conn.execute(
                    "UPDATE memberships SET lessons_left = lessons_left - 1 WHERE id = ?",
                    (membership["id"],),
                )
    conn.execute(
        "UPDATE bookings SET status = ?, charged_membership_id = ? WHERE id = ?",
        (new_status, charged_id, booking_id),
    )
    return message
