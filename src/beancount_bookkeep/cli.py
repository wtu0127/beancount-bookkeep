"""Portable Beancount monthly bookkeeping CLI (`bookkeep`).

Monthly workflow from your ledger directory:
  1. bookkeep run        (pull CSVs from ~/Downloads + bean-extract -e + optional review)
  2. bookkeep review     (fast 1-key terminal review with #tags, ; narration & tag search)
  3. nvim <year>/temp.beancount  (only if you have multi-line splits or manual tweaks)
  4. bookkeep finish     (pre-merge bean-check via main.beancount -> append -> clear temp -> archive)
  5. bookkeep balance    (optional interactive balance assertions with instant bean-check)
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Optional

_TXN_HEADER_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})\s+([*!])\s+"([^"]*)"(?:\s+"([^"]*)")?.*$'
)
_TXN_HEADER_FULL_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2}\s+)([*!])(\s+"(?:[^"\\]|\\.)*")(?:\s+"((?:[^"\\]|\\.)*)")?(.*)$'
)
_TAG_RE = re.compile(r"(?<!\S)#([A-Za-z0-9_.-]+)")
_POSTING_RE = re.compile(
    r"^(\s+)((?:Assets|Liabilities|Equity|Income|Expenses)(?::[A-Za-z0-9_-]+)+)(?:\s+([-+]?[\d,]+(?:\.\d+)?)\s+([A-Z][A-Z0-9._-]*))?.*$"
)
_OPEN_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+open\s+((?:Assets|Liabilities|Equity|Income|Expenses)(?::[A-Za-z0-9_-]+)+)"
)
_INCLUDE_RE = re.compile(r'^\s*include\s+"([^"]+)"')
_VALID_ACCOUNT_RE = re.compile(
    r"^(?:Assets|Liabilities|Equity|Income|Expenses)(?::[A-Za-z0-9_-]+)+$"
)
_GATEWAY_PREFIX_RE = re.compile(
    r"^(?:tst\*\s*|sq\s*\*\s*|sp\s+|pp\*\s*|paypal\s*\*\s*|aplpay\s+|wpy\*\s*|chk\*\s*|pos\s+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProjectPaths:
    base_dir: Path
    data_dir: Path
    history_dir: Path
    importer_conf: Path
    accounts_file: Path
    root_ledger: Path
    year_ledger: Path
    temp_ledger: Path

    def rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.base_dir))
        except ValueError:
            return str(path)


def normalize_payee(text: str) -> str:
    """Keep identical normalization to importers/base.py."""
    s = (text or "").strip().lower()
    s = _GATEWAY_PREFIX_RE.sub("", s)
    s = re.sub(r"#\s*\d+", " ", s)
    s = re.sub(r"\b\d{3,}\b", " ", s)
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def find_project_root(project_override: Optional[str] = None) -> Path:
    """Locate the Beancount project root by walking up for importer/conf.py or main.beancount."""
    if project_override:
        return Path(project_override).expanduser().resolve()

    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / "importer" / "conf.py").is_file() or (candidate / "main.beancount").is_file():
            return candidate
    return cwd


def resolve_paths(args) -> ProjectPaths:
    base_dir = find_project_root(getattr(args, "project", None))
    year = args.year

    conf_override = getattr(args, "config", None)
    importer_conf = Path(conf_override).expanduser() if conf_override else (base_dir / "importer" / "conf.py")
    if not importer_conf.is_absolute():
        importer_conf = base_dir / importer_conf

    root_override = getattr(args, "root", None)
    root_ledger = Path(root_override).expanduser() if root_override else (base_dir / "main.beancount")
    if not root_ledger.is_absolute():
        root_ledger = base_dir / root_ledger

    ledger_override = getattr(args, "ledger", None)
    year_ledger = (
        Path(ledger_override).expanduser()
        if ledger_override
        else (base_dir / str(year) / f"{year}_main.beancount")
    )
    if not year_ledger.is_absolute():
        year_ledger = base_dir / year_ledger

    return ProjectPaths(
        base_dir=base_dir,
        data_dir=base_dir / "data",
        history_dir=base_dir / "history",
        importer_conf=importer_conf,
        accounts_file=base_dir / "accounts.beancount",
        root_ledger=root_ledger,
        year_ledger=year_ledger,
        temp_ledger=year_ledger.parent / "temp.beancount",
    )


def load_importers(conf_path: Path):
    """Load CONFIG from the user's importer/conf.py as the single source of truth."""
    if not conf_path.is_file():
        raise FileNotFoundError(
            f"Importer config not found at {conf_path}. "
            "Run bookkeep from your Beancount project directory or pass --project / --config."
        )
    spec = importlib.util.spec_from_file_location("beancount_user_conf", conf_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load importer config from {conf_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.CONFIG)


def resolve_included_files(entry_file: Path) -> list[Path]:
    """Recursively expand Beancount `include "..."` directives starting from entry_file."""
    resolved: list[Path] = []
    seen: set[Path] = set()

    def walk(path: Path):
        try:
            canon = path.resolve()
        except OSError:
            return
        if canon in seen or not canon.is_file():
            return
        seen.add(canon)
        resolved.append(canon)
        for line in canon.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _INCLUDE_RE.match(line)
            if not m:
                continue
            pattern = m.group(1)
            if any(ch in pattern for ch in "*?["):
                for match in sorted(canon.parent.glob(pattern)):
                    walk(match)
            else:
                target = Path(pattern)
                if not target.is_absolute():
                    target = canon.parent / target
                walk(target)

    walk(entry_file)
    return resolved


def prior_year_ledger(base_dir: Path, year: int) -> Optional[Path]:
    prev = base_dir / str(year - 1) / f"{year - 1}_main.beancount"
    return prev if prev.exists() else None


def unique_dest(directory: Path, filename: str) -> Path:
    """Avoid clobbering an existing file by appending _2, _3, ... if needed."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 2
    while True:
        alt = directory / f"{stem}_{counter}{suffix}"
        if not alt.exists():
            return alt
        counter += 1


def prompt_yes_no(question: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    ans = input(f"{question} {hint} ").strip().lower()
    if not ans:
        return default
    return ans in {"y", "yes"}


def find_csvs(root: Path, recursive: bool = True) -> list[Path]:
    if not root.exists():
        return []
    iterator = root.rglob("*") if recursive else root.iterdir()
    return sorted(
        (p for p in iterator if p.is_file() and p.suffix.lower() == ".csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


# ----------------------------------------------------------------------
# Subcommand: pull
# ----------------------------------------------------------------------


def cmd_pull(args) -> int:
    paths = resolve_paths(args)
    importers = load_importers(paths.importer_conf)
    src_dir = Path(args.source).expanduser()
    if not src_dir.is_dir():
        print(f"[ERROR] Source directory not found: {src_dir}")
        return 1

    cutoff = time.time() - args.days * 86400 if args.days > 0 else 0
    candidates = [
        p for p in find_csvs(src_dir, recursive=False) if p.stat().st_mtime >= cutoff
    ]

    if not candidates:
        print(f"[INFO] No CSV files found in {src_dir} within the last {args.days} days.")
        return 0

    planned_moves: list[tuple[Path, Path, str]] = []

    for csv_path in candidates:
        matches = [imp for imp in importers if imp.matches_csv_format(str(csv_path))]
        if not matches:
            continue

        chosen = None
        reason = ""

        if len(matches) == 1:
            chosen = matches[0]
            reason = "auto (format)"
        else:
            hinted = [imp for imp in matches if imp.matches_card_hint(str(csv_path))]
            if len(hinted) == 1:
                chosen = hinted[0]
                reason = "auto (card hint)"
            else:
                print(f"\n[?] Multiple accounts match: {csv_path.name}")
                min_d, max_d, count, samples = matches[0].preview(str(csv_path), limit=3)
                if count:
                    print(f"    Rows: {count} | Date range: {min_d} .. {max_d}")
                    for d, desc, amt in samples:
                        print(f"      - {d} | {amt:>10} | {desc[:55]}")
                else:
                    print("    (0 rows / empty statement)")

                for idx, imp in enumerate(matches, start=1):
                    print(f"    [{idx}] {imp.slug:<15} ({imp.lastfour})  {imp.account}")
                print("    [s] skip")

                while True:
                    choice = input("    Select account: ").strip().lower()
                    if choice in {"s", ""}:
                        break
                    if choice.isdigit() and 1 <= int(choice) <= len(matches):
                        chosen = matches[int(choice) - 1]
                        reason = "manual"
                        break
                    print("    Invalid choice, enter a number or 's' to skip.")

        if chosen is not None:
            dest_dir = paths.data_dir / chosen.slug
            dest_path = unique_dest(dest_dir, csv_path.name)
            planned_moves.append((csv_path, dest_path, reason))

    if not planned_moves:
        print("[INFO] No bank statement CSVs selected.")
        return 0

    print("\nPlanned moves:")
    for src, dst, reason in planned_moves:
        print(f"  {src.name}  ->  {paths.rel(dst)}  [{reason}]")

    if args.dry_run:
        print("\n[DRY RUN] No files moved.")
        return 0

    if not args.yes and not prompt_yes_no("\nMove these files into data/?", default=True):
        print("[INFO] Cancelled.")
        return 1

    for src, dst, _ in planned_moves:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
    print(f"[OK] Moved {len(planned_moves)} file(s) into {paths.rel(paths.data_dir)}/.")
    return 0


# ----------------------------------------------------------------------
# Subcommand: extract
# ----------------------------------------------------------------------


def summarize_temp_beancount(content: str) -> dict[str, int]:
    txns_ok = 0
    txns_warn = 0
    txns_dup = 0
    single_posting = 0

    for block in re.split(r"\n\s*\n", content):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        first = lines[0]
        if re.match(r"^;\s*\d{4}-\d{2}-\d{2}\s+[*!]", first):
            txns_dup += 1
        elif re.match(r"^\d{4}-\d{2}-\d{2}\s+\*", first):
            txns_ok += 1
            postings = [ln for ln in lines[1:] if _POSTING_RE.match(ln)]
            if len(postings) == 1:
                single_posting += 1
        elif re.match(r"^\d{4}-\d{2}-\d{2}\s+!", first):
            txns_warn += 1
            postings = [ln for ln in lines[1:] if _POSTING_RE.match(ln)]
            if len(postings) == 1:
                single_posting += 1

    return {
        "new_ok": txns_ok,
        "new_warn": txns_warn,
        "duplicates": txns_dup,
        "uncategorized": single_posting,
    }


def cmd_extract(args) -> int:
    paths = resolve_paths(args)
    csv_files = find_csvs(paths.data_dir, recursive=True)
    if not csv_files:
        print(f"[WARN] No CSV files found in {paths.data_dir}. Run 'bookkeep pull' first or drop files into data/<slug>/.")
        return 1

    if (
        paths.temp_ledger.exists()
        and paths.temp_ledger.read_text(encoding="utf-8").strip()
        and not args.force
        and not args.dry_run
    ):
        line_count = len(paths.temp_ledger.read_text(encoding="utf-8").splitlines())
        if not prompt_yes_no(
            f"[WARN] {paths.rel(paths.temp_ledger)} already has {line_count} lines. Overwrite?",
            default=False,
        ):
            print("[INFO] Aborted to protect existing temp.beancount.")
            return 1

    existing_source = paths.root_ledger if paths.root_ledger.exists() else paths.year_ledger
    cmd = ["bean-extract"]
    if existing_source.exists():
        cmd.extend(["-e", str(existing_source)])
    else:
        print(f"[WARN] Ledger not found at {existing_source}; running without -e deduplication.")
    cmd.extend([str(paths.importer_conf), str(paths.data_dir)])

    env = os.environ.copy()
    prev_ledger = None if paths.root_ledger.exists() else prior_year_ledger(paths.base_dir, args.year)
    if prev_ledger:
        env["BOOKKEEP_EXTRA_HISTORY"] = str(prev_ledger)

    print(f"[INFO] Running: {' '.join(cmd)}")
    if prev_ledger:
        print(f"[INFO] Also learning merchant history from: {paths.rel(prev_ledger)}")
    if args.dry_run:
        print(f"[DRY RUN] Would write output to {paths.rel(paths.temp_ledger)}")
        return 0

    result = subprocess.run(cmd, cwd=str(paths.base_dir), env=env, capture_output=True, text=True)
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)
    if result.returncode != 0:
        print(f"[ERROR] bean-extract exited with code {result.returncode}")
        return result.returncode

    paths.temp_ledger.parent.mkdir(parents=True, exist_ok=True)
    paths.temp_ledger.write_text(result.stdout, encoding="utf-8")

    stats = summarize_temp_beancount(result.stdout)
    rel_temp = paths.rel(paths.temp_ledger)
    print(f"\n[OK] Extracted to {rel_temp}")
    print(f"     Auto-categorized (*) : {stats['new_ok'] - stats['uncategorized']}")
    print(f"     Needs confirm (!)    : {stats['new_warn']}  (multi-category / category guess / autopay)")
    print(f"     Uncategorized        : {stats['uncategorized']}  (need expense account)")
    print(f"     Auto-deduped (;)     : {stats['duplicates']}")
    print("\nNext steps:")
    print(f"  1. bookkeep review -y {args.year}")
    print(f"  2. nvim {rel_temp}  (only if you have splits or manual edits)")
    print(f"  3. bookkeep finish -y {args.year}")
    return 0


# ----------------------------------------------------------------------
# Subcommand: review (fast interactive categorization between extract & finish)
# ----------------------------------------------------------------------


def parse_ledger_knowledge(
    ledger_paths: list[Path], accounts_file: Optional[Path] = None
) -> tuple[list[str], dict[str, Counter], list[str], Counter]:
    """Scan local ledgers + accounts.beancount for account frequency, payee history, and tags."""
    account_counts: Counter = Counter()
    open_accounts: set[str] = set()
    payee_history: dict[str, Counter] = defaultdict(Counter)
    tag_counts: Counter = Counter()

    if accounts_file and accounts_file.exists():
        for line in accounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _OPEN_RE.match(line.strip())
            if m:
                open_accounts.add(m.group(1))

    for ledger_path in ledger_paths:
        if not ledger_path or not ledger_path.exists():
            continue
        text = ledger_path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            m_open = _OPEN_RE.match(line.strip())
            if m_open:
                open_accounts.add(m_open.group(1))

        for block in re.split(r"\n\s*\n", text):
            lines = [ln for ln in block.splitlines() if ln.strip()]
            if not lines:
                continue
            m_hdr = _TXN_HEADER_RE.match(lines[0])
            if not m_hdr:
                continue
            for tag in _TAG_RE.findall(lines[0]):
                tag_counts[tag] += 1
            payee = m_hdr.group(3) or m_hdr.group(4) or ""
            norm = normalize_payee(payee)
            postings = []
            for ln in lines[1:]:
                m_post = _POSTING_RE.match(ln)
                if m_post:
                    acct = m_post.group(2)
                    account_counts[acct] += 1
                    postings.append(acct)
            if norm and postings:
                for acct in set(postings):
                    if acct.startswith(("Expenses:", "Income:")):
                        payee_history[norm][acct] += 1

    all_set = set(account_counts.keys()) | open_accounts
    all_accounts = sorted(all_set, key=lambda a: (-account_counts[a], a))
    liability_accounts = [a for a in all_accounts if a.startswith("Liabilities:")]
    return all_accounts, payee_history, liability_accounts, tag_counts


def split_beancount_blocks(text: str) -> list[str]:
    """Split text into alternating [block, separator, block, ...] for lossless round-trip."""
    return re.split(r"(\n\s*\n)", text)


def inspect_txn_block(block: str) -> Optional[dict]:
    """Parse a transaction block if it needs review (1 posting or '!' flag)."""
    lines = block.splitlines()
    header_idx = None
    m_hdr = None
    for idx, ln in enumerate(lines):
        if ln.strip():
            m_hdr = _TXN_HEADER_RE.match(ln)
            header_idx = idx
            break
    if header_idx is None or m_hdr is None:
        return None

    txn_date, txn_flag, payee, narration = (
        m_hdr.group(1),
        m_hdr.group(2),
        m_hdr.group(3),
        m_hdr.group(4) or "",
    )

    postings = []
    for idx in range(header_idx + 1, len(lines)):
        m_post = _POSTING_RE.match(lines[idx])
        if m_post:
            postings.append(
                {
                    "line_idx": idx,
                    "indent": m_post.group(1),
                    "account": m_post.group(2),
                    "amount": m_post.group(3),
                    "currency": m_post.group(4) or "USD",
                }
            )

    if not postings:
        return None

    needs_review = len(postings) == 1 or txn_flag == "!"
    if not needs_review:
        return None

    target_idx = 0
    if len(postings) >= 2:
        for i, p in enumerate(postings):
            if p["account"].startswith(("Expenses:", "Income:")):
                target_idx = i
                break
        else:
            for i, p in enumerate(postings):
                if p["account"].startswith("Liabilities:"):
                    target_idx = i
                    break

    return {
        "header_idx": header_idx,
        "date": txn_date,
        "flag": txn_flag,
        "payee": payee,
        "narration": narration,
        "postings": postings,
        "target_idx": target_idx,
        "is_uncategorized": len(postings) == 1,
    }


def _negate_amount_str(amount_str: Optional[str]) -> Optional[str]:
    if not amount_str:
        return None
    try:
        val = Decimal(amount_str.replace(",", ""))
    except InvalidOperation:
        return None
    return str(-val)


def parse_review_input(raw: str) -> dict:
    """Parse review input supporting inline #tags, '; narration', and '# [keyword]' tag search."""
    stripped = raw.strip()
    if stripped == "#":
        return {"tag_search": "", "action": "", "tags": [], "narration": None}
    if stripped.startswith("# "):
        return {"tag_search": stripped[2:].strip(), "action": "", "tags": [], "narration": None}

    head, sep, tail = stripped.partition(";")
    narration = tail.strip() if sep and tail.strip() else None
    tags = _TAG_RE.findall(head)
    action = _TAG_RE.sub("", head).strip()
    return {"tag_search": None, "action": action, "tags": tags, "narration": narration}


def search_tags(query: str, tag_counts: Counter, limit: int = 15) -> list[tuple[str, int]]:
    """Return [(tag, count), ...] sorted by frequency, optionally filtered by substring tokens."""
    tokens = [tok.lower() for tok in query.strip().split() if tok]
    ranked = sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    if tokens:
        ranked = [(t, c) for t, c in ranked if all(tok in t.lower() for tok in tokens)]
    return ranked[:limit]


def apply_account_to_block(
    block: str,
    info: dict,
    chosen_account: Optional[str] = None,
    confirm_only: bool = False,
    tags: Optional[list[str]] = None,
    narration: Optional[str] = None,
) -> str:
    """Rewrite a single transaction block with chosen account, '*' flag, optional narration & #tags."""
    lines = block.splitlines()
    hdr_idx = info["header_idx"]

    m_full = _TXN_HEADER_FULL_RE.match(lines[hdr_idx])
    if m_full:
        prefix, _, payee_part, old_narr, tail = m_full.groups()
        final_narr = (
            narration.replace('"', '\\"')
            if narration is not None
            else (old_narr if old_narr is not None else "")
        )
        tail = tail or ""
        if tags:
            existing_tags = set(_TAG_RE.findall(tail))
            extra = [f"#{t}" for t in tags if t not in existing_tags]
            if extra:
                tail = (tail.rstrip() + " " + " ".join(extra)) if tail.strip() else (" " + " ".join(extra))
        lines[hdr_idx] = f'{prefix}*{payee_part} "{final_narr}"{tail}'
    else:
        lines[hdr_idx] = re.sub(
            r"^(\d{4}-\d{2}-\d{2}\s+)!(\s+)", r"\1*\2", lines[hdr_idx], count=1
        )

    if confirm_only:
        return "\n".join(lines)

    if not chosen_account:
        return block

    if info["is_uncategorized"]:
        p0 = info["postings"][0]
        opp_amt = _negate_amount_str(p0["amount"])
        if opp_amt is not None:
            new_line = f"{p0['indent']}{chosen_account}  {opp_amt} {p0['currency']}"
        else:
            new_line = f"{p0['indent']}{chosen_account}"
        lines.insert(p0["line_idx"], new_line)
    else:
        target = info["postings"][info["target_idx"]]
        old_line = lines[target["line_idx"]]
        lines[target["line_idx"]] = old_line.replace(target["account"], chosen_account, 1)

    return "\n".join(lines)


def build_review_candidates(
    info: dict,
    all_accounts: list[str],
    payee_history: dict[str, Counter],
    liability_accounts: list[str],
    limit: int = 9,
) -> list[tuple[str, str]]:
    """Build up to 9 ranked (account, hint_label) quick-pick options for a transaction."""
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(acct: str, label: str = ""):
        if acct and acct not in seen and len(candidates) < limit:
            seen.add(acct)
            candidates.append((acct, label))

    postings = info["postings"]
    is_checking_autopay = (
        len(postings) >= 2
        and any(p["account"].startswith("Assets:") for p in postings)
        and any(p["account"].startswith("Liabilities:") for p in postings)
    )

    if is_checking_autopay:
        suggested = postings[info["target_idx"]]["account"]
        issuer_prefix = ":".join(suggested.split(":")[:3]) + ":"
        add(suggested, "suggested")
        for acct in liability_accounts:
            if acct.startswith(issuer_prefix):
                add(acct, "same issuer")
        for acct in liability_accounts:
            add(acct)
        return candidates

    norm = normalize_payee(info["payee"] or info["narration"])
    if norm in payee_history:
        for acct, cnt in payee_history[norm].most_common(5):
            add(acct, f"history {cnt}x")

    if not info["is_uncategorized"]:
        add(postings[info["target_idx"]]["account"], "suggested")

    for acct in all_accounts:
        if acct.startswith("Expenses:"):
            add(acct)

    for acct in all_accounts:
        add(acct)

    return candidates


def fuzzy_search_accounts(query: str, all_accounts: list[str]) -> list[str]:
    tokens = [tok.lower() for tok in query.strip().split() if tok]
    if not tokens:
        return []
    return [acct for acct in all_accounts if all(tok in acct.lower() for tok in tokens)]


def cmd_review(args) -> int:
    paths = resolve_paths(args)
    if not paths.temp_ledger.exists():
        print(f"[ERROR] Temp ledger not found: {paths.temp_ledger}. Run 'bookkeep extract' first.")
        return 1

    original_text = paths.temp_ledger.read_text(encoding="utf-8")
    parts = split_beancount_blocks(original_text)

    review_indices = []
    for i in range(0, len(parts), 2):
        info = inspect_txn_block(parts[i])
        if info is not None:
            review_indices.append((i, info))

    if not review_indices:
        print(f"[OK] Nothing to review in {paths.rel(paths.temp_ledger)} — all transactions are categorized and '*'!")
        return 0

    if paths.root_ledger.exists():
        ledger_sources = resolve_included_files(paths.root_ledger)
    else:
        ledger_sources = [paths.year_ledger]
        prev = prior_year_ledger(paths.base_dir, args.year)
        if prev:
            ledger_sources.append(prev)

    all_accounts, payee_history, liability_accounts, tag_counts = parse_ledger_knowledge(
        ledger_sources, paths.accounts_file
    )

    # Also collect any accounts referenced in the user's importer CONFIG patterns
    try:
        for imp in load_importers(paths.importer_conf):
            for acct in getattr(imp, "patterns", {}).values():
                if acct not in all_accounts:
                    all_accounts.append(acct)
            for acct in getattr(imp, "category_fallbacks", {}).values():
                if acct not in all_accounts:
                    all_accounts.append(acct)
    except Exception:
        pass

    print(f"[INFO] Found {len(review_indices)} transaction(s) needing review in {paths.rel(paths.temp_ledger)}.")
    print("       Keys: [1-9] pick | keyword search | [Enter] confirm '!' | [s] skip | [q] save & quit")
    print("       Optional inline: append '#tag' and/or '; narration' (e.g. '1 #trip ; dinner')")
    print("       Tag lookup: type '#' (top tags) or '# <keyword>' (fuzzy-search existing tags)")

    updated = 0
    skipped = 0
    total = len(review_indices)

    try:
        for step, (part_idx, info) in enumerate(review_indices, start=1):
            print("\n" + "-" * 64)
            print(f"[{step}/{total}] {info['date']}  {info['flag']}  \"{info['payee']}\"")
            for p_i, p in enumerate(info["postings"]):
                marker = "  <-- suggested" if (not info["is_uncategorized"] and p_i == info["target_idx"]) else ""
                amt_disp = f"{p['amount']} {p['currency']}" if p["amount"] else ""
                print(f"    {p['account']:<34} {amt_disp:>14}{marker}")

            candidates = build_review_candidates(
                info, all_accounts, payee_history, liability_accounts
            )
            print("")
            for idx, (acct, label) in enumerate(candidates, start=1):
                tag = f"  ({label})" if label else ""
                print(f"    [{idx}] {acct}{tag}")

            if info["is_uncategorized"]:
                prompt_text = "  Pick 1-9 / search [+ #tag] [; note] / '#' tags / [s] skip / [q] quit: "
            else:
                prompt_text = "  [Enter] confirm / 1-9 / search [+ #tag] [; note] / '#' tags / [s] skip / [q] quit: "

            def record_choice(
                chosen_acct: Optional[str],
                *,
                confirm_only: bool = False,
                tags: Optional[list[str]] = None,
                narration: Optional[str] = None,
            ):
                nonlocal updated
                parts[part_idx] = apply_account_to_block(
                    parts[part_idx],
                    info,
                    chosen_account=chosen_acct,
                    confirm_only=confirm_only,
                    tags=tags,
                    narration=narration,
                )
                if chosen_acct:
                    norm_p = normalize_payee(info["payee"] or info["narration"])
                    if norm_p and chosen_acct.startswith(("Expenses:", "Income:")):
                        payee_history[norm_p][chosen_acct] += 1
                new_tags = []
                for t in tags or []:
                    if t not in tag_counts:
                        new_tags.append(t)
                    tag_counts[t] += 1
                updated += 1
                summary = chosen_acct or "(confirmed)"
                if narration:
                    summary += f' "{narration}"'
                if tags:
                    summary += " " + " ".join(f"#{t}" for t in tags)
                if new_tags:
                    summary += "  [new tag]"
                print(f"    -> {summary}")

            quit_now = False
            while True:
                raw = input(prompt_text).strip()
                parsed = parse_review_input(raw)

                if parsed["tag_search"] is not None:
                    matches = search_tags(parsed["tag_search"], tag_counts)
                    if matches:
                        formatted = ", ".join(f"#{t} ({c}x)" for t, c in matches)
                        print(f"    Tags: {formatted}")
                    elif tag_counts:
                        print(f"    No existing tags matching '{parsed['tag_search']}'.")
                    else:
                        print("    No existing tags found in ledger yet.")
                    continue

                action = parsed["action"]
                tags = parsed["tags"]
                narration = parsed["narration"]
                low = action.lower()

                if low == "q" and not tags and narration is None:
                    quit_now = True
                    break
                if low == "s" and not tags and narration is None:
                    skipped += 1
                    break
                if raw == "" and info["is_uncategorized"]:
                    skipped += 1
                    break

                if action == "" or low in {"y", "yes"}:
                    if not info["is_uncategorized"]:
                        record_choice(None, confirm_only=True, tags=tags, narration=narration)
                        break
                    print("    Pick an account (1-9 or keyword) together with #tag / ; narration, e.g.: 1 #trip ; dinner")
                    continue

                if action.isdigit() and 1 <= int(action) <= len(candidates):
                    record_choice(
                        candidates[int(action) - 1][0], tags=tags, narration=narration
                    )
                    break

                if _VALID_ACCOUNT_RE.match(action):
                    if action not in all_accounts:
                        all_accounts.insert(0, action)
                    record_choice(action, tags=tags, narration=narration)
                    break

                hits = fuzzy_search_accounts(action, all_accounts)
                if len(hits) == 1:
                    record_choice(hits[0], tags=tags, narration=narration)
                    break
                elif len(hits) > 1:
                    shown = hits[:9]
                    for h_i, acct in enumerate(shown, start=1):
                        print(f"      ({h_i}) {acct}")
                    sub_choice = input("    Select match 1-9 (or Enter to re-enter): ").strip()
                    if sub_choice.isdigit() and 1 <= int(sub_choice) <= len(shown):
                        record_choice(
                            shown[int(sub_choice) - 1], tags=tags, narration=narration
                        )
                        break
                else:
                    print(f"    No account matching '{action}'. Enter a full account name (e.g. Expenses:...) or try another keyword.")

            if quit_now:
                break
    except KeyboardInterrupt:
        print("\n[INFO] Interrupted — saving progress made so far...")

    if updated > 0 and not args.dry_run:
        paths.temp_ledger.write_text("".join(parts), encoding="utf-8")
        print(f"\n[OK] Saved {updated} update(s) to {paths.rel(paths.temp_ledger)} ({skipped} skipped).")
    elif args.dry_run:
        print(f"\n[DRY RUN] Would have saved {updated} update(s) ({skipped} skipped).")
    else:
        print(f"\n[INFO] No changes saved ({skipped} skipped).")

    if skipped > 0:
        print(f"Next: nvim {paths.rel(paths.temp_ledger)} (for skipped items), then bookkeep finish -y {args.year}")
    else:
        print(f"Next: bookkeep finish -y {args.year}")
    return 0


# ----------------------------------------------------------------------
# Subcommand: archive
# ----------------------------------------------------------------------


def archive_data_files(paths: ProjectPaths, dry_run: bool = False) -> int:
    importers = load_importers(paths.importer_conf)
    csv_files = find_csvs(paths.data_dir, recursive=True)
    if not csv_files:
        print(f"[INFO] No CSV files in {paths.rel(paths.data_dir)}/ to archive.")
        return 0

    moves: list[tuple[Path, Path]] = []
    for csv_path in csv_files:
        file_obj = SimpleNamespace(name=str(csv_path))
        matched = next((imp for imp in importers if imp.identify(file_obj)), None)

        folder_name = matched.slug if matched else csv_path.parent.name
        stmt_date = matched.file_date(file_obj) if matched else None
        date_prefix = stmt_date.isoformat() if stmt_date else date.today().isoformat()

        base_name = csv_path.name
        if re.match(r"^\d{4}-\d{2}-\d{2}[_-]", base_name):
            archive_name = base_name
        else:
            archive_name = f"{date_prefix}_{base_name}"

        dest_dir = paths.history_dir / folder_name
        dest_path = unique_dest(dest_dir, archive_name)
        moves.append((csv_path, dest_path))

    for src, dst in moves:
        print(f"  {paths.rel(src)}  ->  {paths.rel(dst)}")
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))

    if dry_run:
        print("[DRY RUN] No files archived.")
    else:
        print(f"[OK] Archived {len(moves)} file(s) into {paths.rel(paths.history_dir)}/.")
    return 0


def cmd_archive(args) -> int:
    return archive_data_files(resolve_paths(args), dry_run=args.dry_run)


# ----------------------------------------------------------------------
# Subcommand: check, finish & balance
# ----------------------------------------------------------------------


def run_bean_check(ledger_path: Path, cwd: Path) -> tuple[bool, str]:
    result = subprocess.run(
        ["bean-check", str(ledger_path)],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    output = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, output


def build_check_root_content(
    root_ledger: Path, year_ledger: Path, check_year_tmp: Path
) -> str:
    """Create a temporary root ledger text with year_ledger swapped to check_year_tmp."""
    root_dir = root_ledger.parent.resolve()
    target_canon = year_ledger.resolve()
    rel_check = check_year_tmp.resolve().relative_to(root_dir).as_posix()

    out_lines: list[str] = []
    replaced = False

    for line in root_ledger.read_text(encoding="utf-8").splitlines():
        m = _INCLUDE_RE.match(line)
        if not m:
            out_lines.append(line)
            continue

        pattern = m.group(1)
        if any(ch in pattern for ch in "*?["):
            matched = sorted(root_dir.glob(pattern))
            if any(p.resolve() == target_canon for p in matched):
                for p in matched:
                    if p.resolve() == target_canon:
                        out_lines.append(f'include "{rel_check}"')
                    else:
                        out_lines.append(f'include "{p.resolve().relative_to(root_dir).as_posix()}"')
                replaced = True
                continue
        else:
            inc_path = Path(pattern)
            if not inc_path.is_absolute():
                inc_path = root_dir / inc_path
            if inc_path.resolve() == target_canon:
                out_lines.append(f'include "{rel_check}"')
                replaced = True
                continue

        out_lines.append(line)

    if not replaced:
        out_lines.append(f'include "{rel_check}"')

    return "\n".join(out_lines) + "\n"


def _pre_check_combined(paths: ProjectPaths, combined_year_text: str) -> tuple[bool, str]:
    check_year_tmp = paths.year_ledger.parent / ".bookkeep_check.beancount"
    check_root_tmp = paths.root_ledger.parent / ".bookkeep_main_check.beancount"
    try:
        check_year_tmp.write_text(combined_year_text, encoding="utf-8")
        if paths.root_ledger.exists():
            check_root_tmp.write_text(
                build_check_root_content(paths.root_ledger, paths.year_ledger, check_year_tmp),
                encoding="utf-8",
            )
            return run_bean_check(check_root_tmp, paths.base_dir)
        return run_bean_check(check_year_tmp, paths.base_dir)
    finally:
        if check_year_tmp.exists():
            check_year_tmp.unlink()
        if check_root_tmp.exists():
            check_root_tmp.unlink()


def cmd_check(args) -> int:
    paths = resolve_paths(args)
    target = paths.root_ledger if paths.root_ledger.exists() else paths.year_ledger
    if not target.exists():
        print(f"[ERROR] Ledger not found: {target}")
        return 1
    ok, output = run_bean_check(target, paths.base_dir)
    if ok:
        print(f"[OK] bean-check passed: {paths.rel(target)}")
        return 0
    print(f"[ERROR] bean-check failed ({paths.rel(target)}):\n{output}")
    return 1


def cmd_finish(args) -> int:
    paths = resolve_paths(args)
    if not paths.year_ledger.exists():
        print(f"[ERROR] Year ledger not found: {paths.year_ledger}")
        return 1
    if not paths.temp_ledger.exists():
        print(f"[ERROR] Temp ledger not found: {paths.temp_ledger}")
        return 1

    temp_content = paths.temp_ledger.read_text(encoding="utf-8").strip()
    if not temp_content:
        print(f"[WARN] {paths.rel(paths.temp_ledger)} is empty. Nothing to merge.")
        return 1

    year_content = paths.year_ledger.read_text(encoding="utf-8")
    separator = f"\n\n; --- Imported {date.today().isoformat()} ---\n"
    combined = year_content.rstrip() + separator + temp_content + "\n"

    if not args.no_check:
        ok, output = _pre_check_combined(paths, combined)
        if not ok:
            print("[ERROR] bean-check failed on merged ledger! Year ledger was NOT modified.")
            print(output)
            print(f"\nFix issues in {paths.rel(paths.temp_ledger)} and re-run finish.")
            return 1
        checked_label = paths.rel(paths.root_ledger if paths.root_ledger.exists() else paths.year_ledger)
        print(f"[OK] Pre-merge bean-check passed via {checked_label}.")

    if args.dry_run:
        print(f"[DRY RUN] Would append {paths.rel(paths.temp_ledger)} -> {paths.rel(paths.year_ledger)}")
        print("[DRY RUN] Would clear temp.beancount and archive data/ files:")
        archive_data_files(paths, dry_run=True)
        return 0

    paths.year_ledger.write_text(combined, encoding="utf-8")
    paths.temp_ledger.write_text("", encoding="utf-8")
    print(f"[OK] Appended to {paths.rel(paths.year_ledger)} and cleared {paths.rel(paths.temp_ledger)}.")

    if not args.keep_data:
        archive_data_files(paths, dry_run=False)
    return 0


def parse_balance_amount(raw: str, account: str) -> Decimal:
    """Parse balance input. For Liabilities:*, positive amounts auto-negate unless prefixed with '+'."""
    cleaned = raw.strip().replace(",", "").replace("$", "")
    explicit_plus = cleaned.startswith("+")
    val = Decimal(cleaned)
    if account.startswith("Liabilities:") and val > 0 and not explicit_plus:
        val = -val
    return val


def cmd_balance(args) -> int:
    paths = resolve_paths(args)
    if not paths.year_ledger.exists():
        print(f"[ERROR] Year ledger not found: {paths.year_ledger}")
        return 1

    if args.date:
        try:
            bal_date = date.fromisoformat(args.date)
        except ValueError:
            print(f"[ERROR] Invalid --date '{args.date}'. Expected YYYY-MM-DD.")
            return 1
    else:
        bal_date = date.today() + timedelta(days=1)

    importers = load_importers(paths.importer_conf)
    print(
        f"[INFO] Balance date: {bal_date.isoformat()} "
        f"(Beancount checks balance at 00:00, so tomorrow includes today's txns; override with --date)"
    )
    print("       Press Enter to skip an account, or 'q' to stop entering.")
    print("       For Liabilities:*, entering '320.50' auto-negates to '-320.50 USD' (use '+15' for credit).\n")

    entries: list[str] = []
    seen_accounts: set[str] = set()

    def prompt_amount(acct: str, label: str = "") -> Optional[str]:
        hint = f" ({label})" if label else ""
        while True:
            raw = input(f"  {acct:<32}{hint:<9} USD: ").strip()
            if not raw:
                return None
            if raw.lower() == "q":
                return "__QUIT__"
            try:
                val = parse_balance_amount(raw, acct)
            except InvalidOperation:
                print("    Invalid number, try again (or Enter to skip).")
                continue
            line = f"{bal_date.isoformat()} balance {acct}  {val} USD"
            print(f"    -> {line}")
            return line

    try:
        for imp in importers:
            res = prompt_amount(imp.account, imp.lastfour)
            if res == "__QUIT__":
                break
            if res:
                entries.append(res)
                seen_accounts.add(imp.account)

        ledger_sources = (
            resolve_included_files(paths.root_ledger)
            if paths.root_ledger.exists()
            else [paths.year_ledger]
        )
        all_accounts, _, _, _ = parse_ledger_knowledge(ledger_sources, paths.accounts_file)
        asset_liab_accounts = [
            a for a in all_accounts
            if a.startswith(("Assets:", "Liabilities:")) and a not in seen_accounts
        ]

        print("")
        while True:
            extra_q = input("Add another Assets/Liabilities account? (keyword/full name, Enter=done): ").strip()
            if not extra_q or extra_q.lower() == "q":
                break
            chosen_acct = None
            if _VALID_ACCOUNT_RE.match(extra_q):
                chosen_acct = extra_q
            else:
                hits = fuzzy_search_accounts(extra_q, asset_liab_accounts)
                if len(hits) == 1:
                    chosen_acct = hits[0]
                elif len(hits) > 1:
                    shown = hits[:9]
                    for idx, acct in enumerate(shown, start=1):
                        print(f"    ({idx}) {acct}")
                    pick = input("  Select 1-9 (or Enter to cancel): ").strip()
                    if pick.isdigit() and 1 <= int(pick) <= len(shown):
                        chosen_acct = shown[int(pick) - 1]
                else:
                    print(f"    No Assets/Liabilities account matching '{extra_q}'.")
                    continue
            if chosen_acct:
                res = prompt_amount(chosen_acct)
                if res == "__QUIT__":
                    break
                if res:
                    entries.append(res)
                    seen_accounts.add(chosen_acct)
    except KeyboardInterrupt:
        print("\n[INFO] Interrupted.")

    if not entries:
        print("[INFO] No balance assertions entered.")
        return 0

    block = f"\n\n; --- Balances {bal_date.isoformat()} ---\n" + "\n".join(entries) + "\n"
    if args.dry_run:
        print(f"\n[DRY RUN] Would append to {paths.rel(paths.year_ledger)}:")
        print(block.strip())
        return 0

    year_content = paths.year_ledger.read_text(encoding="utf-8")
    combined = year_content.rstrip() + block

    ok, output = _pre_check_combined(paths, combined)
    if ok:
        paths.year_ledger.write_text(combined, encoding="utf-8")
        print(f"\n[OK] All {len(entries)} balance assertion(s) passed bean-check and were saved to {paths.rel(paths.year_ledger)}.")
        return 0

    print("\n[WARN] bean-check reported balance discrepancies:")
    print(output)
    if prompt_yes_no("\nAppend these balance assertions anyway (to investigate in nvim)?", default=False):
        paths.year_ledger.write_text(combined, encoding="utf-8")
        print(f"[OK] Appended to {paths.rel(paths.year_ledger)}.")
        return 0
    print("[INFO] Discarded; year ledger was NOT modified.")
    return 1


def cmd_run(args) -> int:
    rc = cmd_pull(args)
    if rc != 0:
        return rc
    rc = cmd_extract(args)
    if rc != 0 or args.dry_run or args.no_review:
        return rc

    paths = resolve_paths(args)
    stats = summarize_temp_beancount(paths.temp_ledger.read_text(encoding="utf-8"))
    if stats["uncategorized"] > 0 or stats["new_warn"] > 0:
        if prompt_yes_no("\nStart interactive review now?", default=True):
            return cmd_review(args)
    return 0


# ----------------------------------------------------------------------
# CLI parser
# ----------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bookkeep",
        description="100% local Beancount monthly bookkeeping CLI (pull -> extract -> review -> finish -> balance).",
    )
    sub = parser.add_subparsers(dest="command")

    def add_common(p):
        p.add_argument("-y", "--year", type=int, default=date.today().year, help="Ledger year (default: current year)")
        p.add_argument("--project", help="Beancount project root (default: auto-detect from current directory)")
        p.add_argument("--config", help="Override importer config path (default: importer/conf.py)")
        p.add_argument("--root", help="Override root entry ledger (default: main.beancount)")
        p.add_argument("--ledger", help="Override target year ledger path (default: <year>/<year>_main.beancount)")
        p.add_argument("-d", "--dry-run", action="store_true", help="Show actions without modifying files")

    p_pull = sub.add_parser("pull", help="Sort recent bank CSVs from ~/Downloads into data/<slug>/")
    add_common(p_pull)
    p_pull.add_argument("--days", type=int, default=14, help="Only inspect CSVs modified in the last N days (0 = all)")
    p_pull.add_argument("--from", dest="source", default=str(Path.home() / "Downloads"), help="Source downloads directory")
    p_pull.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    p_pull.set_defaults(func=cmd_pull)

    p_ext = sub.add_parser("extract", help="Run bean-extract -e into <year>/temp.beancount")
    add_common(p_ext)
    p_ext.add_argument("-f", "--force", action="store_true", help="Overwrite existing temp.beancount without prompting")
    p_ext.set_defaults(func=cmd_extract)

    p_rev = sub.add_parser("review", help="Interactive quick-review for uncategorized and '!' txns in temp.beancount")
    add_common(p_rev)
    p_rev.set_defaults(func=cmd_review)

    p_fin = sub.add_parser("finish", help="bean-check, append temp -> year ledger, clear temp, archive data/")
    add_common(p_fin)
    p_fin.add_argument("--no-check", action="store_true", help="Skip pre-merge bean-check")
    p_fin.add_argument("--keep-data", action="store_true", help="Do not archive data/ files after merging")
    p_fin.set_defaults(func=cmd_finish)

    p_run = sub.add_parser("run", help="Shortcut: pull -> extract -> optional interactive review")
    add_common(p_run)
    p_run.add_argument("--days", type=int, default=14, help="Only inspect CSVs modified in the last N days (0 = all)")
    p_run.add_argument("--from", dest="source", default=str(Path.home() / "Downloads"), help="Source downloads directory")
    p_run.add_argument("--yes", action="store_true", help="Skip move confirmation prompt")
    p_run.add_argument("-f", "--force", action="store_true", help="Overwrite existing temp.beancount without prompting")
    p_run.add_argument("--no-review", action="store_true", help="Skip interactive review prompt after extract")
    p_run.set_defaults(func=cmd_run)

    p_arch = sub.add_parser("archive", help="Archive CSVs from data/ -> history/<slug>/")
    add_common(p_arch)
    p_arch.set_defaults(func=cmd_archive)

    p_chk = sub.add_parser("check", help="Run bean-check on root ledger")
    add_common(p_chk)
    p_chk.set_defaults(func=cmd_check)

    p_bal = sub.add_parser("balance", help="Interactively add & verify balance assertions")
    add_common(p_bal)
    p_bal.add_argument("--date", help="Balance date YYYY-MM-DD (default: tomorrow, to include today's txns)")
    p_bal.set_defaults(func=cmd_balance)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
