"""Derived metrics only. Never used for acceptance, never expose input strings in the portable summary."""
import math
import os
from pathlib import Path
import re


PHASES = ("setup", "writing", "jest", "mutations", "coverage", "delivery")
COMPONENTS = ("launcher", "node", "dependencies", "helpers", "process", "unknown")
FAILURES = ("runtime", "mutations", "runs", "lists", "coverage", "binding")


def seconds(value):
    return type(value) in (float, int) and 0 <= value <= 10**10 and math.isfinite(value)


def phases(data, duration, wait):
    if (not isinstance(data, dict) or not data or not seconds(duration)
            or not all(k in PHASES and seconds(v) for k, v in data.items())
            or sum(data.values()) + (wait or 0) > duration):
        raise ValueError("Use measured, disjoint phase durations within the Apply interval")
    return data


def event(role, seq, row, result=None):
    """Only numeric fields and a fixed vocabulary cross the disclosure boundary."""
    start, end, total = (row.get(k) for k in ("started", "ended", "seconds"))
    valid = (seconds(start) and seconds(end) and seconds(total) and end - start == total)
    wait = row.get("wait")
    recorded = seconds(wait) and seconds(total) and wait <= total
    part = {}
    if row.get("phases"):
        try:
            part = phases(row["phases"], total, wait if recorded else None)
        except ValueError:
            pass
    return dict(stage=role, number=seq, start=start if valid else None, end=end if valid else None,
                anchor=start if seconds(start) and (not seconds(end) or start <= end) else None,
                finish=end if seconds(end) and (not seconds(start) or end >= start) else None,
                seconds=total if seconds(total) else None, wait=wait if recorded else None,
                resumed=row.get("resumed") if type(row.get("resumed")) is bool else None, phases=part,
                reused_start=row.get("reused_start") is True,
                environment_changes=[key for key in ("settings", "locale", "paths", "terminal")
                                     if key in (row.get("environment_changes") or [])],
                mode=row.get("mode") if row.get("mode") in ("full", "focus") else None,
                result=result if result in ("ok", "changes", "limited", "started", "done", "partial",
                                             "final", "discussion", "blocked", "review-plan", "review-tests") else None)


def timeline(events):
    ordered = sorted((e for e in events if e["start"] is not None), key=lambda e: e["start"])
    anchors = [e for e in events if e.get("anchor") is not None]
    initial = min(anchors, key=lambda e: e["anchor"]) if anchors else None
    first = initial["anchor"] if initial else None
    last = max((e["finish"] for e in events if e.get("finish") is not None and
                first is not None and e["finish"] >= first), default=None)
    stop = first
    covered = 0
    repeated = overlaps = 0
    starts = set()
    gaps, boundaries = [], []
    preceding = initial

    def gap(duration, left, right):
        def label(item):
            return dict(stage=item["stage"], number=item["number"]) if item else None
        gaps.append(duration)
        boundaries.append(dict(seconds=duration, left=label(left), right=label(right)))
    cr = min((e["finish"] for e in events if e["stage"] == "verify" and e["result"] in ("discussion", "final")
              and e.get("finish") is not None and first is not None and e["finish"] >= first), default=None)
    for e in ordered:
        start, end = e["start"], e["end"]
        if start in starts:
            repeated += 1
        starts.add(start)
        if start < stop:
            overlaps += 1
        elif start > stop:
            gap(start-stop, preceding, e)
        if end > stop:
            preceding = e
        covered += max(0, end - max(stop, start))
        stop = max(stop, end)
    # Absolute timestamps stay local. The first verdict is a candidate, not an assertion of CR quality.
    if last is not None and last > stop:
        gap(last-stop, preceding, next(e for e in events if e["finish"] == last))
    return dict(span=last-first if last is not None else None, covered=covered if ordered else None,
                unassigned=sum(gaps) if last is not None else None, largest_gaps=sorted(gaps, reverse=True)[:3],
                gaps=boundaries, overlaps=overlaps, repeated_starts=repeated, missing=len(events)-len(ordered),
                invalid_resume=sum(e.get("reused_start", False) for e in events),
                waiting_unknown=sum(e["wait"] is None for e in events),
                first_verdict=cr-first if cr is not None and first is not None else None,
                start_stage=initial["stage"] if initial else None,
                stages=[{k: v for k, v in e.items() if k not in ("start", "end", "anchor", "finish")}
                        for e in ordered + [e for e in events if e["start"] is None]])


def current(state, proofs, io, rechecked=None, active_mutation=False):
    active = state["current"]
    def status(role):
        if role not in active:
            return None
        result = state["reports"][role]["result"]
        return result if result in ("ok", "changes", "limited", "done", "partial", "discussion", "final",
                                    "blocked", "review-tests", "review-plan") else None
    proof = proofs.get("tests") or {}
    diagnostic = proof.get("diagnostic") or {}
    failure = diagnostic.get("failed")
    counts = proof.get("suite_counts") or {}
    categories = [p.get("categories") or {} for p in proofs.values()]
    pending = bool(state["questions"].get("pending") or state["questions"].get("issues")
                   or state["questions"].get("incoming_answer") or state.get("needs_update"))
    route = state["route"]["action"]
    safe = route if route in ("qa-update", "qa-apply", "qa-verify", "review-tests", "review-plan",
                              "collect-evidence", "team-decision", "inspect-findings", "check-apply",
                              "complete", "inspect-verify", "recover-mutation") else None
    bound = bool(rechecked and not pending and not active_mutation and status("tests")
                 and proof.get("verified") and status("apply") and proof.get("delivery")
                 and proof["delivery"] == state["reports"]["apply"].get("digest"))
    confirmed = bool(bound and status("tests") == "ok" and not proof.get("open")
                     and isinstance((proof.get("mutations") or {}).get("targets"), list))
    mutation = proof.get("mutations") or {}
    ticks = None
    if "directory" in state:
        text = io.file(Path(state["directory"]) / "tasks.md").read_text(encoding="utf-8")
        marks = re.findall(r"(?m)^[ \t]*[-+*][ \t]+\[([ xX])\]", text)
        ticks = dict(total=len(marks), marked=sum(m.lower() == "x" for m in marks))
    return dict(verdict=None if pending or active_mutation or rechecked is False else status("verify"),
                route=safe, pending=pending, active_mutation=active_mutation,
                plan=status("plan"), apply=status("apply"), tests=status("tests"),
                open_questions=len(state["questions"]["open"]), tasks=ticks,
                mutations_reviewed=confirmed, runs_bound=bool(bound and proof.get("runs")),
                full_acceptance=bool(confirmed and proof.get("runs") and status("apply") == "done"
                                     and status("verify") == "final"),
                review_evidence=bool(confirmed and proof.get("runs")) if status("tests") and proof else None,
                open_findings={key: sum(len(group.get(key, [])) for group in categories) for key in
                               ("plan_fixes", "test_fixes", "evidence", "team_decision", "unclassified")},
                suites={k: counts[k] for k in ("unit", "integration")
                        if bound and proof.get("runs") and type(counts.get(k)) is int and counts[k] >= 0},
                reviewed_targets=len(mutation["targets"]) if confirmed else None,
                reviewed_scenarios=len(mutation.get("scenarios", mutation["targets"])) if confirmed else None,
                reviewed_individual=len(mutation.get("manual", [])) if confirmed else None,
                pending_checks=[k for k in FAILURES if k in diagnostic.get("pending", [])],
                integrity={k:v for k,v in diagnostic.get("integrity", {}).items()
                           if k in (*FAILURES, "package", "index") and v in ("intact", "changed", "missing", "unavailable")},
                environment=[k for k in ("settings", "locale", "paths", "terminal", "other")
                             if k in diagnostic.get("environment", [])],
                failed=failure if failure in FAILURES else None,
                components=[k for k in COMPONENTS if k in diagnostic.get("components", [])])


def storage(task):
    """Count ordinary files inside one change. Never walk through links or disclose filenames."""
    files = size = skipped = 0
    allocated = 0
    sections = {"tmp":0, "backups":0, "installs":0, "other":0}
    queue = [task] if task.exists() else []
    while queue:
        try:
            with os.scandir(queue.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        queue.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        stat = entry.stat(follow_symlinks=False)
                        size += stat.st_size
                        parts = Path(entry.path).relative_to(task).parts
                        category = {"tmp":"tmp", "mutation-backup":"backups"}.get(parts[0], "other")
                        if parts[0].startswith("clean-install-") or (
                                parts[0] == "tmp" and len(parts) > 1 and parts[1].startswith("clean-install-")):
                            category = "installs"
                        sections[category] += stat.st_size
                        if allocated is not None:
                            allocated = allocated + stat.st_blocks * 512 if hasattr(stat, "st_blocks") else None
                        files += 1
                    else:
                        skipped += 1
        except OSError:
            skipped += 1
    return dict(files=files, bytes=size, skipped=skipped, allocated_bytes=allocated, section_bytes=sections)


def snapshot(state, role, number, metrics, io, *, proof=None, observations=None):
    """A small historical record, readable when the client cannot run the tools. Never a gate."""
    data = event(role, number, metrics, state["reports"][role]["result"])
    duration = {k:data[k] for k in ("seconds", "wait", "resumed", "phases")}
    duration["work"] = None if data["wait"] is None else data["seconds"] - data["wait"]
    duration.update(reused_start=data["reused_start"], environment_changes=data["environment_changes"])
    proofs = {role: proof} if proof else {}
    now = current(state, proofs, io)
    summary = dict(source="saved", fresh=False, stage=role, number=number, result=data["result"],
                   time=duration, recorded_route=now["route"], questions=now["open_questions"],
                   tasks=now["tasks"], apply=now["apply"], tests=now["tests"])
    if proof:
        summary.update(findings=now["open_findings"], failed=now["failed"], components=now["components"],
                       pending_checks=now["pending_checks"], integrity=now["integrity"], environment=now["environment"],
                       evidence_verified=proof.get("verified") is True if role == "tests" else None)
        if role == "tests":
            summary["runs_bound"] = bool(proof.get("verified") and proof.get("runs"))
            summary["mutations_reviewed"] = bool(proof.get("verified") and proof.get("mutations")
                                                  and data["result"] == "ok")
    if observations:
        summary["observations"] = observations
    return summary


def readable(summary, state):
    stats = summary["time"]
    now = summary["current"]
    def show(value):
        return "нет данных" if value is None else str(value)
    verdict = now["verdict"]
    lines = ["## Итог текущей версии", "",
             f"- CR. {verdict or 'нет актуального Verify'}. Вопросов владельцу {now['open_questions']}.",
             f"- Техническая проверка. Apply {show(now['apply'])}, ревью {show(now['tests'])}. "
             f"Целей с принятым ревью {show(now['reviewed_targets'])}, "
             f"из них индивидуальных {show(now['reviewed_individual'])}.",
             "- Архив. " + ("Проверить допуск и отдельное согласие." if verdict == "final"
                             else "Недоступен до final."),
             "- Актуальная цепочка. " + (" → ".join(
                 "[" + key + "](" + Path(state["reports"][key]["path"]).name + ")"
                 for key in state["current"] if key != "verify" or verdict) or "нет"),
             "- История. Снимки before, review-sources, журнал и первичные JSON нужны для сверки и возврата. "
             "Временные материалы в tmp не удалять автоматически."]
    lines.append("- Приёмка мутаций по ревью " + ("подтверждена" if now["mutations_reviewed"] else "не подтверждена") +
                 ". Привязка двух прогонов и замера к проверенной версии " +
                 ("подтверждена." if now["runs_bound"] else "не подтверждена."))
    if now.get("previous_drafts"):
        lines.append(f"- Прежних черновиков Apply {now['previous_drafts']}. Сверяйте текущий delivery.draft.")
    if now["active_mutation"]:
        lines.append("- Приоритет. Восстановить исходник по журналу до продолжения.")
    elif now["tests"] == "ok" and not now["review_evidence"]:
        lines.append("- Для текущего состояния полный набор доказательств не подтверждён.")
    if now["tasks"]:
        lines.append(f"- Задач отмечено {now['tasks']['marked']} из {now['tasks']['total']}.")
    if now["suites"]:
        lines.append("- Тесты по данным ревью. " + ", ".join(f"{k} {v}" for k, v in now["suites"].items()))
    if now["failed"]:
        if now["environment"]:
            lines.append("- Различия окружения по группам. " + ", ".join(now["environment"]) + ".")
        if now["integrity"]:
            lines.append("- Наличие и совпадение файлов без оценки смысла. " +
                         ", ".join(f"{k} {v}" for k, v in now["integrity"].items()) + ".")
        lines.append("- Подтверждение остановлено на " + now["failed"] +
                     (" (" + ", ".join(now["components"]) + ")" if now["components"] else "") + ".")
        if now["pending_checks"]:
            lines.append("- Осталось проверить " + ", ".join(now["pending_checks"]) + ".")
    lines += ["", "## Время в секундах", "",
              f"- Начало по записям {show(stats['start_stage'])}. До первого discussion или final "
              f"{show(stats['first_verdict'])}. Пригодность CR оценивается отдельно.",
              f"- Окно {show(stats['span'])}, объединение интервалов {show(stats['covered'])}, "
              f"вне интервалов {show(stats['unassigned'])}. Причины пауз неизвестны.",
              f"- Пересечений {stats['overlaps']}, повторных стартов {stats['repeated_starts']}, "
              f"без корректных границ {stats['missing']}. Суммы строк могут пересекаться."]
    if stats["invalid_resume"]:
        lines.append(f"- Повторно передан прежний старт Apply. Длительность неизвестна в {stats['invalid_resume']} случаях.")
    for row in stats["stages"]:
        if row["stage"] == "apply" and (row["phases"] or row["resumed"]):
            kind = {True:"продолжение", False:"начало", None:"старт неизвестен"}[row["resumed"]]
            lines.append(f"- Apply {row['number']}, {kind}. " +
                         ", ".join(f"{k} {v}" for k, v in row["phases"].items()))
    return lines + [""]
