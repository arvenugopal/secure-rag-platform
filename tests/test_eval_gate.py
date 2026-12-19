from pathlib import Path

from ragplatform.domain.models import Classification
from ragplatform.eval.harness import parse_front_matter, run_suite

SUITE = Path(__file__).resolve().parent.parent / "eval"


def test_eval_suite_meets_thresholds():
    report = run_suite(SUITE)
    assert report.passed, report.as_dict()
    assert report.metrics["leaks"] == 0 and report.metrics["pii_in_answers"] == 0


def test_front_matter_parsing():
    label, groups, body = parse_front_matter("---\nclassification: restricted\ngroups: a, b\n---\n# T\n")
    assert label == Classification.RESTRICTED and groups == {"a", "b"} and body.startswith("# T")
    assert parse_front_matter("plain")[0] == Classification.INTERNAL
