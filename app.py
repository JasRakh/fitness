import os
from datetime import datetime, timedelta

from flask import Flask, flash, redirect, render_template, request, url_for
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_user,
    logout_user,
)

from access import home_for
from admin import bp as admin_bp
from client import bp as client_bp
from db import check_password, get_db, hash_password
from services import (
    DATETIME_FORMAT,
    WEEKDAYS,
    booking_status_label,
    fmt_date,
    fmt_datetime,
    is_valid_email,
    membership_status_label,
)

NBSP = "\u00a0"


def format_rub(value):
    return f"{int(value):,}".replace(",", NBSP) + NBSP + "₽"


def plural(number, one, few, many):
    n = abs(int(number))
    if 11 <= n % 100 <= 14:
        return many
    last = n % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def build_plans(types):
    single = next((t for t in types if t["lessons_count"] == 1), None)
    rates = [t["price"] / t["lessons_count"] for t in types if t["lessons_count"]]
    best_rate = min(rates) if rates else None
    plans = []
    for t in types:
        plan = dict(t)
        plan.update(per_lesson=None, saving=0, breakeven=None)
        count = t["lessons_count"]
        if count == 1:
            plan["per_lesson"] = t["price"]
        elif count:
            plan["per_lesson"] = round(t["price"] / count)
            if single:
                plan["saving"] = max(single["price"] * count - t["price"], 0)
        elif best_rate:
            plan["breakeven"] = int(t["price"] // best_rate) + 1
        plans.append(plan)
    return plans

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = None

app.register_blueprint(admin_bp)
app.register_blueprint(client_bp)
app.add_template_filter(fmt_date, "dmy")
app.add_template_filter(fmt_datetime, "dmyhm")
app.add_template_filter(membership_status_label, "mstatus")
app.add_template_filter(booking_status_label, "bstatus")
app.add_template_filter(format_rub, "rub")
app.add_template_filter(plural, "plural")


class User(UserMixin):
    def __init__(self, row):
        self.id = row["id"]
        self.full_name = row["full_name"]
        self.phone = row["phone"]
        self.email = row["email"]
        self.role = row["role"]
        self.archived = bool(row["archived"])

    @property
    def is_active(self):
        return not self.archived


def fetch_user(where, value):
    conn = get_db()
    row = conn.execute(f"SELECT * FROM users WHERE {where} = ?", (value,)).fetchone()
    conn.close()
    return User(row) if row else None


@login_manager.user_loader
def load_user(user_id):
    return fetch_user("id", user_id)


@app.context_processor
def inject_cabinet_url():
    context = {"now_year": datetime.now().year, "cabinet_url": None}
    if current_user.is_authenticated:
        context["cabinet_url"] = home_for(current_user)
    return context


TRAINERS = [
    {
        "name": "Анна Крылова",
        "specialty": "Йога и стретчинг",
        "photo": "img/trainers/anna.jpg",
        "credit": {"name": "madison lavern", "url": "https://unsplash.com/@yogagenapp"},
    },
    {
        "name": "Дмитрий Орлов",
        "specialty": "Силовые тренировки",
        "photo": "img/trainers/dmitriy.jpg",
        "credit": {"name": "Omid Armin", "url": "https://unsplash.com/@itsomidarmin"},
    },
    {
        "name": "Мария Ковалёва",
        "specialty": "Пилатес и функциональный тренинг",
        "photo": "img/trainers/maria.jpg",
        "credit": {"name": "Margaret Young", "url": "https://unsplash.com/@wildsoulmagsyogi"},
    },
    {
        "name": "Артём Соколов",
        "specialty": "Кардио и кроссфит",
        "photo": "img/trainers/artem.jpg",
        "credit": {"name": "Samuel Girven", "url": "https://unsplash.com/@samuelgirven"},
    },
]


def upcoming_classes(days=7):
    now = datetime.now()
    conn = get_db()
    rows = conn.execute(
        """
        SELECT c.*, c.capacity - (
            SELECT COUNT(*) FROM bookings b
            WHERE b.class_id = c.id AND b.status != 'cancelled'
        ) AS free_places
        FROM classes c
        WHERE c.datetime >= ? AND c.datetime < ?
        ORDER BY c.datetime
        """,
        (now.strftime(DATETIME_FORMAT), (now + timedelta(days=days)).strftime(DATETIME_FORMAT)),
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        moment = datetime.strptime(row["datetime"], DATETIME_FORMAT)
        result.append(
            {
                "weekday": WEEKDAYS[moment.weekday()],
                "date": moment.strftime("%d.%m"),
                "time": moment.strftime("%H:%M"),
                "title": row["title"],
                "hall": row["hall"],
                "trainer": row["trainer"],
                "free_places": max(row["free_places"], 0),
            }
        )
    return result


def group_by_day(classes):
    days = []
    for item in classes:
        key = (item["weekday"], item["date"])
        if not days or days[-1]["key"] != key:
            days.append({"key": key, "weekday": item["weekday"], "date": item["date"], "classes": []})
        days[-1]["classes"].append(item)
    return days


@app.route("/")
def landing():
    conn = get_db()
    types = conn.execute("SELECT * FROM membership_types ORDER BY price").fetchall()
    conn.close()
    classes = upcoming_classes()
    trainers = []
    for trainer in TRAINERS:
        own = [c for c in classes if c["trainer"] == trainer["name"]]
        trainers.append({**trainer, "next": own[0] if own else None})
    return render_template(
        "index.html",
        classes=classes,
        schedule_days=group_by_day(classes),
        trainers=trainers,
        plans=build_plans(types),
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(home_for(current_user))
    form = {"full_name": "", "phone": "", "email": ""}
    if request.method == "POST":
        form["full_name"] = request.form.get("full_name", "").strip()
        form["phone"] = request.form.get("phone", "").strip()
        form["email"] = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        error = None
        if not form["full_name"] or not form["phone"] or not form["email"] or not password:
            error = "Заполните все поля."
        elif not is_valid_email(form["email"]):
            error = "Введите корректный email."
        elif len(password) < 6:
            error = "Пароль должен быть не короче 6 символов."
        elif fetch_user("email", form["email"]):
            error = "Пользователь с таким email уже существует."
        if error:
            flash(error, "danger")
        else:
            conn = get_db()
            conn.execute(
                "INSERT INTO users (full_name, phone, email, password_hash, role) VALUES (?, ?, ?, ?, 'client')",
                (form["full_name"], form["phone"], form["email"], hash_password(password)),
            )
            conn.commit()
            conn.close()
            login_user(fetch_user("email", form["email"]))
            return redirect(url_for("my.schedule"))
    return render_template("register.html", form=form)


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(home_for(current_user))
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        conn.close()
        if row and not row["archived"] and check_password(password, row["password_hash"]):
            user = User(row)
            login_user(user)
            return redirect(home_for(user))
        flash("Неверный email или пароль.", "danger")
    return render_template("login.html", email=email)


@app.route("/logout")
def logout():
    logout_user()
    return redirect(url_for("landing"))


ERROR_PAGES = {
    400: ("Некорректный запрос", "Проверьте данные и повторите попытку."),
    403: ("Доступ закрыт", "У вас нет прав открыть эту страницу."),
    404: ("Страница не найдена", "Такой страницы нет. Возможно, ссылка устарела или в адресе опечатка."),
    405: ("Действие не поддерживается", "Откройте страницу заново и повторите действие."),
    500: ("Что-то пошло не так", "Обновите страницу. Если ошибка повторится, сообщите администратору клуба."),
}


def render_error(error):
    code = getattr(error, "code", 500)
    title, text = ERROR_PAGES.get(code, ERROR_PAGES[500])
    return render_template("error.html", code=code, title=title, text=text), code


for error_code in ERROR_PAGES:
    app.register_error_handler(error_code, render_error)


if __name__ == "__main__":
    app.run(debug=True)
