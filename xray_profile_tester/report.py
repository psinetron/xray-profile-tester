import datetime
import itertools
import json
import math
import os
import statistics
import tempfile

from .common import ERRORS, HOSTS
from .profiles import label, recipe


def percentile(vals, f):
    return sorted(vals)[math.ceil(len(vals) * f) - 1] if vals else None


def stats(item, a):
    rows = item["runs"]
    checks = [z for r in rows for z in r["checks"]]
    short = [z["total_ms"] for z in checks if z["ok"] and z["site"] != HOSTS[-1]]
    large = [z["total_ms"] for z in checks if z["ok"] and z["site"] == HOSTS[-1]]
    errors = [z for z in checks if not z["ok"]]
    bad = [r["round"] for r in rows if any(not z["ok"] for z in r["checks"])]
    span = rows[-1]["offset_s"] - rows[0]["offset_s"] if len(rows) > 1 else 0
    full = (
        item["state"] == "ok"
        and len(rows) == a.rounds
        and span >= a.minutes * 60 - 0.1
        and len(checks) == a.rounds * 3 + math.ceil(a.rounds / a.large_every)
    )
    return dict(
        qualified=full and not errors,
        span_s=round(span, 1),
        requests=len(checks),
        good=len(checks) - len(errors),
        bad_rounds=bad,
        timeouts=sum(z["why"] == "curl_28" for z in errors),
        google_failed=sum(z["site"] == HOSTS[0] for z in errors),
        max_fail_streak=max(
            (
                len(list(g))
                for v, g in itertools.groupby([r["round"] in bad for r in rows])
                if v
            ),
            default=0,
        ),
        p95_ms=percentile(short, 0.95),
        median_ms=statistics.median(short) if short else None,
        load_ok=len(large),
        load_median_ms=statistics.median(large) if large else None,
    )


def save(path, items, a, complete=False, clean=False):
    for item in items:
        item["stats"] = stats(item, a)

    def key(item):
        m = item["stats"]
        return (
            not m["qualified"],
            len(m["bad_rounds"]),
            -m["good"],
            *(
                m[k] if m[k] is not None else math.inf
                for k in ("p95_ms", "median_ms", "load_median_ms")
            ),
        )

    ordered = sorted(items, key=key)
    best = (
        ordered[0]
        if complete and clean and ordered and ordered[0]["stats"]["qualified"]
        else None
    )
    doc = dict(
        schema=1,
        source="local" if a.local else "router",
        listen=a.listen,
        utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        complete=complete,
        cleanup_confirmed=clean,
        versions=a.versions,
        minutes=a.minutes,
        rounds=a.rounds,
        load_mib=a.mib,
        large_every=a.large_every,
        sites=HOSTS,
        selected=recipe(best["profile"]) if best else None,
        results=ordered,
    )
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False, encoding="utf-8"
    ) as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(f.name, path)
    return ordered, best


def write_summary(path, ordered, a, complete, clean, best):
    lines = [
        "# Проверка домашнего подключения",
        "",
        "Тест с компьютера. Системный VPN и правила на маршруте до VPS могут влиять на результат. Работа PassWall на роутере отдельно не проверялась."
        if a.local
        else "Тест с роутера OpenWrt.",
        "",
        "Проверка завершена."
        if complete
        else "Проверка не завершена. Итоговый профиль не выбран.",
        "Удаление временных процессов подтверждено."
        if clean
        else "Проверьте очистку процессов с файлами pw-long* на обоих устройствах.",
        "",
        f"План на каждый профиль — {a.rounds} серий за {a.minutes} мин, загрузка {a.mib} МиБ каждую {a.large_every}-ю серию начиная с первой.",
        "",
        "| Профиль | Время, с | Успехи | Тайм-ауты | Ошибки Google | Загрузки | p95, мс |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in ordered:
        s = row["stats"]
        lines.append(
            f"| {label(row['profile'])} | {s['span_s']} | {s['good']}/{s['requests']} | {s['timeouts']} | {s['google_failed']} | {s['load_ok']}/{math.ceil(a.rounds / a.large_every)} | {s['p95_ms'] or '—'} |"
        )
    lines += [
        "",
        "Успехи включают все запросы. p95 показывает время, за которое завершились 95% успешных коротких проверок. Время загрузки файлов в p95 не входит.",
        "",
    ]
    if best:
        lines += ["**Выбран " + label(best["profile"]) + ".**", ""]
        if best["profile"].get("existing"):
            lines += ["Это действующий узел. Создавать его повторно не нужно.", ""]
        else:
            lines += [
                "Временный сервер остановлен. Для постоянного подключения нужны новые ключи, Short ID и UUID.",
                "",
            ]
        lines += [
            "```json",
            json.dumps(recipe(best["profile"]), ensure_ascii=False, indent=2),
            "```",
            "",
        ]
    elif complete and clean:
        lines += ["**Ни один профиль не прошёл весь тест без ошибок.**", ""]
    lines += ["## Наблюдения", ""]
    for row in ordered:
        faults = {}
        for run in row["runs"]:
            for z in run["checks"]:
                if not z["ok"]:
                    k = (z["site"], z["why"])
                    faults.setdefault(k, []).append(str(run["round"]))
        lines += ["**" + label(row["profile"]) + "**", ""]
        if row["state"] != "ok":
            lines.append(ERRORS.get(row["state"], row["state"]))
        elif not faults:
            lines.append("Сбоев в проведённых запросах нет.")
        else:
            for (host, reason), rnds in faults.items():
                lines.append(f"- {host} · `{reason}` · серии {', '.join(rnds)}")
        lines += [""]
    lines += [
        "Каждое сочетание проверялось на своём порту. Сравнение не отделяет влияние порта от влияния транспорта или цели REALITY. Действующий маршрут не переключался.",
        "",
    ]
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("Сводка", path)
