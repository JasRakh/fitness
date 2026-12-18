# Фитнес-клуб — MVP

Flask + Jinja2 + SQLite + Bootstrap 5.

## Запуск

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python seed.py
python app.py
```

Сайт: http://127.0.0.1:5000

Админ по умолчанию: `admin` / `admin123`.

`python seed.py` пересоздаёт базу `fitness.db` с нуля.
