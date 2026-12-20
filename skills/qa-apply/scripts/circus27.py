"""Additional independent measurements for the reduced Jest 27.5.1 --json schema."""
import json
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent


def configuration(io, command, root, flags, timeout):
    def show(extra):
        result = subprocess.run([*command, *flags, *extra, "--showConfig"], cwd=root,
                                env=io.environment(), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=True)
        config = json.loads(result.stdout, object_pairs_hook=io.unique)
        io.require(config["version"] == "27.5.1" and len(config["configs"]) == 1,
                   "Expected a single Jest 27.5.1 project")
        io.require(not config["globalConfig"].get("testResultsProcessor")
                   and not config["configs"][0].get("testResultsProcessor"),
                   "Custom testResultsProcessor requires individual review")
        return config["configs"][0], config["globalConfig"].get("reporters")

    source, reporters = show([])
    circus = io.child(root, "node_modules/jest-circus/runner.js")
    io.require(source["testRunner"] == str(circus) and source.get("injectGlobals", True)
               and source["testLocationInResults"] and not source.get("testResultsProcessor")
               and reporters in (None, [["default", {}]]), "Custom Jest runner or reporters require review")
    hook = str(io.file(HERE / "assertions27.cjs"))
    reporter = str(io.file(HERE / "circus27.cjs"))
    setup = source["setupFilesAfterEnv"] + [hook]
    extra = ["--setupFilesAfterEnv=" + f for f in setup] + ["--reporters=default", "--reporters=" + reporter]
    updated, actual = show(extra)
    io.require(updated["setupFilesAfterEnv"] == setup and updated["testRunner"] == source["testRunner"]
               and actual == [["default", {}], [reporter, {}]], "Could not preserve existing Jest setup")
    return extra


def supplement(io, path, data):
    """Match both sidecars to the unmodified CLI result, including skipped rows."""
    native = io.load(path.with_name(path.name + ".circus"))
    counts = io.load(path.with_name(path.name + ".assertions"))
    io.require(len(data["testResults"]) == 1, "Expected a single suite")
    merge(io.require, data["testResults"][0], native, counts)
    return data


def merge(require, suite, native, counts):
    rows = suite["assertionResults"]
    require(native["path"] == suite["name"] and len(native["rows"]) == len(rows), "Wrong circus result")
    calls = {}
    for item in counts:
        require(item["fullName"] not in calls and type(item["count"]) is int and item["count"] > 0,
                   "Missing assertions or repeated target")
        calls[item["fullName"]] = item["count"]
    for row, raw in zip(rows, native["rows"]):
        require(all(row[key] == raw[key] for key in ("fullName", "status", "location")),
                   "Circus and Jest disagree")
        if row["status"] in ("passed", "failed"):
            name = row["fullName"]
            require(name in calls and type(raw["invocations"]) is int and raw["invocations"] == 1
                       and not raw.get("retryReasons") and raw.get("failing", False) is False,
                       "Missing, retried or unsupported assertion")
            # This runner has no test.failing. The hook rejects it if present.
            observed = dict(failing=False, invocations=raw["invocations"], numPassingAsserts=calls.pop(name),
                            failureDetails=raw["failureDetails"], retryReasons=raw.get("retryReasons", []))
            require(all(k not in row or row[k] == v for k,v in observed.items()), "Conflicting Jest detail")
            row.update(observed)
    require(not calls, "Unexpected test ran")


def hashes(io, folder):
    return {name: io.digest_file(io.file(folder / name))
            for phase in ("before", "during", "after")
            for name in (phase + ".json.circus", phase + ".json.assertions")}
