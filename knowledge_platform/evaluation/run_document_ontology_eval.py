"""Evaluate saved predictions locally. An incomplete suite returns exit status 2."""
import argparse
import json
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent / "backend"))
from kgsp.evaluation import evaluate_suite, load_suite


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--predictions", type=Path, required=True)
    args = parser.parse_args()
    suite = load_suite(BASE / "golden/document_ontology_gold.json")
    report = evaluate_suite(suite, json.loads(args.predictions.read_text(encoding="utf8")))
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["complete"] else 2


if __name__ == "__main__":
    sys.exit(main())
