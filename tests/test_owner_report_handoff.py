"""Public Git transport of *saved* reports. All input rows and remotes here are fictional."""

import csv
import gzip
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import export_owner_handoff as share  # noqa: E402
import offline_m5_turn_ladder as replay  # noqa: E402

BRANCH = "arena/5607d66c-trade-mcp"
PRIVATE = "DO_NOT_PUBLISH-private-workstation-ticket"


def save(path, obj):
    path.write_bytes(gzip.compress(json.dumps(obj).encode()))


def records(path):
    return list(map(json.loads, path.read_text().splitlines()))


@pytest.fixture
def reports(tmp_path, capsys):
    live = tmp_path / "live"
    sata = tmp_path / "sata"
    live.mkdir()
    sata.mkdir()
    name = "s1_ticks_XAUUSD_i_20210101.jsonl"
    start = 1609459200

    def tape(path, verified):
        with path.open("w") as f:
            for s in range(0, 42 * 60, 10):
                b = round(55.2345678 + min(s, 2000) * 0.0004 - max(0, s - 2000) * 0.003, 8)
                clocks = (
                    {"ts_basis": "mt5_chart", "received_ts_utc": start + s + 0.2}
                    if verified
                    else {}
                )
                print(
                    json.dumps(
                        dict(
                            ts=start + s + 7200, bid=b, ask=b + 0.1, m1={"bias": PRIVATE}, **clocks
                        )
                    ),
                    file=f,
                )

    tape(live / name, True)
    tape(sata / name, False)
    tape(live / name.replace("20210101", "20201231"), False)
    tape(live / name.replace("XAUUSD", "AUDJPY"), True)  # no USDJPY for conversion
    journal = "gold_demo_v5_trades.jsonl"
    (live / journal).write_text("{}\n")
    (live / "orders.jsonl").write_text(PRIVATE)
    (sata / "weird-utf16.tsv").write_text(PRIVATE, encoding="utf16")
    assert (
        replay.main(
            [
                "--owner-regimes",
                "--day",
                "2021-01-01",
                "--before-utc",
                "00:41:00",
                "--legacy-prefix",
                "--previous-days",
                "1",
                "--symbols",
                "XAUUSD_i",
                "AUDJPY_i",
                "WTI_i",
                "--logs-dir",
                str(live),
                "--fee-per-lot",
                "1.5",
                "--json",
            ]
        )
        == 0
    )
    study = json.loads(capsys.readouterr().out)
    # Raw fields that must not leak even when nested right alongside the requested statistics.
    m = study["separate_days"][-1]["symbols"]["XAUUSD_i"]["VERIFIED"]["owner"]
    assert m["warm_quotes"] and m["first_entries"]["ALIGN"]
    m["first_entries"]["ALIGN"][0].update(ticket=PRIVATE, entry=876543210)
    m["timing_vs_native"]["S1_WARM"]["examples"] = [{"model_fill": 876543210, "extra": PRIVATE}]
    m["arms"]["ALIGN"]["private_note"] = PRIVATE
    study["separate_days"][-1]["recorded"] = {
        "realized_account_value": 987654321,
        "private_ledger": PRIVATE,
    }
    rp = tmp_path / "owner-regimes-2021-01-01-abcdef789012.json.gz"
    save(rp, study)
    # A growing prefix, another independent root with the same basename, and no re-run.
    with (live / journal).open("a") as f:
        print(json.dumps({"comment": PRIVATE}), file=f)
    inventory, local = share.inv.inspect([live, sata], prior=rp)
    ip = tmp_path / "inventory.json.gz"
    inventory["private_index"] = local
    save(ip, inventory)
    return ip, rp


def test_public_projection_matches_producer_table_and_removes_private_fields(tmp_path, reports):
    ip, rp = reports
    out = tmp_path / "out"
    out.mkdir()
    before = [p.read_bytes() for p in reports]
    study = json.loads(gzip.decompress(before[1]))
    inv = json.loads(gzip.decompress(before[0]))
    key = share.export(out, [ip, rp])
    assert key.startswith("2021-01-01-")
    assert {p.name for p in out.iterdir()} == {
        "coverage.jsonl",
        "model-summary.jsonl",
        "comparisons.tsv",
    }
    text = "".join(p.read_text() for p in out.iterdir())
    for token in (
        PRIVATE,
        str(tmp_path),
        "876543210",
        "987654321",
        "55.2345678",
        "first_entries",
        "examples",
        "recorded_next_closed_wave",
        "private_index",
        "trades.jsonl",
        "s1_ticks_",
        next(r["sha256"] for r in inv["files"] if "sha256" in r),
    ):
        assert token not in text
    stream = io.StringIO()
    share.owner.comparison_table(study, stream)
    assert (out / "comparisons.tsv").read_text() == stream.getvalue()
    t = list(csv.DictReader(io.StringIO(stream.getvalue()), delimiter="\t"))
    assert {r["clock"] for r in t} == set(share.DOMAINS)
    rows = records(out / "model-summary.jsonl")
    assert rows[0]["comparison_root"] == 1 and rows[0]["matched_input_prefixes"] == 4
    assert [r["fee_per_lot"] for r in rows if r["type"] == "day"] == [1.5, 1.5]
    assert all(r["status"] == "missing_day_tape" for r in rows if r.get("symbol") == "WTI_i")
    assert any(r.get("status") == "missing_usd_conversion" for r in rows)
    a = next(r for r in rows if r.get("policy") == "ALIGN" and r["clock"] == "LEGACY_CHART")
    assert set(a["by_entry_session"]) == {"NO_UTC"}
    b = next(
        r
        for r in rows
        if r["type"] == "domain" and r.get("warm_quotes") and r["clock"] == "LEGACY_CHART"
    )
    assert b["skipped_policies"] == {"TEHRAN_1_2": "requires verified receipt"}
    c = records(out / "coverage.jsonl")
    assert c[0]["root_1_checks"] == {"same_prefix_now_longer": 1, "same_bytes": 3}
    assert sum(r["type"] == "file" for r in c) == len(inv["files"])
    assert any(r.get("reason") == "utf16_text_requires_adapter" and r["root"] == 2 for r in c)
    assert any(r.get("reason") == "orders_control_or_state" for r in c)
    assert [r["root"] for r in c if "verified_receipt" in r.get("coverage", {})] == [1, 1]
    assert any(
        r.get("field_evidence", {}).get("m1.context")
        and r.get("prior_prefix") == "no_comparison"
        and r["root"] == 2
        for r in c
    )
    assert before == [p.read_bytes() for p in reports]
    out2 = tmp_path / "again"
    out2.mkdir()
    assert share.export(out2, [rp, ip]) == key


def test_pair_requires_matching_bytes_and_window_but_either_can_be_shared_alone(tmp_path, reports):
    ip, rp = reports
    out = tmp_path / "out"
    out.mkdir()
    inventory = share.load(ip)
    row = next(r for r in inventory["files"] if r.get("verified_coverage_window_utc"))
    for field, replacement in [
        ("sha256", "0" * 64),
        ("prior_prefix", "different_prefix"),
        ("verified_coverage_window_utc", None),
    ]:
        old = row[field]
        row[field] = replacement
        save(ip, inventory)
        with pytest.raises(share.InvalidReport, match="does not match"):
            share.export(out, [ip, rp])
        assert not list(out.iterdir())
        row[field] = old
    assert share.export(out, [ip]).startswith("inventory-") and list(out.iterdir()) == [
        out / "coverage.jsonl"
    ]
    out2 = tmp_path / "single"
    out2.mkdir()
    share.export(out2, [rp])
    assert records(out2 / "model-summary.jsonl")[0]["comparison_root"] is None


def test_reject_wrong_inputs_unsafe_labels_and_non_numeric_values_before_writing(
    tmp_path, reports, monkeypatch
):
    ip, rp = reports
    out = tmp_path / "out"
    out.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    linked = other / ip.name
    linked.symlink_to(ip)
    with pytest.raises(share.InvalidReport, match="regular gzip"):
        share.export(out, [linked])
    with pytest.raises(share.InvalidReport, match="never the private"):
        share.export(out, [tmp_path / "local-index.json"])
    data = share.load(rp)
    arm = data["separate_days"][-1]["symbols"]["XAUUSD_i"]["VERIFIED"]["owner"]["arms"]["ALIGN"]
    for value in (True, float("inf"), PRIVATE, {PRIVATE: 1}):
        arm["net"] = value
        save(rp, data)
        with pytest.raises(share.InvalidReport, match="non-numeric"):
            share.export(out, [rp])
    arm["net"] = 0
    arm["by_entry_session"][PRIVATE] = {}
    save(rp, data)
    with pytest.raises(ValueError):
        share.export(out, [rp])
    monkeypatch.setattr(share, "BUNDLE_LIMIT", 1)
    with pytest.raises(share.InvalidReport, match="exceeds"):
        share.export(out, [ip])
    assert not list(out.iterdir())


def test_isolated_cli_rejects_malformed_or_truncated_without_echoing_content(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    p = tmp_path / "inventory.json.gz"
    for b in (PRIVATE.encode(), gzip.compress(PRIVATE.encode())[:-4], gzip.compress(b"{}")):
        p.write_bytes(b)
        r = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(ROOT / "scripts/export_owner_handoff.py"),
                str(out),
                str(p),
            ],
            capture_output=True,
            text=True,
        )
        assert (
            r.returncode == 2
            and not r.stdout
            and PRIVATE not in r.stderr
            and not list(out.iterdir())
        )


@pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("script"),
    reason="Linux owner Git workflow with a local pseudo-terminal",
)
def test_git_handoff_only_pushes_reviewed_public_files_to_one_branch(tmp_path, reports):
    # Route ONLY clone/fetch/push to a throwaway bare origin. No GitHub access, identity or secrets.
    git = shutil.which("git")
    home = tmp_path / "home"
    home.mkdir()
    seed = tmp_path / "seed"
    seed.mkdir()
    remote = tmp_path / "remote.git"
    url = "https://github.com/enigmafarsco-lang/trade-mcp.git"
    env = dict(
        HOME=str(home),
        PATH=os.defpath,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="file",
        GIT_TERMINAL_PROMPT="0",
        GIT_AUTHOR_NAME="Test",
        GIT_COMMITTER_NAME="Test",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_EMAIL="test@example.invalid",
    )

    def run(*args, cwd=seed, ok=True, answer=None):
        return subprocess.run(
            args,
            cwd=cwd,
            env=env,
            input=answer,
            check=ok,
            text=True,
            capture_output=True,
            timeout=30,
        )

    run(git, "init", "-b", BRANCH)
    (seed / "scripts").mkdir()
    for name in (
        "share_owner_reports.sh",
        "export_owner_handoff.py",
        "inspect_owner_logs.py",
        "offline_owner_regimes.py",
        "offline_m1_basket_audit.py",
    ):
        shutil.copy(ROOT / "scripts" / name, seed / "scripts" / name)
    shutil.copytree(
        ROOT / "src/trade_mcp", seed / "src/trade_mcp", ignore=shutil.ignore_patterns("__pycache__")
    )
    parent = Path("reports/research/owner-handoffs")
    (seed / parent).mkdir(parents=True)
    for name in ("README.md", ".gitignore"):
        shutil.copy(ROOT / parent / name, seed / parent / name)
    shutil.copy(ROOT / ".gitignore", seed)
    run(git, "add", "--", "scripts", "src", str(parent), ".gitignore")
    run(git, "commit", "-m", "fixture")
    initial = run(git, "rev-parse", "HEAD").stdout.strip()
    run(git, "clone", "--bare", str(seed), str(remote))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wrapper = bindir / "git"
    wrapper.write_text(f"""#!/bin/sh
case " $* " in
  *" clone "*|*" push "*|*" fetch "*) exec {git} -c {shlex.quote("url." + remote.as_uri() + ".insteadOf=" + url)} "$@" ;;
  *) exec {git} "$@" ;;
esac
""")
    wrapper.chmod(0o700)
    env["PATH"] = str(bindir) + ":" + os.defpath
    cmd = ["bash", str(seed / "scripts/share_owner_reports.sh")]
    clone = home / "trade-mcp-report-share"
    ip, rp = map(str, reports)
    pending = seed / "unrelated"
    pending.write_text(PRIVATE)
    run(git, "add", "--", "unrelated")
    desk = run(*cmd, "--desktop", ip, rp)
    assert (
        "NOT pushed" in desk.stdout
        and run(git, "rev-parse", "HEAD", cwd=remote).stdout.strip() == initial
    )
    staged = run(git, "diff", "--cached", "--name-only", cwd=clone).stdout.splitlines()
    assert len(staged) == 3 and {Path(p).name for p in staged} == {
        "coverage.jsonl",
        "model-summary.jsonl",
        "comparisons.tsv",
    }
    assert all(Path(p).parent.parent == parent for p in staged)
    assert (
        run(*cmd, "--push-public", ip, rp, ok=False).returncode == 2
    )  # pending desktop bundle untouched
    run(git, "commit", "-m", "reviewed bundle", cwd=clone)
    local = run(git, "rev-parse", "HEAD", cwd=clone).stdout.strip()
    assert (
        run(*cmd, "--push-public", ip, rp, ok=False).returncode == 2
    )  # never push unreviewed local history
    run(
        git,
        "-c",
        "url." + remote.as_uri() + ".insteadOf=" + url,
        "push",
        "origin",
        BRANCH,
        cwd=clone,
    )
    assert f"REPORT_COMMIT={local}" in run(*cmd, "--push-public", ip, rp).stdout
    # An isolated, explicitly confirmed, inventory-only terminal push; re-export is idempotent.
    args = "git show HEAD:scripts/share_owner_reports.sh | " + shlex.join(
        ["bash", "-s", "--", "--push-public", ip]
    )
    p = run("script", "-qec", args, "/dev/null", answer="PUSH\n")
    tip = run(git, "rev-parse", "HEAD", cwd=remote).stdout.strip()
    assert f"PUSHED_COMMIT={tip}" in p.stdout and tip != local
    assert f"REPORT_COMMIT={tip}" in run(*cmd, "--desktop", ip).stdout
    assert (
        run(git, "diff", "--cached", "--name-only").stdout.strip() == "unrelated"
        and run(git, "rev-parse", "HEAD").stdout.strip() == initial
    )
    assert run(git, "for-each-ref", "--format=%(refname)", cwd=remote).stdout.splitlines() == [
        "refs/heads/" + BRANCH
    ]
    # An origin that refuses the write leaves a local commit available for Desktop, not a success.
    reject = remote / "hooks/pre-receive"
    reject.write_text("#!/bin/sh\nexit 1\n")
    reject.chmod(0o700)
    failed = run(
        "script",
        "-qec",
        shlex.join([*cmd, "--push-public", rp]),
        "/dev/null",
        answer="PUSH\n",
        ok=False,
    )
    retained = run(git, "rev-parse", "HEAD", cwd=clone).stdout.strip()
    assert failed.returncode and f"LOCAL_COMMIT={retained}" in failed.stdout and retained != tip
    assert run(git, "rev-parse", "HEAD", cwd=remote).stdout.strip() == tip
    run(git, "remote", "set-url", "--push", "origin", "file:///wrong-remote", cwd=clone)
    assert "Unexpected origin" in run(*cmd, "--push-public", ip, ok=False).stderr
