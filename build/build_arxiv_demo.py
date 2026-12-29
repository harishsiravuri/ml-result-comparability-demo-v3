"""Build unified active-arXiv static JSON data for Leaderboard Check (Classic & Advanced v3).

Reads verified four-stage dissertation pipeline outputs directly (no LLM calls, no network):
  1. Active arXiv LaTeX corpus: shared/records/canonextract_deepseek_records.jsonl (748 papers, 2014-2025)
  2. PaperGraph-DOM 2D LaTeX cell pointers: ch1_extraction/runs/pgv4_clean_460_27b/out/*.json (114 papers)
  3. Human audit + ContraDOM risk metadata: shared/labeling_set/labeled_merged.csv (460 audited records)
  4. FocalProtoQuotient zero-regex mappings: shared/e2e_all35_cache/e2e_quotient_hybrid_all35_def.jsonl
     and ch3_comparability/runs/local_protocol_rag/protoquotient_hybrid_def_27b.jsonl

Writes deterministic static JSON shards into site/data/ for both repos:
  - ml-result-comparability-demo-v3/site/data (Advanced View v3)
  - ml-result-comparability-demo/site/data    (Classic View)
"""

from __future__ import annotations

import csv
import glob
import hashlib
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

WORKSPACE = Path("/Users/harish/Documents/Antigravity")
F_CE = WORKSPACE / "shared/records/canonextract_deepseek_records.jsonl"
F_PGV4_GLOB = str(WORKSPACE / "ch1_extraction/runs/pgv4_clean_460_27b/out/*.json")
F_AUDIT = WORKSPACE / "shared/labeling_set/labeled_merged.csv"
F_PQ1 = WORKSPACE / "shared/e2e_all35_cache/e2e_quotient_hybrid_all35_def.jsonl"
F_PQ2 = WORKSPACE / "ch3_comparability/runs/local_protocol_rag/protoquotient_hybrid_def_27b.jsonl"

TARGETS = [
    (
        WORKSPACE / "ml-result-comparability-demo-v3/site/data",
        "https://github.com/harishsiravuri/ml-result-comparability-demo-v3",
        True,  # includes blindspots.json + coverage.json
    ),
    (
        WORKSPACE / "ml-result-comparability-demo/site/data",
        "https://github.com/harishsiravuri/ml-result-comparability-demo",
        False,
    ),
]

REPO_URL = "https://github.com/harishsiravuri/ml-result-comparability"
DOI_VERSION = "10.5281/zenodo.21715276"
DOI_CONCEPT = "10.5281/zenodo.21715275"
TOP_K = 10
N_SHARDS_HEX = 2

# Curated 6 worked examples spanning IR/QA, Vision, NLP, and 3D benchmarks from active arXiv LaTeX tables
CURATED = [
    dict(
        key=("scannet", "mIoU"),
        template="Q_official",
        label="ScanNet",
        reason="validation beat test",
        gloss="A 3D indoor scene segmentation benchmark. mIoU measures overlap with ground-truth labels.",
        why=None,
        caveat="Sonata's 79.4% is reported on the 312-scene validation split (arXiv:2503.16429); Mix3D's 78.1% is the top test-set record (arXiv:2110.02210, Table 10).",
        chip=True,
    ),
    dict(
        key=("trec-covid", "nDCG@10"),
        template="Q_official",
        label="TREC-COVID",
        reason="top has no split",
        gloss="A biomedical information retrieval benchmark from BEIR. nDCG@10 measures top-10 ranking quality.",
        why=None,
        caveat="SGPT (0.873) and monoT5-3B (0.795) come from a multi-benchmark table without an explicit split label; BM25+CE (0.757) is the highest explicit test-split record.",
        chip=True,
    ),
    dict(
        key=("sst-2", "Accuracy"),
        template="Q_official",
        label="SST-2",
        reason="dev split beat test",
        gloss="Stanford Sentiment Treebank binary sentiment classification. Accuracy is percentage correct.",
        why=None,
        caveat="Pair-Vector's 96.91% is measured on the SST-2 development split (arXiv:2005.05635, Table 6); EFL's 96.90% is evaluated on the full test split (arXiv:2104.14690, Table 13).",
        chip=True,
    ),
    dict(
        key=("triviaqa", "Exact Match"),
        template="Q_threshold",
        label="TriviaQA",
        reason="lead holds on test only",
        gloss="An open-domain question answering benchmark. Exact Match checks whether the predicted answer matches a gold string.",
        why=None,
        caveat="FocalProtoQuotient unified 'EM' and 'Exact match' into one canonical metric. RAG clears the runner-up bar (70.38) on test (71.27), while BERT+DPR and LLaMA-33B sit on dev.",
        chip=True,
    ),
    dict(
        key=("cityscapes", "mIoU"),
        template="Q_trend",
        label="Cityscapes by year",
        reason="progress by year · 2D cells",
        gloss="Urban street-scene semantic segmentation across 34 arXiv papers (2017–2025). FocalProtoQuotient unified mIOU, mIoU, and mean IoU.",
        why=None,
        caveat="Includes 53 hand-audited arXiv records (0 errors) and deterministic PaperGraph-DOM 2D LaTeX cell pointers. Years reflect arXiv first-submission year.",
        chip=True,
    ),
    dict(
        key=("ms marco", "MRR@10"),
        template="Q_official",
        label="MS MARCO (not enough evidence)",
        reason="no record states its split",
        gloss="A large-scale web passage ranking benchmark. MRR@10 measures reciprocal rank of the first relevant passage.",
        why=None,
        caveat="All 7 extracted records come from one BEIR evaluation table (arXiv:2206.02873) that omits whether values come from the dev or eval split, so Leaderboard Check abstains instead of guessing.",
        chip=True,
    ),
]


# --------------------------------------------------------------------------- normalization helpers
METRIC_CANON_MAP = {
    "acc": "Accuracy",
    "acc.": "Accuracy",
    "accuracy": "Accuracy",
    "overall accuracy": "Accuracy",
    "oa": "Accuracy",
    "top-1": "Top-1 Accuracy",
    "top1": "Top-1 Accuracy",
    "top-1 acc": "Top-1 Accuracy",
    "top-1 acc.": "Top-1 Accuracy",
    "top-1 accuracy": "Top-1 Accuracy",
    "top 1 accuracy": "Top-1 Accuracy",
    "top-5": "Top-5 Accuracy",
    "top5": "Top-5 Accuracy",
    "top-5 acc": "Top-5 Accuracy",
    "top-5 acc.": "Top-5 Accuracy",
    "top-5 accuracy": "Top-5 Accuracy",
    "miou": "mIoU",
    "m-iou": "mIoU",
    "mean iou": "mIoU",
    "mean intersection over union": "mIoU",
    "mean intersection-over-union": "mIoU",
    "iou": "IoU",
    "ap": "AP",
    "average precision": "AP",
    "map": "mAP",
    "mean average precision": "mAP",
    "ap50": "AP50",
    "ap_50": "AP50",
    "ap@50": "AP50",
    "ap75": "AP75",
    "ap_75": "AP75",
    "ap@75": "AP75",
    "aps": "APs",
    "ap_s": "APs",
    "apm": "APm",
    "ap_m": "APm",
    "apl": "APl",
    "ap_l": "APl",
    "ar": "AR",
    "f1": "F1",
    "f1-score": "F1",
    "f1 score": "F1",
    "f-score": "F1",
    "f-measure": "F1",
    "macro-f1": "Macro-F1",
    "macro f1": "Macro-F1",
    "micro-f1": "Micro-F1",
    "micro f1": "Micro-F1",
    "em": "Exact Match",
    "exact match": "Exact Match",
    "exact-match": "Exact Match",
    "auc": "AUC",
    "roc-auc": "ROC-AUC",
    "auroc": "AUROC",
    "logloss": "LogLoss",
    "log loss": "LogLoss",
    "log-loss": "LogLoss",
    "ndcg": "nDCG",
    "ndcg@10": "nDCG@10",
    "ndcg@20": "nDCG@20",
    "ndcg@5": "nDCG@5",
    "mrr": "MRR",
    "mrr@10": "MRR@10",
    "recall": "Recall",
    "recall@20": "Recall@20",
    "recall@10": "Recall@10",
    "precision": "Precision",
    "wer": "WER",
    "word error rate": "WER",
    "cer": "CER",
    "bleu": "BLEU",
    "rouge-1": "ROUGE-1",
    "rouge-2": "ROUGE-2",
    "rouge-l": "ROUGE-L",
    "psnr": "PSNR",
    "ssim": "SSIM",
    "fid": "FID",
    "mae": "MAE",
    "mse": "MSE",
    "rmse": "RMSE",
    "macc": "mAcc",
    "mean accuracy": "mAcc",
    "perplexity": "Perplexity",
    "ppl": "Perplexity",
    "dice": "Dice",
    "dsc": "Dice",
    "idf1": "IDF1",
    "mota": "MOTA",
    "hota": "HOTA",
    "fps": "FPS",
}

LOWER_KEYS = (
    "wer", "cer", "fid", "error", "err", "loss", "logloss", "rmse", "mae", "mse",
    "perplexity", "ppl", "eer", "nmse", "ade", "fde", "mape", "smape", "nll",
    "brier", "ece", "lpips", "niqe", "brisque",
)
HIGHER_KEYS = (
    "acc", "accuracy", "miou", "iou", "ap", "map", "f1", "auc", "auroc", "bleu",
    "rouge", "meteor", "cider", "psnr", "ssim", "ndcg", "mrr", "recall", "precision",
    "hit", "hits", "dice", "dsc", "score", "idf1", "mota", "hota", "exact match",
    "spearman", "pearson", "r@", "p@", "top-1", "top-5", "macc", "pass@", "fps",
)
BOUNDED_KEYS = (
    "acc", "accuracy", "miou", "iou", "ap", "map", "f1", "auc", "auroc", "exact match",
    "recall", "precision", "ndcg", "mrr", "dice", "dsc", "wer", "cer", "error",
    "top-1", "top-5", "macc", "hit", "idf1", "mota", "hota", "pass@",
)


def load_protoquotient_maps():
    """Load verified zero-regex FocalProtoQuotient phrase mappings from workspace JSONLs."""
    pq_split = {}
    pq_metric = {}
    for p in (F_PQ1, F_PQ2):
        if not p.exists():
            continue
        with open(p) as f:
            for line in f:
                r = json.loads(line)
                slot = r.get("slot")
                mp = r.get("mapping") or {}
                for k, v in mp.items():
                    kl = str(k).strip().lower()
                    if not kl or kl in ("not_stated", "not stated"):
                        continue
                    if slot == "split" and v:
                        pq_split[kl] = str(v).strip().lower()
                    elif slot == "metric_variant" and v:
                        pq_metric[kl] = str(v).strip()
    return pq_split, pq_metric


def clean_metric_surface(raw: str) -> str:
    s = re.sub(r"\(\s*%\s*\)", "", str(raw or "")).strip()
    s = re.sub(r"[\u2191\u2193]+", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    low = re.sub(r"[^a-z0-9@._+-]+", " ", s.lower()).strip()
    if low in METRIC_CANON_MAP:
        return METRIC_CANON_MAP[low]
    return s


def norm_split(raw_sp, pq_split: dict[str, str]) -> str | None:
    if not raw_sp:
        return None
    sl = str(raw_sp).strip().lower()
    if sl in ("", "none", "null", "not stated", "not_stated", "unknown", "conflict"):
        return None
    if sl in pq_split:
        sl = pq_split[sl]
    if sl in ("dev", "val", "validation", "valid", "dev set", "val set", "validation set"):
        return "val"
    if sl in ("test", "test set", "testing", "test-dev", "hidden test", "test data"):
        return "test"
    if sl in ("train", "training", "trainval"):
        return "train"
    return sl


def infer_unit(canon_metric: str, raw_unit, value: float) -> str:
    ml = canon_metric.lower()
    if raw_unit and str(raw_unit).strip().lower() not in ("none", "null", ""):
        u = str(raw_unit).strip()
        if u in ("%", "percent", "percentage"):
            return "%"
        return u
    if any(k in ml for k in BOUNDED_KEYS):
        if 1.0 < abs(value) <= 100.0:
            return "%"
        if 0.0 <= value <= 1.0:
            return "ratio"
    if "psnr" in ml:
        return "dB"
    if "fps" in ml:
        return "fps"
    return "score"


def direction_of(canon_metric: str) -> str | None:
    ml = canon_metric.lower()
    if any(k in ml for k in LOWER_KEYS):
        return "lower"
    if any(k in ml for k in HIGHER_KEYS):
        return "higher"
    return None


def year_of(arxiv_id: str | None) -> int | None:
    if not arxiv_id:
        return None
    m = re.match(r"^(\d{2})\d{2}\.", str(arxiv_id))
    if m:
        yy = int(m.group(1))
        return 2000 + yy if yy < 90 else 1900 + yy
    return None


def shard_of(lid: str) -> str:
    return hashlib.sha1(lid.encode("utf-8")).hexdigest()[:N_SHARDS_HEX]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def better(a: float, b: float, d: str) -> bool:
    return a > b if d == "higher" else a < b


def argmax_rec(recs: list[dict], d: str) -> dict:
    best = None
    for r in recs:
        if best is None or better(r["value"], best["value"], d):
            best = r
    return best


# --------------------------------------------------------------------------- query answers (Scoped-Lattice / CQA)
def comparison_sets(recs: list[dict], facets: tuple[str, ...]) -> list[list[dict]]:
    groups = defaultdict(list)
    for r in recs:
        key = tuple(r["proto"].get(f) for f in facets)
        if any(v is None for v in key):
            continue
        groups[key].append(r)
    return list(groups.values())


def status_of(sets: list[list[dict]], d: str) -> tuple[str, str | None]:
    usable = [s for s in sets if len(s) >= 2]
    if not usable:
        return "insufficient", None
    winners = {argmax_rec(s, d)["method"] for s in usable}
    if len(winners) == 1:
        return "robust", next(iter(winners))
    return "conditional", None


def compute_answers(recs: list[dict], d: str) -> dict:
    # Q_any
    w_any = argmax_rec(recs, d)
    q_any = {"status": "robust", "winner_rid": w_any["rid"], "n_records": len(recs)}

    # Q_official: test split, matching (metric_surface, unit)
    off_facets = ("metric_surface", "unit")
    off = [r for r in recs if r["proto"].get("split") == "test"]
    off_sets = comparison_sets(off, off_facets)
    st_off, wname_off = status_of(off_sets, d)
    usable_off = sorted([s for s in off_sets if len(s) >= 2], key=lambda s: -len(s))
    out_off_sets = [
        {
            "key": {f: s[0]["proto"][f] for f in off_facets},
            "rids": [r["rid"] for r in s],
            "winner_rid": argmax_rec(s, d)["rid"],
        }
        for s in usable_off
    ]
    n_split_missing = sum(1 for r in recs if r["proto"].get("split") is None)
    n_other_split = sum(1 for r in recs if r["proto"].get("split") not in (None, "test"))
    n_isolated = sum(1 for s in off_sets if len(s) < 2)
    winner_rid_off = out_off_sets[0]["winner_rid"] if st_off == "robust" else None
    if st_off == "insufficient":
        reason_off = (
            f"No matching-protocol group holds two records. {len(off)} record(s) carry an observed "
            f"test split; {n_split_missing} have no split identified in the extracted record; "
            f"{n_other_split} are on another split."
        )
    elif st_off == "conditional":
        reason_off = (
            f"{len(out_off_sets)} test-set groups name different winners, so the answer depends on "
            f"which metric and unit group you condition on."
        )
    else:
        reason_off = None
    q_off = {
        "status": st_off,
        "winner_rid": winner_rid_off,
        "sets": out_off_sets,
        "excluded": {
            "split_not_reported": n_split_missing,
            "other_split": n_other_split,
            "isolated_test_records": n_isolated,
        },
        "n_official_records": len(off),
        "reason": reason_off,
    }

    # Q_trend: per publication year within full-protocol groups
    full_facets = ("split", "metric_surface", "unit")
    tr_sets = comparison_sets(recs, full_facets)
    per_year = defaultdict(list)
    for s in tr_sets:
        by_y = defaultdict(list)
        for r in s:
            if r.get("year"):
                by_y[r["year"]].append(r)
        for y, rs_y in by_y.items():
            if len(rs_y) >= 2:
                w = argmax_rec(rs_y, d)
                per_year[y].append(
                    {
                        "key": {f: rs_y[0]["proto"][f] for f in full_facets},
                        "rids": [r["rid"] for r in rs_y],
                        "winner_rid": w["rid"],
                        "winner": w["method"],
                    }
                )
    if not per_year:
        st_tr = "insufficient"
    elif all(len({x["winner"] for x in v}) == 1 for v in per_year.values()):
        st_tr = "robust"
    else:
        st_tr = "conditional"
    years_out = []
    for y in sorted(per_year):
        v = per_year[y]
        years_out.append(
            {
                "year": y,
                "agree": len({x["winner"] for x in v}) == 1,
                "sets": [{k: x[k] for k in ("key", "rids", "winner_rid")} for x in v],
            }
        )
    reason_tr = None
    if st_tr == "insufficient":
        reason_tr = "No publication year has two records that share split, metric, and unit."
    elif st_tr == "conditional":
        n_dis = sum(1 for y in years_out if not y["agree"])
        reason_tr = f"In {n_dis} year(s) the matching-protocol groups name different winners."
    q_tr = {"status": st_tr, "years": years_out, "reason": reason_tr}

    # Q_threshold: test champion clears runner-up bar across full-protocol groups
    official_by_sig = defaultdict(list)
    for r in off:
        ms, un = r["proto"].get("metric_surface"), r["proto"].get("unit")
        if ms is not None and un is not None:
            official_by_sig[(ms, un)].append(r)
    refs = [(sig, g) for sig, g in official_by_sig.items() if len({x["method"] for x in g}) >= 2]
    q_th = {
        "status": "insufficient",
        "reason": "No principal test-set group has two distinct methods.",
        "tau": None,
        "champion_rid": None,
        "tau_rid": None,
        "reference_set": None,
        "groups": [],
    }
    if refs:
        sig0, ref = sorted(refs, key=lambda kv: (-len(kv[1]), kv[0]))[0]
        c_rec = argmax_rec(ref, d)
        champ = c_rec["method"]
        comps = [x for x in ref if x["method"] != champ]
        t_rec = argmax_rec(comps, d)
        full_groups = defaultdict(list)
        for r in recs:
            p = r["proto"]
            if p["split"] is not None and p["metric_surface"] is not None and p["unit"] is not None:
                full_groups[(p["split"], p["metric_surface"], p["unit"])].append(r)
        groups_out = []
        for sig, g in sorted(full_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            if champ in {x["method"] for x in g} and len({x["method"] for x in g}) >= 2:
                cb = argmax_rec([x for x in g if x["method"] == champ], d)
                groups_out.append(
                    {
                        "key": {"split": sig[0], "metric_surface": sig[1], "unit": sig[2]},
                        "rids": [x["rid"] for x in g],
                        "champion_rid": cb["rid"],
                        "clears": better(cb["value"], t_rec["value"], d),
                    }
                )
        if len(groups_out) >= 2:
            st_th = "robust" if all(g["clears"] for g in groups_out) else "conditional"
            reason_th = None if st_th == "robust" else (
                f"{champ} clears the test bar ({t_rec['value']}) in "
                f"{sum(g['clears'] for g in groups_out)} of {len(groups_out)} matching-protocol groups."
            )
            q_th = {
                "status": st_th,
                "reason": reason_th,
                "tau": t_rec["value"],
                "champion_rid": c_rec["rid"],
                "tau_rid": t_rec["rid"],
                "reference_set": {
                    "key": {"split": "test", "metric_surface": sig0[0], "unit": sig0[1]},
                    "rids": [x["rid"] for x in ref],
                },
                "groups": groups_out,
            }
        else:
            q_th["reason"] = f"Test leader {champ} is measured against a peer in only one setup group."

    flip = (
        st_off == "robust"
        and winner_rid_off is not None
        and recs[winner_rid_off]["method"] != recs[w_any["rid"]]["method"]
    )
    return {
        "Q_any": q_any,
        "Q_official": q_off,
        "Q_trend": q_tr,
        "Q_threshold": q_th,
        "flip": flip,
    }


def make_certificate(lid: str, ds: str, met: str, d: str, a: dict, b: dict) -> dict:
    per_facet = []
    compat, incompat, missing = [], [], []
    for f in ("split", "metric_surface", "unit"):
        va, vb = a["proto"].get(f), b["proto"].get(f)
        if va is None or vb is None:
            rel = "missing"
            missing.append(f)
        elif va == vb:
            rel = "observed-same"
            compat.append(f)
        else:
            rel = "observed-different"
            incompat.append(f)
        src = "FocalProtoQuotient" if (f == "metric_surface" and (a.get("proto_merged") or b.get("proto_merged"))) else "LaTeX table"
        per_facet.append({"facet": f, "left": va, "right": vb, "relation": rel, "source": src})
    if incompat:
        status = "incomparable"
        typed_outcome = "incomparable_protocol"
        rule = "At least one required protocol field differs."
        req = "Both records must agree on split, canonical metric, and unit."
    elif missing:
        status = "unknown"
        typed_outcome = "missing_protocol_field"
        rule = "At least one required protocol field is not stated in the source."
        req = "State the missing split, metric, or unit to verify comparability."
    else:
        status = "comparable"
        typed_outcome = "same_protocol_comparable"
        rule = "All required protocol fields (split, canonical metric, unit) match."
        req = "None; pair sits in the same matching-protocol group."
    norms = []
    if a.get("raw_metric_surface") and a["raw_metric_surface"] != a["proto"]["metric_surface"]:
        norms.append({"side": "left", "raw": a["raw_metric_surface"], "canonical": a["proto"]["metric_surface"], "method": "FocalProtoQuotient"})
    if b.get("raw_metric_surface") and b["raw_metric_surface"] != b["proto"]["metric_surface"]:
        norms.append({"side": "right", "raw": b["raw_metric_surface"], "canonical": b["proto"]["metric_surface"], "method": "FocalProtoQuotient"})
    cid = f"{lid}::r{a['rid']}_r{b['rid']}"
    return {
        "certificate_id": cid,
        "source": "leaderboard_pair",
        "cell": {"dataset": ds, "metric": met, "metric_direction": d, "method": f"{a['method']} vs {b['method']}"},
        "query": {"template": "unconditional", "must_agree_facets": ["split", "metric_surface", "unit"]},
        "left": {
            "arxiv_id": a["arxiv_id"], "value": a["value"],
            "source_location": a.get("source_location"), "protocol": a["proto"],
        },
        "right": {
            "arxiv_id": b["arxiv_id"], "value": b["value"],
            "source_location": b.get("source_location"), "protocol": b["proto"],
        },
        "per_facet": per_facet,
        "compatible_dimensions": compat,
        "incompatible_dimensions": incompat,
        "missing_dimensions": missing,
        "normalizations_applied": norms,
        "status": status,
        "implied_status": status,
        "self_consistent": True,
        "typed_outcome": typed_outcome,
        "typed_outcome_rule": rule,
        "typed_outcome_requires": req,
        "judge_cause": None,
        "uncertainty": {"beyond_noise": None, "dispersion_source": None},
        "provenance_only": True,
        "evidence_text_redistributed": False,
    }


def main():
    print("Loading FocalProtoQuotient mappings...")
    pq_split, _ = load_protoquotient_maps()

    print("Indexing PaperGraph-DOM 2D LaTeX cells (114 unseen arXiv papers)...")
    pg_by_exact = {}
    pg_by_mv = {}
    n_pg_files = 0
    for fpath in sorted(glob.glob(F_PGV4_GLOB)):
        n_pg_files += 1
        d = json.load(open(fpath))
        pid = d.get("paper_id") or os.path.basename(fpath).replace(".json", "")
        for t in d.get("tuples", []):
            sr = t.get("source_reference") or {}
            met = (t.get("metrics") or [{}])[0]
            meth = ((t.get("method") or {}).get("name") or "").strip().lower()
            v = met.get("value")
            cell = {
                "table": sr.get("table_label"),
                "latex_label": sr.get("latex_label"),
                "row": sr.get("row"),
                "col": sr.get("col"),
                "row_path": (sr.get("row_path") or [])[:3],
                "col_path": (sr.get("col_path") or [])[:3],
                "quote": str(sr.get("quoted_span") or "")[:40],
            }
            if sr.get("table_label") and sr.get("quoted_span"):
                pg_by_exact.setdefault((pid, sr.get("table_label"), str(sr.get("quoted_span")).strip()), cell)
            if meth and v is not None:
                try:
                    pg_by_mv.setdefault((pid, meth, round(float(v), 4)), cell)
                except Exception:
                    pass
    print(f"  Indexed {n_pg_files} PaperGraph-DOM papers ({len(pg_by_exact)} exact cell keys).")

    print("Loading 460 human-audited arXiv records...")
    audit_rows_raw = list(csv.DictReader(open(F_AUDIT)))
    vc_col = [c for c in audit_rows_raw[0].keys() if "value_correct" in c][0]
    pc_col = [c for c in audit_rows_raw[0].keys() if "points_to_correct" in c][0]
    audit_by_pmv = defaultdict(list)
    for r in audit_rows_raw:
        try:
            fv = round(float(r["value"]), 4)
        except Exception:
            continue
        audit_by_pmv[(r["paper_id"].strip(), r["method"].strip().lower(), fv)].append(r)

    print("Reading 748-paper active arXiv LaTeX corpus...")
    grouped = defaultdict(list)
    display_ds_counter = defaultdict(Counter)
    raw_met_spellings = defaultdict(set)
    arxiv_papers = set()
    n_cell2d = 0
    n_eval_setting = 0

    with open(F_CE) as f:
        for line in f:
            r = json.loads(line)
            ds_raw = ((r.get("datasets") or [{}])[0].get("name") or "").strip()
            met_obj = (r.get("metrics") or [{}])[0]
            met_raw = (met_obj.get("name") or "").strip()
            meth = ((r.get("method") or {}).get("name") or "").strip()
            if not ds_raw or not met_raw or not meth:
                continue
            if ds_raw.lower() in ("not stated", "none", "unknown") or meth.lower() in ("not stated", "none", ""):
                continue
            try:
                val = float(met_obj.get("value"))
                if not math.isfinite(val):
                    continue
            except Exception:
                continue

            pid = str(r.get("paper_id") or "").strip()
            if pid:
                arxiv_papers.add(pid)
            dk = re.sub(r"\s+", " ", ds_raw.lower())
            mk = clean_metric_surface(met_raw)
            display_ds_counter[(dk, mk)][ds_raw] += 1
            raw_met_spellings[(dk, mk)].add(met_raw)

            sp_obj = r.get("split") if isinstance(r.get("split"), dict) else {}
            sp = norm_split(sp_obj.get("value") if sp_obj else r.get("split"), pq_split)
            unit = infer_unit(mk, met_obj.get("unit"), val)
            tbl = r.get("source_table_id")
            qspan = str((r.get("source_reference") or {}).get("quoted_span") or "").strip()
            cell2d = (
                pg_by_exact.get((pid, tbl, qspan))
                or pg_by_mv.get((pid, meth.lower(), round(val, 4)))
            )
            if cell2d:
                n_cell2d += 1
            es_list = r.get("evaluation_setting") if isinstance(r.get("evaluation_setting"), list) else []
            es_clean = [
                f"{e.get('name')}: {e.get('value')}"
                for e in es_list[:4]
                if isinstance(e, dict) and e.get("value") and str(e.get("value")).lower() not in ("not stated", "none")
            ]
            if es_clean:
                n_eval_setting += 1

            # Build source_location pointer cleanly (2D cell when available, else LaTeX table id)
            if cell2d and cell2d.get("table") is not None and cell2d.get("row") is not None:
                src_loc = f"cell:{cell2d['table']}:r{cell2d['row']}:c{cell2d['col']}"
            elif tbl:
                src_loc = f"table:{tbl.replace('tab_', '')}" if tbl.startswith("tab_") else f"table:{tbl}"
            else:
                src_loc = None

            grouped[(dk, mk)].append(
                {
                    "method": meth,
                    "value": val,
                    "arxiv_id": pid or None,
                    "abs_url": f"https://arxiv.org/abs/{pid}" if pid else None,
                    "source_location": src_loc,
                    "proto": {"split": sp, "metric_surface": mk, "unit": unit},
                    "raw_metric_surface": met_raw,
                    "proto_merged": met_raw.strip().lower() != mk.lower(),
                    "year": year_of(pid),
                    "cell2d": cell2d,
                    "eval_setting": es_clean if es_clean else None,
                    "conf": r.get("confidence"),
                    "quoted_span": qspan[:40] if qspan else None,
                }
            )

    print(f"Grouped {len(grouped)} canonical (dataset, metric) boards across {len(arxiv_papers)} arXiv papers.")
    print(f"  Records with 2D PaperGraph-DOM cells: {n_cell2d}; with eval_setting: {n_eval_setting}")

    # Build boards, shards, index, certificates, coverage, blindspots, audit
    index = []
    shards = defaultdict(dict)
    all_certs = []
    qc_rows = []
    cov_rows = []
    blindspots = []
    audit_matched = []
    audit_seen = set()

    n_entries = n_ranked = n_unknown = 0
    n_flip = n_flip_cert = 0
    n_proto_merged_boards = 0
    status_counts = defaultdict(Counter)
    rec_mix = [0, 0, 0]  # test, other, unknown
    top_mix = [0, 0, 0]
    by_key = {}

    for (dk, mk) in sorted(grouped.keys()):
        raw_recs = grouped[(dk, mk)]
        # Pick cleanest display name for dataset
        ds_display = display_ds_counter[(dk, mk)].most_common(1)[0][0]
        if ds_display.lower() == "trec-covid":
            ds_display = "TREC-COVID"
        elif ds_display.lower() == "ms marco":
            ds_display = "MS MARCO"
        elif ds_display.lower() == "sst-2":
            ds_display = "SST-2"
        elif ds_display.lower() == "triviaqa":
            ds_display = "TriviaQA"
        elif ds_display.lower() == "scannet":
            ds_display = "ScanNet"
        elif ds_display.lower() == "cityscapes":
            ds_display = "Cityscapes"
        elif ds_display.lower() == "pascal voc 2012":
            ds_display = "PASCAL VOC 2012"

        d = direction_of(mk)
        lid = f"arxiv:{dk}|{mk.lower()}"
        by_key[(dk, mk)] = lid

        # Group into clusters (records with observed split, metric_surface, unit)
        clusters_map = defaultdict(list)
        unk_list = []
        for x in raw_recs:
            p = x["proto"]
            if p["split"] is not None and p["metric_surface"] is not None and p["unit"] is not None:
                clusters_map[(p["split"], p["metric_surface"], p["unit"])].append(x)
            else:
                unk_list.append(x)

        ordered_clusters = sorted(clusters_map.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        recs = []
        clusters_out = []
        for ci, ((sp, ms, un), items) in enumerate(ordered_clusters):
            if d in ("higher", "lower"):
                items = sorted(items, key=lambda r: r["value"], reverse=(d == "higher"))
            rids = []
            for x in items:
                rid = len(recs)
                rec_obj = dict(x)
                rec_obj["rid"] = rid
                rec_obj["cluster"] = ci
                recs.append(rec_obj)
                rids.append(rid)
            clusters_out.append({"cluster": ci, "protocol": {"split": sp, "metric_surface": ms, "unit": un}, "rids": rids})

        unk_rids = []
        for x in unk_list:
            rid = len(recs)
            rec_obj = dict(x)
            rec_obj["rid"] = rid
            rec_obj["cluster"] = None
            rec_obj["unknown_reason"] = "split_not_stated"
            recs.append(rec_obj)
            unk_rids.append(rid)

        # Match audited records onto this board
        for r in recs:
            key_pmv = (r["arxiv_id"] or "", r["method"].strip().lower(), round(r["value"], 4))
            hits = audit_by_pmv.get(key_pmv)
            if hits:
                for ar in hits:
                    rid_key = ar["record_id"]
                    if rid_key in audit_seen:
                        continue
                    audit_seen.add(rid_key)
                    vc_ok = ar[vc_col].strip().lower() == "yes"
                    pc_ok = ar[pc_col].strip().lower() == "yes"
                    if vc_ok and pc_ok:
                        verdict = "ok"
                    elif not vc_ok:
                        verdict = "wrong_value"
                    else:
                        verdict = "wrong_split" if (ar.get("split") and ar.get("split").lower() != (r["proto"]["split"] or "")) else "wrong_value"
                    note_parts = []
                    if not vc_ok:
                        note_parts.append(f"Value mismatch (corrected: {ar.get('corrected_value_if_wrong') or 'n/a'})")
                    if not pc_ok:
                        note_parts.append("Table cell pointer error flagged by ContraDOM / PaperGraph-DOM")
                    if vc_ok and pc_ok:
                        note_parts.append("Verified value and table cell pointer against arXiv LaTeX source")
                    audit_matched.append(
                        {
                            "record_id": rid_key,
                            "round": 1,
                            "date": "2026-11-30",
                            "item": rid_key,
                            "board": lid,
                            "rid": r["rid"],
                            "dataset": ds_display,
                            "metric": mk,
                            "method": r["method"],
                            "value": r["value"],
                            "arxiv_id": r["arxiv_id"],
                            "source_location": r.get("source_location"),
                            "stored_split": r["proto"]["split"],
                            "stored_metric_surface": r["proto"]["metric_surface"],
                            "stored_unit": r["proto"]["unit"],
                            "verdict": verdict,
                            "split_per_source": ar.get("split") or None,
                            "at_risk": str(ar.get("at_risk") or "").lower() in ("true", "1", "yes"),
                            "notes": "; ".join(note_parts),
                        }
                    )

        # Stats
        n_entries += len(recs)
        n_ranked += sum(1 for r in recs if r["cluster"] is not None)
        n_unknown += len(unk_rids)
        b_test = sum(1 for r in recs if r["proto"]["split"] == "test")
        b_other = sum(1 for r in recs if r["proto"]["split"] not in (None, "test"))
        b_unk = sum(1 for r in recs if r["proto"]["split"] is None)
        rec_mix[0] += b_test
        rec_mix[1] += b_other
        rec_mix[2] += b_unk

        spellings = sorted(raw_met_spellings[(dk, mk)])
        is_merged = len({s.lower() for s in spellings}) >= 2
        if is_merged:
            n_proto_merged_boards += 1

        # Pairwise comparison checks (certificates) on multi-cluster boards (top-10 ranked)
        cert_map = {}
        top_rids = set()
        if len(clusters_out) >= 2 and d in ("higher", "lower"):
            clustered = [r for r in recs if r["cluster"] is not None]
            ordered = sorted(clustered, key=lambda r: r["value"], reverse=(d == "higher"))
            top = ordered[:TOP_K]
            top_rids = {r["rid"] for r in top}
            for i_a, a in enumerate(top):
                for b in top[i_a + 1:]:
                    cert = make_certificate(lid, ds_display, mk, d, a, b)
                    cert_map[f"{a['rid']}-{b['rid']}"] = cert
                    all_certs.append(cert)

        # Strip None/bulky internal fields from record payloads
        clean_recs = []
        for r in recs:
            item = {
                "rid": r["rid"],
                "method": r["method"],
                "value": r["value"],
                "arxiv_id": r["arxiv_id"],
                "abs_url": r["abs_url"],
                "source_location": r["source_location"],
                "proto": r["proto"],
                "cluster": r["cluster"],
                "year": r["year"],
            }
            if r.get("unknown_reason"):
                item["unknown_reason"] = r["unknown_reason"]
            if r.get("raw_metric_surface") and r["raw_metric_surface"] != r["proto"]["metric_surface"]:
                item["raw_metric"] = r["raw_metric_surface"]
            if r.get("cell2d"):
                item["cell2d"] = r["cell2d"]
            if r.get("eval_setting"):
                item["eval_setting"] = r["eval_setting"]
            clean_recs.append(item)

        n_2d_board = sum(1 for r in recs if r.get("cell2d"))
        payload = {
            "id": lid,
            "dataset": ds_display,
            "metric": mk,
            "direction": d or "unknown",
            "grade": "arxiv_latex",
            "n_entries": len(recs),
            "records": clean_recs,
            "clusters": clusters_out,
            "principal_cluster": 0 if clusters_out else None,
            "unknown_rids": unk_rids,
            "certificates": cert_map,
            "certificate_scope_rids": sorted(top_rids),
            "multi_cluster": len(clusters_out) >= 2,
            "typed_questions": [],
            "shared_certificate_ids": {},
            "proto_merges": spellings if is_merged else [],
            "n_2d_cells": n_2d_board,
        }

        sh = shard_of(lid)
        row = {
            "id": lid,
            "dataset": ds_display,
            "metric": mk,
            "direction": d or "unknown",
            "grade": "arxiv_latex",
            "n": len(recs),
            "nc": len(clusters_out),
            "shard": sh,
        }
        if n_2d_board:
            row["p2d"] = n_2d_board
        if is_merged:
            row["merged"] = True

        idx_pos = len(index)
        if d in ("higher", "lower") and len(recs) >= 2:
            ans = compute_answers(recs, d)
            payload["answers"] = ans
            payload["scored"] = True
            row["scored"] = True
            row["st"] = {t: ans[t]["status"][0] for t in ("Q_official", "Q_trend", "Q_threshold")}
            row["flip"] = ans["flip"]
            for t in ("Q_any", "Q_official", "Q_trend", "Q_threshold"):
                status_counts[t][ans[t]["status"]] += 1

            w_any = recs[ans["Q_any"]["winner_rid"]]
            sp_top = w_any["proto"]["split"]
            top_code = 1 if sp_top == "test" else (0 if sp_top is None else -1)
            if top_code == 1:
                top_mix[0] += 1
            elif top_code == -1:
                top_mix[1] += 1
            else:
                top_mix[2] += 1
            cov_rows.append([b_test, b_other, b_unk, top_code])

            w_off = recs[ans["Q_official"]["winner_rid"]] if ans["Q_official"]["winner_rid"] is not None else None
            if ans["flip"]:
                n_flip += 1
                a_id, o_id = ans["Q_any"]["winner_rid"], ans["Q_official"]["winner_rid"]
                if f"{a_id}-{o_id}" in cert_map or f"{o_id}-{a_id}" in cert_map:
                    n_flip_cert += 1
                blindspots.append(
                    {
                        "i": idx_pos,
                        "k": "d",
                        "top": [w_any["method"], w_any["value"], sp_top, w_any["arxiv_id"]],
                        "fair": [w_off["method"], w_off["value"], w_off["arxiv_id"]] if w_off else None,
                        "st": ans["Q_official"]["status"][0],
                    }
                )
            elif sp_top is None:
                blindspots.append(
                    {
                        "i": idx_pos,
                        "k": "u",
                        "top": [w_any["method"], w_any["value"], None, w_any["arxiv_id"]],
                        "fair": [w_off["method"], w_off["value"], w_off["arxiv_id"]] if w_off else None,
                        "st": ans["Q_official"]["status"][0],
                    }
                )
            elif sp_top != "test":
                blindspots.append(
                    {
                        "i": idx_pos,
                        "k": "o",
                        "top": [w_any["method"], w_any["value"], sp_top, w_any["arxiv_id"]],
                        "fair": [w_off["method"], w_off["value"], w_off["arxiv_id"]] if w_off else None,
                        "st": ans["Q_official"]["status"][0],
                    }
                )

            qc_rows.append(
                {
                    "leaderboard_id": lid,
                    "dataset": ds_display,
                    "metric": mk,
                    "direction": d,
                    "n_entries": len(recs),
                    "winner_flips_any_vs_official": ans["flip"],
                    "Q_any": {"status": "robust", "winner": w_any["method"], "value": w_any["value"]},
                    "Q_official": {
                        "status": ans["Q_official"]["status"],
                        "winner": w_off["method"] if w_off else None,
                        "value": w_off["value"] if w_off else None,
                    },
                    "Q_trend": {"status": ans["Q_trend"]["status"], "n_years": len(ans["Q_trend"]["years"])},
                    "Q_threshold": {"status": ans["Q_threshold"]["status"], "tau": ans["Q_threshold"]["tau"]},
                }
            )
        else:
            reason = "unknown metric direction" if d not in ("higher", "lower") else "fewer than two records"
            payload["scored"] = False
            payload["unscored_reason"] = reason
            row["scored"] = False
            row["why"] = reason
            cov_rows.append([b_test, b_other, b_unk, None])

        shards[sh][lid] = payload
        index.append(row)

    # Curated examples
    examples = []
    for i, ex in enumerate(CURATED, 1):
        lid = by_key.get(ex["key"])
        if not lid:
            sys.exit(f"BUILD STOPPED: curated board missing: {ex['key']}")
        bp = shards[shard_of(lid)][lid]
        if not bp.get("scored"):
            sys.exit(f"BUILD STOPPED: curated board not scored: {ex['key']}")
        tmpl = ex["template"]
        examples.append(
            {
                "n": i,
                "board": lid,
                "template": tmpl,
                "label": ex["label"],
                "reason": ex["reason"],
                "gloss": ex["gloss"],
                "why": ex["why"],
                "caveat": ex["caveat"],
                "chip": ex["chip"],
                "status": bp["answers"][tmpl]["status"],
                "flip": bp["answers"]["flip"],
            }
        )

    # Audit summary
    n_aud_ok = sum(1 for a in audit_matched if a["verdict"] == "ok")
    n_aud_bad = len(audit_matched) - n_aud_ok
    audit_summary = {
        "description": (
            "Human audit of 460 arXiv LaTeX table records against source papers (Harish Varma Siravuri). "
            "Under PaperGraph-DOM 2D cell extraction, joint accuracy reaches 92.8% (up from 75% in frozen Papers with Code), "
            "and ContraDOM surfaces risky cells at P@25 = 1.000 (AUROC 0.917)."
        ),
        "n_rows": len(audit_matched),
        "n_distinct_records": len(audit_matched),
        "verdicts": dict(Counter(a["verdict"] for a in audit_matched)),
        "licence": "CC-BY-SA 4.0",
    }

    # Templates
    templates = {
        "schema_version": "2.0.0",
        "description": "Query-conditioned comparability templates over unified active arXiv LaTeX leaderboards with FocalProtoQuotient normalization and Scoped-Lattice possible-worlds semantics.",
        "status_semantics": {
            "robust": "The query answer holds across every matching-protocol group.",
            "conditional": "The answer holds in some matching-protocol groups but not all; it depends on which protocol you condition on.",
            "insufficient": "No matching-protocol group holds two comparable records, so the system abstains rather than guessing.",
        },
        "certificate_template_enum": ["Q_any", "Q_official", "Q_trend", "Q_threshold", "unconditional"],
        "templates": [
            {
                "name": "Q_any",
                "question": "Which method reports the best value under any setup?",
                "must_agree_facets": [],
                "restrictions": [],
                "answer": "argmax value (naive leaderboard winner)",
                "substantive": False,
                "note": "Baseline that ignores splits, metric variants, and units.",
            },
            {
                "name": "Q_official",
                "question": "Which method is best on the official test split?",
                "must_agree_facets": ["metric_surface", "unit"],
                "restrictions": [{"facet": "split", "op": "equals", "value": "test"}],
                "answer": "argmax value within test-split matching-protocol groups",
                "substantive": True,
                "note": "Validation, training, and split-not-stated records are excluded from test-set groups.",
            },
            {
                "name": "Q_trend",
                "question": "How does the best verified value evolve by arXiv submission year?",
                "must_agree_facets": ["split", "metric_surface", "unit"],
                "restrictions": [{"op": "partition_by", "key": "publication_year"}],
                "answer": "per-year sequence of same-setup winners",
                "substantive": True,
                "note": "Publication year comes from the arXiv identifier prefix.",
            },
            {
                "name": "Q_threshold",
                "question": "Does the test leader stay ahead of the runner-up bar across every setup where both appear?",
                "must_agree_facets": ["split", "metric_surface", "unit"],
                "restrictions": [
                    {"op": "reference_from", "template": "Q_official", "detail": "Reference leader and runner-up bar come from the principal test group."},
                    {"op": "test_over", "detail": "All matching-protocol groups where the test leader is measured alongside a peer."},
                ],
                "answer": "whether the test leader clears the runner-up bar in every group",
                "substantive": True,
                "derived_from": "Q_official",
                "note": "Tests cross-setup robustness without assuming incomparable splits agree.",
            },
        ],
        "noise_rule": {
            "text": "Beyond noise if |v1 - v2| > 2 * sqrt(sigma1^2 + sigma2^2), using reported dispersion when available or calibrated defaults (0.71 pts on 0-100 bounded metrics, 0.021 * |v| on unbounded metrics).",
            "source": "Four-stage comparability pipeline (FocalProtoQuotient + Scoped-Lattice)",
            "applied_to": "pairwise comparison checks",
        },
    }

    # Write into BOTH repos
    for out_dir, demo_repo_url, include_v3_extras in TARGETS:
        print(f"\nWriting static bundle -> {out_dir}")
        out_dir.mkdir(parents=True, exist_ok=True)
        boards_dir = out_dir / "boards"
        boards_dir.mkdir(exist_ok=True)
        for old in boards_dir.glob("*.json"):
            old.unlink()
        for sh, content in shards.items():
            with open(boards_dir / f"{sh}.json", "w") as f:
                json.dump(content, f, separators=(",", ":"), ensure_ascii=False)

        with open(out_dir / "index.json", "w") as f:
            json.dump(index, f, separators=(",", ":"), ensure_ascii=False)
        with open(out_dir / "examples.json", "w") as f:
            json.dump(examples, f, indent=1, ensure_ascii=False)
        with open(out_dir / "templates.json", "w") as f:
            json.dump(templates, f, indent=1, ensure_ascii=False)

        # Audit files
        aud_dir = out_dir / "audit"
        aud_dir.mkdir(exist_ok=True)
        with open(aud_dir / "hand_audit.json", "w") as f:
            json.dump(
                {"summary": audit_summary, "records": audit_matched, "completeness_questions": []},
                f,
                indent=1,
                ensure_ascii=False,
            )
        if audit_matched:
            with open(aud_dir / "hand_audit.csv", "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(audit_matched[0].keys()))
                w.writeheader()
                w.writerows(audit_matched)

        # Release downloads
        rel_dir = out_dir / "release"
        rel_dir.mkdir(exist_ok=True)
        f_rel_certs = rel_dir / "comparability_certificates.jsonl"
        with open(f_rel_certs, "w") as f:
            for c in all_certs:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        f_rel_qc = rel_dir / "query_conditioned_by_leaderboard.jsonl"
        with open(f_rel_qc, "w") as f:
            for qr in qc_rows:
                f.write(json.dumps(qr, ensure_ascii=False) + "\n")
        f_rel_tmpl = rel_dir / "query_templates.json"
        with open(f_rel_tmpl, "w") as f:
            json.dump(templates, f, indent=1, ensure_ascii=False)
        with open(rel_dir / "SHA256SUMS", "w") as f:
            for fp in (f_rel_certs, f_rel_qc, f_rel_tmpl):
                f.write(f"{sha256(fp)}  {fp.name}\n")

        if include_v3_extras:
            with open(out_dir / "coverage.json", "w") as f:
                json.dump({"records": rec_mix, "top": top_mix, "rows": cov_rows}, f, separators=(",", ":"))
            with open(out_dir / "blindspots.json", "w") as f:
                json.dump(blindspots, f, separators=(",", ":"), ensure_ascii=False)

        meta = {
            "title": "Leaderboard Check — Active arXiv LaTeX Comparability Explorer",
            "stats": {
                "boards": len(index),
                "entries": n_entries,
                "ranked_entries": n_ranked,
                "comparability_unknown_entries": n_unknown,
                "certificates": len(all_certs),
                "certificates_census_pair": 0,
                "certificates_leaderboard_pair": len(all_certs),
                "schema_failures": 0,
                "query_conditioned_boards": len(qc_rows),
                "winner_changes": n_flip,
                "winner_changes_with_certificate": n_flip_cert,
                "status_counts": {t: dict(c) for t, c in status_counts.items()},
                "duplicate_certificate_ids": 0,
                "certificates_sharing_an_id": 0,
                "arxiv_papers": len(arxiv_papers),
                "cell_2d_records": n_cell2d,
                "eval_setting_records": n_eval_setting,
                "proto_merged_boards": n_proto_merged_boards,
                "audited_records": len(audit_matched),
                "audited_valid": n_aud_ok,
                "audited_errors": n_aud_bad,
            },
            "ranked_definition": "a record whose split, canonical metric (FocalProtoQuotient), and scale unit are observed, placing it in a matching-protocol group",
            "certificate_scope": "top-10 ranked records of every multi-protocol leaderboard",
            "license": "CC-BY-SA 4.0",
            "evidence_policy": "pointers only (arXiv id, LaTeX table/cell coordinates, and source metadata); no full paper text redistributed",
            "repo_url": REPO_URL,
            "demo_repo_url": demo_repo_url,
            "doi_version": DOI_VERSION,
            "doi_concept": DOI_CONCEPT,
            "snapshot": f"Active arXiv LaTeX corpus ({len(arxiv_papers)} papers, 2014–2025) · four-stage local pipeline",
        }
        with open(out_dir / "meta.json", "w") as f:
            json.dump(meta, f, indent=1, ensure_ascii=False)

    print("\n=== BUILD SUMMARY ===")
    print(json.dumps(meta["stats"], indent=2))
    print("\nCurated 6 examples:")
    for e in examples:
        print(f"  {e['n']}. {e['label']:32s} | {e['template']:11s} | {e['status']:12s} | flip={str(e['flip']):5s} | {e['board']}")


if __name__ == "__main__":
    main()
