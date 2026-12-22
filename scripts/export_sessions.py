"""Копирует логи сессий Claude Code этого проекта в ai-sessions/, маскируя личные данные.

Запуск: python scripts/export_sessions.py
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
# Claude Code называет папку проекта по его пути, заменяя всё, кроме букв и цифр, на дефис.
SOURCE = HOME / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(ROOT))
TARGET = ROOT / "ai-sessions"

# Порядок важен: пароль из строки подключения убираем раньше, чем ищем email (`пароль@хост`).
RULES = [
    (re.compile(r"(postgres\w*(?:\+\w+)?://[^:/\s@]*:)[^@\s\"'/]+@"), r"\1<password>@"),
    (re.compile(r"\bsk-[\w-]{16,}"), "<API_KEY>"),
    (re.compile(r"\b(?:gh[pousr]_|github_pat_)\w{16,}"), "<GITHUB_TOKEN>"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]+\.[\w-]*"), "<JWT>"),
    # Значение в кавычках (в том числе экранированных) — до закрывающей кавычки, без кавычек — до разделителя.
    (
        re.compile(
            r"((?:password|secret|token)(?:=|\s+=\s*(?=\\*[\"'])))"
            r"(?:(\\*[\"'])(?:(?!\2).)+|[^\s\"'\\&,;)]+)",
            re.IGNORECASE,
        ),
        lambda m: f"{m[1]}{m[2] or ''}<SECRET>",
    ),
    # (?<!\\): в экранированном коде `\n@pytest.fixture` буква n — не начало адреса.
    (re.compile(r"(?<!\\)[\w.+%-]+@(?:[\w-]+\.)+[A-Za-z]{2,}"), "<EMAIL>"),
    # C:\Users\name, C:\\Users\\name, C:/Users/name и /c/Users/name из Git Bash.
    (re.compile(rf"(?:\b[a-z]:[\\/]+|/[a-z]/)users[\\/]+{re.escape(HOME.name)}\b", re.IGNORECASE), "~"),
]

# Служебные поля, из которых берём ID аккаунта (и его хеш) и организации.
ID_FIELDS = [
    (re.compile(r'"(?:a|ownerA)ccountUuid":"([^"]+)"|"account":"([0-9a-f]{64})"'), "<ACCOUNT_ID>"),
    (re.compile(r'"(?:o|ownerO)rganizationUuid":"([^"]+)"'), "<ORG_ID>"),
]


def id_rules(text):
    """Правила для ID из логов: те же значения встречаются и в тексте, иногда с обрезанным концом."""
    return [
        (re.compile(re.escape(value[:32]) + r"[0-9a-f-]*"), placeholder)
        for pattern, placeholder in ID_FIELDS
        for value in {m[m.lastindex] for m in pattern.finditer(text)}
    ]


def mask(value):
    if isinstance(value, str):
        for pattern, replacement in RULES:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, list):
        return [mask(item) for item in value]
    if isinstance(value, dict):
        return {key: mask(item) for key, item in value.items()}
    return value


def self_check():
    """Не даёт выгрузить логи, если правила маскировки сломаны."""
    jwt = "eyJ" + "a" * 12 + ".payload.sign"
    home = f"Users/{HOME.name}"
    cases = {
        "mail a.b+c@example.com!": "mail <EMAIL>!",
        r"x\nbob@example.com": r"x\n<EMAIL>",
        r"x\n@pytest.fixture": r"x\n@pytest.fixture",
        "sk-" + "a1" * 12: "<API_KEY>",
        "ghp_" + "a1" * 12: "<GITHUB_TOKEN>",
        jwt: "<JWT>",
        "DB_PASSWORD=qwe&token=1": "DB_PASSWORD=<SECRET>&token=<SECRET>",
        'secret = "a b", x': 'secret = "<SECRET>", x',
        r"token=\"abc\" x": r"token=\"<SECRET>\" x",
        "postgresql+asyncpg://shop:pw@db.local:5432/x": "postgresql+asyncpg://shop:<password>@db.local:5432/x",
        f"C:/{home}/a": "~/a",
        f"c:/{home}/a".replace("/", "\\"): r"~\a",
        f"C:/{home}/a".replace("/", "\\\\"): r"~\\a",
        f"cd /c/{home}/a": "cd ~/a",
    }
    for source, expected in cases.items():
        if mask(source) != expected:
            sys.exit(f"Маскировка сломана: ожидалось {expected!r}, получено {mask(source)!r}")
    account, org = "ab12" * 16, "cd34" * 9
    text = f"{account[:60]} {org}"
    for pattern, placeholder in id_rules(f'{{"account":"{account}","ownerOrganizationUuid":"{org}"}}'):
        text = pattern.sub(placeholder, text)
    if text != "<ACCOUNT_ID> <ORG_ID>":
        sys.exit(f"Маскировка ID сломана: {text!r}")


def prompt_text(event):
    """Текст запроса, если событие — запрос человека или задание суб-агенту."""
    if event.get("type") != "user" or event.get("isMeta"):
        return ""
    content = event["message"]["content"]
    if isinstance(content, list):
        content = " ".join(part["text"] for part in content if part.get("type") == "text")
    if content.lstrip().startswith(("<command-", "<local-command-")):
        return ""
    return " ".join(re.sub(r"</?pasted_content[^>]*>", "", content).split())


def export(path):
    """Копирует один файл и возвращает строку таблицы."""
    relative = path.relative_to(SOURCE)
    title, started, prompt = path.stem, "", ""
    lines = path.read_text(encoding="utf-8").split("\n")
    # Лог идущей сессии дописывается на ходу: после последнего перевода строки может быть обрывок события.
    if lines.pop():
        print(f"{relative}: последняя строка не дописана, пропущена", file=sys.stderr)

    target = TARGET / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as out:
        for line in lines:
            event = mask(json.loads(line))
            out.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
            # Первые attachment суб-агента несут время родительской сессии, поэтому смотрим на user.
            if event.get("type") == "user":
                started = started or event["timestamp"]
            prompt = prompt or prompt_text(event)
            if event.get("type") == "custom-title":
                title = event["customTitle"]

    if path.parent.name == "subagents":
        meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
        who = f"суб-агент {meta['agentType']}"
    else:
        who = f"сессия {title}"
    if started:
        started = datetime.fromisoformat(started).astimezone().strftime("%Y-%m-%d %H:%M %z")
    return started, relative.as_posix(), who, prompt[:120]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    self_check()
    paths = [*SOURCE.glob("*.jsonl"), *SOURCE.glob("*/subagents/*.jsonl")]
    if not paths:
        sys.exit(f"Логи не найдены: {SOURCE}")
    RULES.extend(id_rules("\n".join(path.read_text(encoding="utf-8") for path in paths)))
    print("файл | сессия или суб-агент | время начала | первый запрос")
    print("--- | --- | --- | ---")
    for started, name, who, prompt in sorted(map(export, paths)):
        print(f"{name} | {who} | {started} | {prompt}")


if __name__ == "__main__":
    main()
