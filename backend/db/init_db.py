from backend.config import settings
from backend.database import initialize


def main():
    path = settings()["DB_PATH"]
    initialize(path)
    print(f"SQLite 初始化完成 {path}")


if __name__ == "__main__":
    main()
