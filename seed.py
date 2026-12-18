from db import DB_PATH, init_db

if __name__ == "__main__":
    init_db()
    print(f"База создана: {DB_PATH}")
