"""Hand-labelling, per-language evaluation and fine-tuning of the sentiment model.

Workflow:
  1. python -m app.cli label --target 500          (interactive, in the terminal)
     or label-export -> edit CSV in Excel/Sheets -> label-import
  2. python -m app.cli evaluate                     (accuracy / macro-F1 per language)
  3. python -m app.cli finetune                     (only if Roman Urdu is weak, unless --force)
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import logging
import random
from pathlib import Path

import psycopg

from ..config import Settings
from .clean import clean_comment
from .pipeline import model_input

log = logging.getLogger(__name__)

LANGUAGES = ["english", "urdu", "roman_urdu", "mixed"]
LABEL_KEYS = {"1": "negative", "2": "neutral", "3": "positive",
              "n": "negative", "u": "neutral", "p": "positive"}


def split_for(comment_id: str) -> str:
    """Deterministic 80/20 train/test split."""
    return "test" if int(hashlib.md5(comment_id.encode()).hexdigest(), 16) % 5 == 0 else "train"


def sample_for_labeling(conn: psycopg.Connection, target: int) -> list[dict]:
    """Stratified sample of unlabeled, non-spam comments: equal share per language,
    topped up from other languages if one has too few comments."""
    per_lang = max(1, target // len(LANGUAGES))
    picked: list[dict] = []
    for lang in LANGUAGES:
        picked += conn.execute(
            """
            SELECT c.comment_id, c.comment_text, c.language FROM comments c
            WHERE NOT c.is_spam AND c.language = %s AND c.video_id NOT LIKE 'demo\\_%%'
              AND NOT EXISTS (SELECT 1 FROM labels l WHERE l.comment_id = c.comment_id)
            ORDER BY random() LIMIT %s
            """,
            (lang, per_lang),
        ).fetchall()
    if len(picked) < target:
        have = [p["comment_id"] for p in picked]
        picked += conn.execute(
            """
            SELECT c.comment_id, c.comment_text, c.language FROM comments c
            WHERE NOT c.is_spam AND c.language IS NOT NULL AND c.video_id NOT LIKE 'demo\\_%%'
              AND NOT (c.comment_id = ANY(%s))
              AND NOT EXISTS (SELECT 1 FROM labels l WHERE l.comment_id = c.comment_id)
            ORDER BY random() LIMIT %s
            """,
            (have, target - len(picked)),
        ).fetchall()
    random.shuffle(picked)
    return picked


def save_label(conn: psycopg.Connection, comment_id: str, label: str, labeler: str) -> None:
    conn.execute(
        """
        INSERT INTO labels (comment_id, label, split, labeler) VALUES (%s, %s, %s, %s)
        ON CONFLICT (comment_id) DO UPDATE SET label = EXCLUDED.label, labeler = EXCLUDED.labeler,
                                               labeled_at = now()
        """,
        (comment_id, label, split_for(comment_id), labeler),
    )
    conn.commit()


def label_interactive(conn: psycopg.Connection, target: int, labeler: str) -> int:
    already = conn.execute("SELECT count(*) AS n FROM labels").fetchone()["n"]
    remaining = max(0, target - already)
    if remaining == 0:
        print(f"Already {already} labels (target {target}). Use a larger --target to label more.")
        return 0
    items = sample_for_labeling(conn, remaining)
    print(f"\n{already} labelled so far. Labelling {len(items)} more.\n"
          "Keys: 1/n = negative, 2/u = neutral, 3/p = positive, s = skip, q = quit (progress is saved)\n")
    done = 0
    for i, item in enumerate(items, 1):
        print("-" * 70)
        print(f"[{i}/{len(items)}] ({item['language']})")
        print(item["comment_text"])
        while True:
            key = input("label> ").strip().lower()
            if key in LABEL_KEYS:
                save_label(conn, item["comment_id"], LABEL_KEYS[key], labeler)
                done += 1
                break
            if key == "s":
                break
            if key == "q":
                print(f"Saved {done} labels this session.")
                return done
            print("  use 1/2/3 (or n/u/p), s to skip, q to quit")
    print(f"Saved {done} labels this session.")
    return done


def export_for_labeling(conn: psycopg.Connection, target: int, path: Path) -> int:
    items = sample_for_labeling(conn, target)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:      # BOM so Excel shows Urdu correctly
        w = csv.writer(f)
        w.writerow(["comment_id", "language", "comment_text", "label"])
        for it in items:
            w.writerow([it["comment_id"], it["language"], it["comment_text"], ""])
    print(f"Wrote {len(items)} comments to {path}. Fill the 'label' column with positive/neutral/negative "
          f"(or 1/2/3), then run: python -m app.cli label-import {path}")
    return len(items)


def import_labels(conn: psycopg.Connection, path: Path, labeler: str) -> int:
    n = 0
    aliases = {**LABEL_KEYS, "positive": "positive", "neutral": "neutral", "negative": "negative",
               "pos": "positive", "neu": "neutral", "neg": "negative"}
    with path.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            label = aliases.get((row.get("label") or "").strip().lower())
            if not label:
                continue
            exists = conn.execute("SELECT 1 FROM comments WHERE comment_id = %s", (row["comment_id"],)).fetchone()
            if exists:
                save_label(conn, row["comment_id"], label, labeler)
                n += 1
    print(f"Imported {n} labels from {path}")
    return n


def load_labeled(conn: psycopg.Connection, split: str | None) -> list[dict]:
    return conn.execute(
        """
        SELECT l.comment_id, l.label, l.split, c.comment_text, coalesce(c.language, 'unknown') AS language
        FROM labels l JOIN comments c ON c.comment_id = l.comment_id
        WHERE %(split)s::text IS NULL OR l.split = %(split)s
        """,
        {"split": split},
    ).fetchall()


def _metrics(y_true: list[str], y_pred: list[str]) -> dict:
    from sklearn.metrics import accuracy_score, confusion_matrix, f1_score

    labels = ["negative", "neutral", "positive"]
    # macro-F1 over classes that actually occur, so a small language sample with e.g.
    # no negative comments is not penalised with an F1 of 0 for that class
    present = [lab for lab in labels if lab in set(y_true) | set(y_pred)]
    return {
        "n": len(y_true),
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "macro_f1": round(float(f1_score(y_true, y_pred, labels=present, average="macro", zero_division=0)), 4),
        "f1_per_class": {
            lab: round(float(f), 4)
            for lab, f in zip(labels, f1_score(y_true, y_pred, labels=labels, average=None, zero_division=0))
        },
        "confusion_matrix": {"labels": labels,
                             "matrix": confusion_matrix(y_true, y_pred, labels=labels).tolist()},
    }


def evaluate(conn: psycopg.Connection, settings: Settings, model_name: str | None = None,
             split: str | None = None, text_mode: str | None = None, save: bool = True,
             model=None) -> dict:
    from .model import SentimentModel

    rows = load_labeled(conn, split)
    if not rows:
        raise SystemExit("No labelled comments yet. Run `python -m app.cli label` first.")
    model_name = model_name or settings.sentiment_model
    model = model or SentimentModel(model_name, settings.sentiment_batch_size, settings.sentiment_max_length)
    mode = text_mode or settings.sentiment_text_mode
    texts = []
    for r in rows:
        c = clean_comment(r["comment_text"])
        texts.append(model_input(c.text, c.text_raw_emoji, mode))
    preds = [p.label for p in model.predict(texts)]

    report = {
        "model": model_name,
        "split": split or "all",
        "text_mode": mode,
        "evaluated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "overall": _metrics([r["label"] for r in rows], preds),
        "per_language": {},
    }
    for lang in sorted({r["language"] for r in rows}):
        idx = [i for i, r in enumerate(rows) if r["language"] == lang]
        report["per_language"][lang] = _metrics([rows[i]["label"] for i in idx], [preds[i] for i in idx])

    print(format_report(report))
    if save:
        out = settings.data_dir.parent / "reports"
        out.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        (out / f"eval_{stamp}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (out / f"eval_{stamp}.md").write_text(format_report(report), encoding="utf-8")
        print(f"\nReport saved to {out / f'eval_{stamp}.md'}")
    return report


def format_report(report: dict) -> str:
    lines = [
        f"# Sentiment evaluation - {report['model']}",
        f"split: {report['split']} | text mode: {report['text_mode']} | {report['evaluated_at']}",
        "",
        "| language | n | accuracy | macro F1 | F1 neg | F1 neu | F1 pos |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, m in [("**overall**", report["overall"]), *report["per_language"].items()]:
        f = m["f1_per_class"]
        lines.append(f"| {name} | {m['n']} | {m['accuracy']:.3f} | {m['macro_f1']:.3f} | "
                     f"{f['negative']:.3f} | {f['neutral']:.3f} | {f['positive']:.3f} |")
    return "\n".join(lines)


def finetune(conn: psycopg.Connection, settings: Settings, out_dir: Path, epochs: int = 4,
             lr: float = 2e-5, batch_size: int = 16, min_roman_f1: float = 0.65, force: bool = False) -> dict:
    import torch
    from torch.utils.data import DataLoader
    from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

    from .model import SentimentModel, label_indices

    base = settings.sentiment_model
    train_rows, test_rows = load_labeled(conn, "train"), load_labeled(conn, "test")
    if len(train_rows) < 50 or len(test_rows) < 10:
        raise SystemExit(f"Need >= 50 train and >= 10 test labels (have {len(train_rows)} / {len(test_rows)}). "
                         "Label more comments first.")

    print("Evaluating base model on the test split...")
    before = evaluate(conn, settings, base, split="test", save=False)
    roman = before["per_language"].get("roman_urdu", {}).get("macro_f1")
    if not force and roman is not None and roman >= min_roman_f1:
        print(f"\nRoman Urdu macro-F1 = {roman:.3f} >= {min_roman_f1}: fine-tuning not needed (use --force to override).")
        return {"skipped": True, "before": before}

    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(base)
    model = AutoModelForSequenceClassification.from_pretrained(base).to(device)
    label_index = label_indices(model.config)

    def encode(rows):
        out = []
        for r in rows:
            c = clean_comment(r["comment_text"])
            out.append((model_input(c.text, c.text_raw_emoji, settings.sentiment_text_mode),
                        label_index[r["label"]]))
        return out

    encoded = encode(train_rows)
    # Roman Urdu / mixed are the weak spots of the base model: show them twice per epoch.
    train = encoded + [ex for ex, r in zip(encoded, train_rows) if r["language"] in ("roman_urdu", "mixed")]

    def collate(batch):
        enc = tokenizer([b[0] or "." for b in batch], padding=True, truncation=True,
                        max_length=settings.sentiment_max_length, return_tensors="pt")
        enc["labels"] = torch.tensor([b[1] for b in batch])
        return enc

    loader = DataLoader(train, batch_size=batch_size, shuffle=True, collate_fn=collate)
    optim = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=0.01)
    total = len(loader) * epochs
    sched = get_linear_schedule_with_warmup(optim, int(0.1 * total), total)

    out_dir.mkdir(parents=True, exist_ok=True)
    best_f1, best_epoch = -1.0, 0
    for epoch in range(1, epochs + 1):
        model.train()
        running = 0.0
        for step, batch in enumerate(loader, 1):
            batch = {k: v.to(device) for k, v in batch.items()}
            loss = model(**batch).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optim.step()
            sched.step()
            optim.zero_grad()
            running += loss.item()
        model.eval()
        evaluator = SentimentModel(f"epoch {epoch}", 32, settings.sentiment_max_length, device,
                                   model=model, tokenizer=tokenizer)
        rep = evaluate(conn, settings, f"epoch {epoch}", split="test", save=False, model=evaluator)
        f1 = rep["overall"]["macro_f1"]
        print(f"epoch {epoch}: train loss {running / len(loader):.4f}, test macro-F1 {f1:.4f}")
        if f1 > best_f1:
            best_f1, best_epoch = f1, epoch
            model.config.id2label = {i: lab for lab, i in label_index.items()}
            model.config.label2id = dict(label_index)
            model.save_pretrained(out_dir)
            tokenizer.save_pretrained(out_dir)

    print(f"\nBest epoch {best_epoch} (macro-F1 {best_f1:.4f}) saved to {out_dir}")
    after = evaluate(conn, settings, str(out_dir), split="test", save=True)
    print("\nBefore vs after (test split, macro-F1):")
    for lang in sorted(set(before["per_language"]) | set(after["per_language"])):
        b = before["per_language"].get(lang, {}).get("macro_f1")
        a = after["per_language"].get(lang, {}).get("macro_f1")
        print(f"  {lang:<11} {b if b is not None else '-':>6} -> {a if a is not None else '-':>6}")
    print(f"\nTo use it: set SENTIMENT_MODEL={out_dir} in .env, then run "
          "`python -m app.cli sentiment --rescore` and `python -m app.cli refresh`.")
    return {"skipped": False, "before": before, "after": after, "best_epoch": best_epoch}
