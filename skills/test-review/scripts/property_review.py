"""Read-only, local evidence view for independent reviewers. Never decide test semantics."""
from pathlib import Path
import re


def require(condition, message):
    if not condition:
        raise ValueError(message)


def excerpt(text, limit=240):
    return text if len(text) <= limit else text[:limit] + "…"


def capture(failures, directory, targets, report):
    """Use only the original bytes being checked. Keep references, not an entire Jest report."""
    failed = {}
    for case in report["testResults"][0]["assertionResults"]:
        if case["status"] == "failed":
            name = case["fullName"]
            require(name not in failed and len(case["failureMessages"]) == 1, "Ambiguous red example")
            failed[name] = case["failureMessages"][0]
    for target in targets:
        label, name = target["task"], target["name"]
        require(label not in failures and name in failed, "Missing or duplicate failure " + label)
        # Keep a short local diagnostic, without traces, temp paths or the editor environment.
        message = re.split(r"(?m)^[ \t]*at\s+", failed[name], maxsplit=1)[0].strip()
        if not message:
            message = "В отчёте только стек. Сверь исходное падение и не делай вывод о значениях"
        failures[label] = dict(line=target["line"], matcher=target["matcher"], name=name,
                               reports=directory.parent.name + "/" + directory.name, failure=excerpt(message))


JS_PART = re.compile(
    r"""\[\s*['"](?P<field>[\w$]+)['"]\s*\]|"""
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|"""
    r"/\*.*?\*/|//[^\n]*", re.S)


def clean_js(text):
    """Mask quoted text before recognizing comments, preserving simple bracket reads."""
    def mask(match):
        if match["field"]:
            return "." + match["field"]
        return " " if match[0].startswith("/") else "0"
    return re.sub(r"[!?]\s*\.", ".", JS_PART.sub(mask, text))


def operand(source, matcher):
    text = clean_js(source)
    prefix = re.split(r"\.\s*" + re.escape(matcher) + r"\s*\(", text, maxsplit=1)[0].rstrip()
    starts = list(re.finditer(r"\bexpect\s*\(", prefix))
    if not starts or not prefix.endswith(")"):
        return ""
    return prefix[starts[-1].end():-1].strip()


def projection(observe, source, matcher):
    """Only direct reads have an automatic verdict. Wrappers and aliases need a trace."""
    path = clean_js(observe.strip())
    expected = re.fullmatch(r"result\s*\.\s*([\w$]+)", path)
    if not expected:
        return "trace" if re.match(r"result\s*(?:\.|\[)", path) else "effect"
    expr = operand(source, matcher)
    expr = re.sub(r"\s+as\s+[\w$]+$|!$", "", expr).strip()
    while expr.startswith("(") and expr.endswith(")"):
        expr = expr[1:-1].strip()
    named = re.fullmatch(r"result\s*\.\s*([\w$]+)", expr)
    if named:
        return "direct" if named[1] == expected[1] else "conflict"
    # Do not let a wrapper disguise a wrong input as the wanted output.
    inner = re.fullmatch(r"[\w$]+\(\s*result\s*\.\s*([\w$]+)\s*\)(?:\.[\w$]+)?", expr)
    if inner and inner[1] != expected[1]:
        return "conflict"
    if re.search(r"\bresult\b", expr):
        return "trace"
    call = re.fullmatch(r"(?:await\s+)?([\w$]+)\(([^;\n]*)\)\s*\.\s*([\w$]+)", expr)
    if call:
        # A chain of the same function can be a repeated operation. Different
        # functions may be a legitimate conversion of the result.
        if any(name != call[1] for name in re.findall(r"([\w$]+)\s*\(", call[2])):
            return "trace"
        if re.search(r"\.\s*" + re.escape(expected[1]) + r"\b", call[2]):
            return "trace"
        return "direct" if call[3] == expected[1] else "conflict"
    return "trace"


def linked_trace(source, number, item, observe, checker):
    """Check simple alias bindings, without pretending to resolve arbitrary JS data flow."""
    cited = clean_js(source[number-1]).strip()
    if not cited or cited.startswith(("*", "#")):
        return False
    # Ignore test titles and message literals. Bracket property reads are normalized first.
    context = checker.assertion_context(source, item["line"])
    value = operand(context, item["matcher"])
    expected = re.fullmatch(r"result\s*\.\s*([\w$]+)", clean_js(observe.strip()))
    alias = re.fullmatch(r"[\w$]+", value)
    if expected and alias:
        binding = re.search(r"(?<![\w$.])" + re.escape(value) + r"\s*=(?!=|>)\s*([^;]+)", cited)
        if binding:
            rhs = binding[1].strip()
            if projection(observe, "expect(" + rhs + ").toBe(", "toBe") == "conflict":
                return False
            return bool(re.search(r"\.\s*" + re.escape(expected[1]) + r"(?![\w$])", rhs)
                        or re.match(r"(?:await\s+)?[\w$.]+\(", rhs))
        destructured = re.search(r"\{([^{}]*)\}\s*=\s*\S", cited)
        if destructured:
            for field in destructured[1].split(","):
                key, _, name = field.partition(":")
                if value == (name or key).strip():
                    return key.strip() == expected[1]
            return False
    names = set(re.findall(r"([\w$]+)\s*\(", value))
    for name in names:
        ident = re.escape(name)
        if re.search(r"\b(?:const|let|var|function)\s+" + ident + r"\s*[=(]", cited):
            return True
        if re.search(r"\b(?:const|let|var|import)\s*\{[^}]*\b" + ident + r"\b[^}]*\}", cited):
            return True
        if number == item["line"] and re.search(r"\b" + ident + r"\s*\(", cited):
            return True
    fields = re.findall(r"[\w$]+", observe)
    if fields and re.search(r"\.\s*" + re.escape(fields[-1]) + r"(?![\w$])", cited):
        return bool((not alias and number == item["line"]) or
                    re.search(r"(?<![\w$])" + re.escape(value) + r"(?![\w$])", cited))
    return False


def scenario(root, change, row, runner, cache):
    cap, requirement = row["ancestors"]
    if cap not in cache:
        catalog = {}
        for folder, main in ((change / "specs", False), (root / "openspec/specs", True)):
            path = folder / cap / "spec.md"
            rel = path.relative_to(root).as_posix()
            if not path.is_file():
                continue
            body = runner.io.child(root, rel).read_text(encoding="utf-8-sig")
            records, _ = runner.pc.parse_source(body, main)
            for (operation, title), (_, scenarios) in records.items():
                if operation != "REMOVED" and title not in catalog:
                    catalog[title] = (rel, scenarios)
        cache[cap] = catalog
    heading = runner.pc.norm(requirement)
    title = runner.pc.norm(row.get("scenario", row["title"]))
    rel, scenarios = cache[cap].get(heading, (None, {}))
    require(title in scenarios, "Сверь сценарий в OpenSpec - " + heading + " / " + title)
    return dict(spec=rel, requirement=heading, title=title,
                when_then=excerpt("\n".join(scenarios[title]).strip(), 480))


def prepare(state, rows, failures, runner, files):
    root, change = Path(state["module"]), Path(state["directory"])
    catalog, tests, scenarios, groups, cases = {}, {}, {}, {}, {}
    for label, row in rows.items():
        spec, test = row["contract"], row["file"]
        parent = row.get("parent", label)
        if parent not in scenarios:
            scenarios[parent] = scenario(root, change, row, runner, catalog)
        if test not in tests:
            path = runner.path_in_module(root, test)
            raw = path.read_bytes()
            require(runner.io.sha(raw) == files.get(test), "Изменился тест " + test)
            tests[test] = raw.decode("utf-8").splitlines()
        require(label in failures, "Нет первого отчёта о падении " + label)
        fact = failures[label]
        line, matcher = fact["line"], fact["matcher"]
        require(fact["name"] == row["name"] and 0 < line <= len(tests[test]), "Сверь цель " + label)
        expression = runner.checker.assertion_context(tests[test], line).strip()
        effect = {k:v for k,v in spec.items() if k != "variants"}
        group = groups.setdefault(runner.io.key(effect), dict(target=effect, ids=[]))
        group["ids"].append(label)
        cases[label] = dict(fact, file=test, assertion=excerpt(expression), scenario=parent,
                            read=projection(spec["observe"], expression, matcher))
    return dict(groups=list(groups.values()), cases=cases, scenarios=scenarios,
                phases=["passed", "failed", "passed"], restored=True)


def page(info, key, start, count):
    """Recover a truncated CLI preview only if the entire snapshot still matches."""
    require(info.get("key") == key and info.get("property_checks"), "Изменился ключ ревью. Сверь весь снимок")
    view = info["property_checks"]
    ids = list(view["cases"])
    require(start.isdecimal() and count.isdecimal() and 0 <= int(start) < len(ids) and 1 <= int(count) <= 128,
            "Укажи смещение от нуля и число целей от 1 до 128")
    begin = int(start)
    labels = ids[begin:begin + int(count)]
    chosen = set(labels)
    cases = {k:view["cases"][k] for k in labels}
    groups = [dict(g, ids=[k for k in g["ids"] if k in chosen])
              for g in view["groups"] if chosen.intersection(g["ids"])]
    scenarios = {c["scenario"]:view["scenarios"][c["scenario"]] for c in cases.values()}
    end = begin + len(labels)
    return dict(key=key, offset=begin, total=len(ids), next=end if end < len(ids) else None,
                property_checks=dict(view, cases=cases, groups=groups, scenarios=scenarios))


def validate(lines, view, properties, root, files, runner):
    cases = view["cases"]
    groups = {label:i for i, group in enumerate(view["groups"]) for label in group["ids"]}
    require(set(properties) == set(cases) == set(groups), "Сверь все ID и источники")
    checked, sources = set(), {}
    for line in lines:
        if not line.startswith("property "):
            continue
        kind, _, rest = line.partition(" | ")
        ids, _, note = rest.partition(" | ")
        labels = [s.strip() for s in ids.split(",")]
        require(kind in ("property checked", "property traced")
                and all(k in cases for k in labels) and len({groups[k] for k in labels}) == 1,
                "Проверь каждую группу свойств отдельно")
        group = view["groups"][groups[labels[0]]]
        observe = group["target"]["observe"]
        require(note.startswith(observe + " | "), "Укажи точный observe и наблюдавшееся различие")
        fact = note[len(observe + " | "):]
        if kind == "property traced":
            location, _, fact = fact.partition(" | ")
            path, _, number = location.rpartition(":")
            require(path in files and number.isdecimal() and path in {cases[k]["file"] for k in labels}
                    and all(cases[k]["file"] == path for k in labels), "Укажи путь и строку в том же тесте")
            if path not in sources:
                raw = runner.path_in_module(root, path).read_bytes()
                require(runner.io.sha(raw) == files[path], "Изменился тест " + path)
                sources[path] = raw.decode("utf-8").splitlines()
            source = sources[path]
            require(0 < int(number) <= len(source) and all(
                    linked_trace(source, int(number), cases[k], observe, runner.checker) for k in labels),
                    "Укажи строку, связанную с чтением свойства или преобразованием")
        for label in labels:
            require(label not in checked, "Повтор подтверждения " + label)
            item = cases[label]
            require(item["read"] != "conflict", label + " - проверено другое поле. Оформи замечание")
            require(item["read"] != "trace" or kind == "property traced",
                    label + " - нужна property traced со ссылкой на преобразование")
            checked.add(label)
        require(len(fact.strip()) >= 8, "Опиши конкретное наблюдение при поломке")
    require(checked == set(properties), "Подтверди каждое свойство через property checked или property traced")
