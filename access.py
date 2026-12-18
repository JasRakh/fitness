from functools import wraps

from flask import redirect, url_for
from flask_login import current_user


def home_for(user):
    if user.role == "admin":
        return url_for("admin.clients")
    return url_for("my.schedule")


def check_role(role):
    if not current_user.is_authenticated:
        return redirect(url_for("login"))
    if current_user.role != role:
        return redirect(home_for(current_user))
    return None


def role_required(role):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            denied = check_role(role)
            if denied is not None:
                return denied
            return view(*args, **kwargs)

        return wrapped

    return decorator
